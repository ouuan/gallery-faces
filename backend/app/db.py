from datetime import timedelta
import hashlib
import logging
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.exc import DBAPIError, TimeoutError
from sqlalchemy.orm import Session

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from . import group_index, thumbnails
from .database import Database, engine, lock_unavailable
from .migration_config import check_schema
from .schema import DEFAULT_SETTINGS


DATA = Path(os.environ.get('DATA_DIR', './data')).resolve()
IMPORT = Path(os.environ.get('IMPORT_DIR', './imports')).resolve()
active_reference = sa.or_(model.ReferenceImage.image_id.is_(None), sa.select(model.Image.id).where(
    model.Image.id == model.ReferenceImage.image_id, ~model.Image.hidden).exists())
unknown_face = sa.and_(model.Face.person_id.is_(None), ~model.Face.locked, ~model.Face.ignored)


@contextmanager
def connect(write=False, *, wait=True, snapshot=False):
    from .request_guard import public_query

    public = public_query.get()
    try:
        pool = engine().execution_options(isolation_level='REPEATABLE READ') if snapshot else engine()
        with pool.begin() as connection:
            connection.exec_driver_sql("SET LOCAL lock_timeout = '" + ('1ms' if not wait else '1s' if public else '30s') + "'")
            if public:
                connection.exec_driver_sql("SET LOCAL statement_timeout = '2s'")
            with Session(bind=connection) as session:
                db = Database(session)
                yield db
                session.flush()
                if write:
                    group_index.refresh(db)
    except (DBAPIError, TimeoutError) as error:
        if public and wait and (isinstance(error, TimeoutError) or lock_unavailable(error)):
            from fastapi import HTTPException
            logging.getLogger(__name__).warning('Public database request timed out: %s', type(error).__name__)
            raise HTTPException(503, '查询繁忙，请稍后重试', headers={'Retry-After': '1'}) from None
        raise


@contextmanager
def startup_phase(name):
    started = time.monotonic()
    yield
    logging.getLogger('uvicorn.error').info('Startup: %s took %.3fs', name, time.monotonic() - started)


def init():
    with startup_phase('database schema upgrade'):
        from .migrate import upgrade
        upgrade()
    with startup_phase('database schema check'), engine().connect() as connection:
        check_schema(connection)
    with startup_phase('data directory setup'):
        for folder in ('images', 'originals', 'thumbs', 'references', 'models', 'cookies', 'downloads'):
            (DATA / folder).mkdir(parents=True, exist_ok=True)
    with startup_phase('database defaults and file recovery'), connect() as db:
        with startup_phase('database defaults'):
            # Existing installations and SQLite imports used one margin for everyone.
            margin = settings(db).get('margin', DEFAULT_SETTINGS['margin'])
            if float(margin) > 1:
                margin = '1'
                db.execute(sa.update(model.Setting).where(model.Setting.key == 'margin').values(value=margin))
            defaults = {**DEFAULT_SETTINGS, 'publisher_margin': margin}
            db.execute(pg_insert(model.Setting).values([
                dict(key=key, value=value) for key, value in defaults.items()
            ]).on_conflict_do_nothing())
            db.execute(pg_insert(model.PrivateConfig).values([
                dict(key=key, value=secrets.token_hex(32)) for key in ('feedback_secret', 'recognition_secret')
            ]).on_conflict_do_nothing())
        with startup_phase('expired feedback submission cleanup'):
            cutoff = sa.func.statement_timestamp() - timedelta(days=1)
            db.execute(sa.delete(model.FeedbackSubmission).where(model.FeedbackSubmission.submitted_at <= cutoff))
        with startup_phase('hidden file recovery'):
            recover_hidden_files(db)
        with startup_phase('group index refresh'):
            group_index.refresh(db)
    with startup_phase('download cookie migration'):
        from .download_accounts import migrate_cookies
        migrate_cookies()
    with startup_phase('media hash backfill'):
        backfill_media_hashes()


ORIGINAL_SUFFIXES = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp', 'AVIF': '.avif'}


