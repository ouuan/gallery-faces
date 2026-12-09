import hashlib
import logging
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.exc import DBAPIError, TimeoutError

from . import group_index, thumbnails
from .database import Database, engine, jsonb, lock_unavailable
from .migration_config import check_schema
from .schema import DEFAULT_SETTINGS, settings as settings_table


DATA = Path(os.environ.get('DATA_DIR', './data')).resolve()
IMPORT = Path(os.environ.get('IMPORT_DIR', './imports')).resolve()
ACTIVE_REFERENCE = '(image_id IS NULL OR EXISTS(SELECT 1 FROM images ri WHERE ri.id=reference_images.image_id AND ri.hidden=false))'


@contextmanager
def connect(write=False, *, wait=True):
    from .request_guard import public_query

    public = public_query.get()
    try:
        with engine().begin() as connection:
            connection.exec_driver_sql("SET LOCAL lock_timeout = '" + ('1ms' if not wait else '1s' if public else '30s') + "'")
            if public:
                connection.exec_driver_sql("SET LOCAL statement_timeout = '2s'")
            db = Database(connection)
            yield db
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
    from .migrate import upgrade
    with startup_phase('database schema upgrade'):
        upgrade()
    with engine().connect() as connection:
        check_schema(connection)
    for folder in ('images', 'originals', 'thumbs', 'references', 'models', 'cookies', 'downloads'):
        (DATA / folder).mkdir(parents=True, exist_ok=True)
    with connect(True) as db:
        db.executemany('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT DO NOTHING', DEFAULT_SETTINGS.items())
        db.execute("INSERT INTO private_config VALUES('feedback_secret',?) ON CONFLICT DO NOTHING", (secrets.token_hex(32),))
        db.execute("DELETE FROM feedback_submissions WHERE submitted_at<=statement_timestamp()-interval '1 day'")
        recover_hidden_files(db)
    from .download_accounts import migrate_cookies
    migrate_cookies()
    backfill_media_hashes()


def recover_hidden_files(db):
    if not db.execute('SELECT 1 FROM pending_restore_checks LIMIT 1').fetchone():
        return
    hidden = {row['sha256']: row for row in db.execute('''SELECT i.id,i.sha256,i.filename FROM pending_restore_checks c
        JOIN images i ON i.id=c.image_id WHERE i.hidden=true''')}
    originals = {}
    if hidden:
        with os.scandir(DATA / 'originals') as entries:
            for entry in entries:
                digest, separator, _ = entry.name.partition('.')
                if separator and digest in hidden:
                    originals.setdefault(digest, []).append(Path(entry.path))
    for digest, row in hidden.items():
        db.execute("UPDATE images SET trashed_at=coalesce(trashed_at,statement_timestamp()) WHERE id=?", (row['id'],))
        paths = originals.get(digest, ())
        if paths or (DATA / 'images' / row['filename']).exists():
            queue_image_cleanup(db, row, paths)
    db.execute('''DELETE FROM pending_restore_checks WHERE NOT EXISTS (SELECT 1 FROM tasks
        WHERE tasks.image_id=pending_restore_checks.image_id AND kind='restore' AND status='running')''')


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
                "SELECT * FROM images WHERE hidden=false AND id>? AND (image_sha256 IS NULL OR thumbnail_sha256 IS NULL OR original_filename IS NULL) ORDER BY id LIMIT ?",
                (last_id, batch_size),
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
                            db.execute(f"UPDATE images SET {column}=? WHERE id=?", (digest, row["id"]))
                if row["original_filename"] is None:
                    original = next((p for p in sorted((DATA / "originals").glob(row["sha256"] + ".*")) if p.is_file()), None)
                    if original:
                        db.execute("UPDATE images SET original_filename=? WHERE id=?", (original.name, row["id"]))
                    else:
                        logging.getLogger(__name__).warning("Original unavailable for image %s", row["id"])
            last_id = rows[-1]["id"]


def settings(db):
    return dict(db.execute("SELECT key,value FROM settings").fetchall())