def existing_originals(image):
    digest = image['sha256']
    name = image['original_filename']
    # Older restores could publish the other JPEG suffix before committing.
    if name in (digest + '.jpg', digest + '.jpeg'):
        names = (name, digest + ('.jpg' if name.endswith('.jpeg') else '.jpeg'))
    elif name and name.startswith(digest + '.') and name[len(digest):] in ORIGINAL_SUFFIXES.values():
        names = (name,)
    else:
        names = [digest + suffix for suffix in (*ORIGINAL_SUFFIXES.values(), '.jpeg')]
        if name and name.startswith(digest + '.') and Path(name).name == name:
            names.insert(0, name)
    for candidate in names:
        path = DATA / 'originals' / candidate
        if path.is_file():
            yield path


def recover_hidden_files(db):
    pending = db.connection.scalars(sa.select(model.PendingRestoreCheck.image_id)).all()
    if not pending:
        return
    checked = sa.any_(sa.bindparam('checked', pending, type_=sa.ARRAY(sa.BigInteger)))
    hidden = db.execute(
        sa.select(model.Image.sha256, model.Image.filename, model.Image.original_filename)
        .where(model.Image.id == checked, model.Image.hidden)
    )
    for row in hidden:
        paths = list(existing_originals(row))
        if paths or (DATA / 'images' / row['filename']).exists():
            queue_image_cleanup(db, row, paths)
    db.execute(
        sa.delete(model.PendingRestoreCheck).where(
            model.PendingRestoreCheck.image_id == checked,
            sa.not_(
                sa.select(sa.literal(1))
                .select_from(model.Task)
                .where(
                    model.Task.image_id == model.PendingRestoreCheck.image_id,
                    model.Task.kind == 'restore',
                    model.Task.status == 'running',
                )
                .exists()
            )
        )
    )


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backfill_media_hashes(batch_size=100):
    # Commit each batch; completed fields survive interrupted upgrades. Missing
    # files remain NULL and can be retried after storage has been repaired.
    last_id = 0
    while True:
        with connect(True) as db:
            rows = db.execute(
                sa.select(model.Image)
                .where(
                    model.Image.trashed_at.is_(None),
                    model.Image.id > last_id,
                    sa.or_(
                        sa.and_(model.Image.display_mode != 'original', model.Image.display_sha256.is_(None)),
                        model.Image.thumbnail_sha256.is_(None),
                        model.Image.original_extension.is_(None),
                    ),
                )
                .order_by(model.Image.id)
                .limit(batch_size),
            ).fetchall()
            if not rows:
                break
            for row in rows:
                for column, folder in (("image_sha256", "images"), ("thumbnail_sha256", "thumbs")):
                    if row[column] is None:
                        try:
                            digest = file_hash(DATA / folder / (thumbnails.name(row) if folder == 'thumbs' else row['filename']))
                        except OSError:
                            logging.getLogger(__name__).warning("%s unavailable for image %s", folder, row["id"])
                        else:
                            target = 'display_sha256' if column == 'image_sha256' else column
                            db.execute(sa.update(model.Image).where(model.Image.id == row['id']).values({target: digest}))
                if row["original_filename"] is None:
                    original = next(existing_originals(row), None)
                    if original:
                        db.execute(sa.update(model.Image).values(original_extension=original.suffix).where(model.Image.id == row['id']))
                    else:
                        logging.getLogger(__name__).warning("Original unavailable for image %s", row["id"])
            last_id = rows[-1]["id"]


def settings(db):
    return dict(db.execute(sa.select(model.Setting.key, model.Setting.value)).fetchall())


def cleanup_deleted_files():
    # Serialize with imports so reimported bytes cannot be removed by old work.
    # Keep failed deletions durable for retry after a restart or permission fix.
    with connect(True) as db:
        db.execute(sa.text('LOCK TABLE pending_file_deletions IN SHARE ROW EXCLUSIVE MODE'))
        for row in db.execute(sa.select(model.PendingFileDeletion)).fetchall():
            path = DATA / row['path']
            if path.parent == DATA / 'thumbs':
                owners = db.execute(
                    sa.select(model.Image.filename, model.Image.thumbnail_format).where(
                        model.Image.sha256 == row['sha256']
                    )
                )
                owned = any(thumbnails.name(owner) == path.name for owner in owners)
            elif path.parent == DATA / 'images':
                owned = db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.Image)
                    .where(
                        model.Image.sha256 == row['sha256'],
                        model.Image.hidden.is_(False),
                        model.Image.display_mode != 'original',
                    )
                ).fetchone()
            elif path.parent == DATA / 'originals':
                owned = db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.Image)
                    .where(
                        model.Image.hidden.is_(False),
                        model.Image.sha256 == row['sha256'],
                        sa.or_(model.Image.original_filename == path.name, model.Image.original_filename.is_(None)),
                    )
                ).fetchone()
            else:
                continue
            if not owned:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
            db.execute(sa.delete(model.PendingFileDeletion).where(model.PendingFileDeletion.path == row['path']))
        return db.execute(sa.select(sa.func.count()).select_from(model.PendingFileDeletion)).fetchone()[0]


def queue_image_cleanup(db, image, originals=None, *, thumbnail=False):
    display = DATA / 'images' / image['filename']
    paths = [display] if 'display_mode' not in image.keys() or image['display_mode'] != 'original' or display.exists() else []
    if thumbnail:
        paths.extend(DATA / 'thumbs' / thumbnails.filename(image['filename'], encoding) for encoding in thumbnails.FORMATS)
    paths.extend(existing_originals(image) if originals is None else originals)
    queue_file_cleanup(db, image, paths)


def queue_file_cleanup(db, image, paths):
    db.executemany(
        pg_insert(model.PendingFileDeletion).on_conflict_do_nothing(),
        [dict(path=str(path.relative_to(DATA)), sha256=image['sha256']) for path in paths],
    )


def schedule_rematch(db):
    version = db.execute(
        sa.update(model.Setting)
        .values(value=sa.cast(sa.cast(model.Setting.value, sa.BigInteger) + 1, sa.Text))
        .where(model.Setting.key == 'reference_version')
        .returning(model.Setting.value)
    ).fetchone()[0]
    version = int(version)
    selected = (sa.select(sa.literal('rematch'), model.Face.image_id, sa.literal(version)).join(model.Image, model.Image.id == model.Face.image_id)
                .where(unknown_face, sa.func.length(model.Face.embedding) > 0, ~model.Image.hidden).distinct())
    task = pg_insert(model.Task).from_select(['kind', 'image_id', 'target_version'], selected)
    db.execute(task.on_conflict_do_update(index_elements=[model.Task.image_id],
               index_where=sa.and_(model.Task.kind == 'rematch', model.Task.status.in_(['queued', 'running'])),
               set_=dict(target_version=task.excluded.target_version)))


def publisher_people(image_id):
    image, link, post, account = model.Image, model.ReviewGroupPost, model.Post, model.Account
    coauthor = sa.func.jsonb_array_elements(post.coauthors).table_valued('value').alias('coauthor')
    is_coauthor = (sa.select(1).select_from(coauthor).where(
        sa.func.lower(coauthor.c.value.op('->>')('username')) == sa.func.lower(account.username))
        .correlate(post, account).exists())
    return (sa.select(account.person_id).select_from(image).join(link, link.group_id == image.group_id)
            .join(post, post.id == link.post_id).join(account, sa.and_(account.platform == post.platform, sa.or_(
                sa.func.lower(account.username) == sa.func.lower(post.author), sa.and_(post.platform == 'instagram', is_coauthor))))
            .where(image.id == image_id).correlate(model.Face))