def cleanup_deleted_files():
    # Serialize with imports so reimported bytes cannot be removed by old work.
    # Keep failed deletions durable for retry after a restart or permission fix.
    with connect(True) as db:
        db.execute('LOCK TABLE pending_file_deletions IN SHARE ROW EXCLUSIVE MODE')
        for row in db.execute("SELECT * FROM pending_file_deletions").fetchall():
            path = DATA / row['path']
            if path.parent == DATA / 'thumbs':
                owners = db.execute('SELECT filename,thumbnail_format FROM images WHERE sha256=? OR filename=?',
                                    (row['sha256'], row['filename']))
                owned = any(thumbnails.name(owner) == path.name for owner in owners)
            elif path.parent == DATA / 'images':
                owned = db.execute("SELECT 1 FROM images WHERE filename=? AND hidden=false AND display_mode!='original'", (path.name,)).fetchone()
            elif path.parent == DATA / 'originals':
                owned = db.execute('SELECT 1 FROM images WHERE hidden=false AND sha256=? AND (original_filename=? OR original_filename IS NULL)',
                                   (path.stem, path.name)).fetchone()
            else:
                continue
            if not owned:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
            db.execute("DELETE FROM pending_file_deletions WHERE path=?", (row["path"],))
        return db.execute("SELECT count(*) FROM pending_file_deletions").fetchone()[0]


def queue_image_cleanup(db, image, originals=None, *, thumbnail=False):
    display = DATA / 'images' / image['filename']
    paths = [display] if 'display_mode' not in image.keys() or image['display_mode'] != 'original' or display.exists() else []
    if thumbnail:
        paths.extend(DATA / 'thumbs' / thumbnails.filename(image['filename'], encoding) for encoding in thumbnails.FORMATS)
    paths.extend((DATA / "originals").glob(image["sha256"] + ".*") if originals is None else originals)
    queue_file_cleanup(db, image, paths)


def queue_file_cleanup(db, image, paths):
    db.executemany(
        "INSERT INTO pending_file_deletions(path,sha256,filename) VALUES(?,?,?) ON CONFLICT DO NOTHING",
        [(str(path.relative_to(DATA)), image["sha256"], image["filename"]) for path in paths],
    )


def unknown_sql(alias="faces"):
    return f"{alias}.person_id IS NULL AND {alias}.locked=false AND {alias}.ignored=false"


def schedule_rematch(db):
    version = db.execute("UPDATE settings SET value=(value::bigint+1)::text WHERE key='reference_version' RETURNING value").fetchone()[0]
    version = int(version)
    db.execute(f'''INSERT INTO tasks(kind,image_id,target_version)
        SELECT DISTINCT 'rematch',image_id,? FROM faces WHERE {unknown_sql()} AND length(embedding)>0
        AND EXISTS(SELECT 1 FROM images i WHERE i.id=faces.image_id AND i.hidden=false)
        ON CONFLICT(image_id) WHERE kind='rematch' AND status IN ('queued','running')
        DO UPDATE SET target_version=excluded.target_version''', (version,))


def schedule_detection(db, image_id, mode="auto", tier=None):
    import json
    from .task_queue import TIERS
    tier = tier or ('single' if mode == 'highres' else 'bulk')
    active = db.execute("SELECT * FROM tasks WHERE kind='detect' AND image_id=? AND status IN ('queued','running') ORDER BY id", (image_id,)).fetchall()
    for task in active:
        if task['payload'].get('mode', 'auto') == 'highres' or mode == 'auto':
            if TIERS.index(tier) < TIERS.index(task['tier']):
                db.execute('UPDATE tasks SET tier=? WHERE id=?', (tier, task['id']))
            return task['id']
    for task in active:
        if task['status'] == 'queued':
            payload = task['payload']
            payload['mode'] = mode
            merged = min((tier, task['tier']), key=TIERS.index)
            db.execute('UPDATE tasks SET payload=?,tier=? WHERE id=?', (jsonb(payload), merged, task['id']))
            return task['id']
    return db.execute("INSERT INTO tasks(kind,image_id,payload,tier) VALUES('detect',?,?,?) RETURNING id", (image_id, jsonb({'mode': mode}), tier)).fetchone()[0]