def meets_minimum(threshold, publisher_threshold, *, margin=None, publisher_margin=None):
    best = model.Face.candidates[0]
    score = best['score'].as_float()
    ordinary = score >= threshold
    publisher = score >= publisher_threshold
    if margin is not None:
        lead = score - sa.func.coalesce(model.Face.candidates[1]['score'].as_float(), -1)
        ordinary = sa.and_(ordinary, lead >= margin)
        publisher = sa.and_(publisher, lead >= publisher_margin)
    return sa.or_(ordinary, sa.and_(publisher, best['person_id'].as_integer().in_(publisher_people(model.Face.image_id))))


def below_threshold_face(threshold, publisher_threshold):
    best = model.Face.candidates[0]
    return sa.and_(~model.Face.locked, ~model.Face.ignored, model.Face.person_id == best['person_id'].as_integer(),
                   ~meets_minimum(threshold, publisher_threshold), sa.func.length(model.Face.embedding) > 0)


def apply_above_threshold(db):
    config = settings(db)
    face = model.Face
    best = face.candidates[0]
    eligible = sa.and_(unknown_face, sa.func.length(face.embedding) > 0,
                       meets_minimum(float(config['threshold']), float(config['publisher_threshold']),
                                     margin=float(config['margin']), publisher_margin=float(config['publisher_margin'])),
                       face.image_id.in_(sa.select(model.Image.id).where(~model.Image.hidden)))
    limit = 200
    images = [row[0] for row in db.execute(sa.select(face.image_id).where(eligible).distinct().order_by(face.image_id).limit(limit + 1))]
    updated = db.execute(sa.update(face).where(face.image_id.in_(images[:limit]), eligible)
                         .values(person_id=best['person_id'].as_integer(), revision=face.revision + 1).returning(face.image_id)).fetchall()
    return dict(faces=len(updated), image_ids=sorted({row[0] for row in updated}), has_more=len(images) > limit)


def schedule_below_threshold_rematch(db):
    config = settings(db)
    threshold = float(config['threshold'])
    publisher_threshold = float(config['publisher_threshold'])
    payload = {'below_threshold': threshold, 'publisher_threshold': publisher_threshold}
    selected = (sa.select(sa.literal('rematch'), model.Face.image_id, sa.literal(int(config['reference_version'])),
                          sa.literal(payload, type_=model.Task.payload.type), sa.literal('maintenance'))
                .join(model.Image, model.Image.id == model.Face.image_id)
                .where(~model.Image.hidden, below_threshold_face(threshold, publisher_threshold)).distinct())
    task = pg_insert(model.Task).from_select(['kind', 'image_id', 'target_version', 'payload', 'tier'], selected)
    scheduled = task.on_conflict_do_update(index_elements=[model.Task.image_id],
                    index_where=sa.and_(model.Task.kind == 'rematch', model.Task.status.in_(['queued', 'running'])),
                    set_=dict(payload=model.Task.payload.concat(task.excluded.payload))).returning(model.Task.id).cte()
    return db.execute(sa.select(sa.func.count()).select_from(scheduled)).fetchone()[0]


def schedule_detection(db, image_id, mode="auto", tier=None):
    from .task_queue import TIERS
    tier = tier or ('single' if mode == 'highres' else 'bulk')
    active = db.execute(
        sa.select(model.Task)
        .where(model.Task.kind == 'detect', model.Task.image_id == image_id, model.Task.status.in_(['queued', 'running']))
        .order_by(model.Task.id)
    ).fetchall()
    for task in active:
        if task['payload'].get('mode', 'auto') == 'highres' or mode == 'auto':
            if TIERS.index(tier) < TIERS.index(task['tier']):
                db.execute(sa.update(model.Task).values(tier=tier).where(model.Task.id == task['id']))
            return task['id']
    for task in active:
        if task['status'] == 'queued':
            payload = task['payload']
            payload['mode'] = mode
            merged = min((tier, task['tier']), key=TIERS.index)
            db.execute(sa.update(model.Task).values(payload=payload, tier=merged).where(model.Task.id == task['id']))
            return task['id']
    return db.execute(sa.insert(model.Task).values(kind='detect', image_id=image_id, payload={'mode': mode}, tier=tier).returning(model.Task.id)).fetchone()[0]
