import shutil
import fcntl
import os
import tempfile
import logging
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
from PIL import Image, ImageOps
import sqlalchemy as sa
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from .upserts import replace_on_conflict
from .db import DATA, IMPORT, connect, settings, file_hash
from . import db as storage, thumbnails
from .vision import phash
from .media_cache import Unavailable, stamp
from . import duplicate_index, duplicate_vision
from .metadata import metadata, validate_url, source_image, save_source, in_date_range, publisher_blocked

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".avif"}
SUFFIXES = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp', 'AVIF': '.avif'}


@contextmanager
def atomic_asset(target):
    # Same filesystem for atomic replacement. Flush bytes and the directory
    # entry before the caller commits the corresponding database record.
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".asset-")
    temporary = Path(name)
    try:
        os.close(fd)
        yield temporary
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        temporary.replace(target)
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def valid_image(path, encoding=None):
    try:
        with Image.open(path) as image:
            if encoding and image.format.lower() != encoding:
                return False
            image.load()
        return True
    except (OSError, ValueError):
        return False


def encode_display(image, target):
    image.convert('RGB').save(target, format='JPEG', quality=97)


def original_suffix(image, path):
    if image.format not in SUFFIXES:
        raise ValueError('不支持的图片格式')
    return '.jpeg' if image.format == 'JPEG' and path.suffix.lower() == '.jpeg' else SUFFIXES[image.format]


@dataclass
class PreparedMedia:
    digest: str
    size: int
    filename: str
    width: int
    height: int
    original: Path
    mode: str
    display_hash: str
    thumbnail_hash: str | None
    phash: str | None
    files: list

    def publish(self):
        for temporary, target, reusable in self.files:
            if reusable is not None and stamp(target) == reusable:
                continue
            temporary.replace(target)
            descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


@contextmanager
def prepare_media(path, digest, *, refresh=False, thumbnail=True, calculate_phash=True, expected_display=None,
                  display_name=None, original_hint=None):
    with ExitStack() as stack:
        guard = stack.enter_context((DATA / 'prepared-media.lock').open('a'))
        fcntl.flock(guard, fcntl.LOCK_SH)
        files = []

        def stage(folder):
            handle = tempfile.NamedTemporaryFile(dir=DATA / folder, prefix='.prepared-', delete=False)
            handle.close()
            temporary = Path(handle.name)
            stack.callback(temporary.unlink, missing_ok=True)
            return temporary

        def finish(temporary, target, reusable):
            with temporary.open('rb') as stream:
                os.fsync(stream.fileno())
            files.append((temporary, target, reusable))

        raw = stage('originals')
        shutil.copyfile(path, raw)
        if file_hash(raw) != digest:
            raise ValueError('导入期间原文件发生变化，请重试')
        with Image.open(raw) as image:
            original = DATA / 'originals' / (digest + original_suffix(image, original_hint or path))
            before = stamp(original)
            try:
                reusable = before if before and file_hash(original) == digest else None
            except FileNotFoundError:
                reusable = None
            finish(raw, original, reusable)
            mode = 'frame' if getattr(image, 'n_frames', 1) > 1 else 'original'
            oriented = ImageOps.exif_transpose(image)
            width, height = oriented.size
            filename = display_name or digest + '.jpg'
            display = raw

            def derivative(folder, name, encoding, encode, expected=None):
                target = DATA / folder / name
                temporary = stage(folder)
                before = stamp(target)
                reusable = None
                if before and not refresh:
                    try:
                        shutil.copyfile(target, temporary)
                    except FileNotFoundError:
                        pass
                    else:
                        if valid_image(temporary, encoding) and (not expected or file_hash(temporary) == expected):
                            reusable = before
                if reusable is None:
                    encode(oriented, temporary)
                finish(temporary, target, reusable)
                return temporary

            if mode == 'frame':
                display = derivative('images', filename, 'jpeg', encode_display, expected_display)
            thumb = derivative('thumbs', thumbnails.filename(filename, thumbnails.WRITE_FORMAT), thumbnails.WRITE_FORMAT, thumbnails.encode) if thumbnail else None
        yield PreparedMedia(digest, raw.stat().st_size, filename, width, height, original, mode,
                            digest if mode == 'original' else file_hash(display), file_hash(thumb) if thumb else None,
                            phash(display) if calculate_phash else None, files)


def retire_display(db, row):
    storage.queue_file_cleanup(db, row, [DATA / 'images' / row['filename']])


def record_location(db, image_id, path):
    resolved = path.resolve()
    if resolved.is_relative_to(IMPORT):
        db.execute(pg_insert(model.ImportLocation).values(image_id=image_id, path=str(resolved.relative_to(IMPORT))).on_conflict_do_nothing())


def import_file(path, raw, start=None, end=None, *, counts=None, task_id=None):
    meta = metadata(raw, path.name)
    if not in_date_range(meta, start, end):
        return None
    with import_transaction(path, meta) as (db, prepared):
        if task_id is not None:
            from .vision import DetectionCancelled
            if not db.execute(
                sa.select(sa.literal(1))
                .select_from(model.Task)
                .where(model.Task.id == task_id, model.Task.status == 'running', model.Task.cancel_requested.is_(False))
            ).fetchone():
                raise DetectionCancelled()
        image_id, outcome = import_media(db, path, meta, prepared)
        if image_id is None:
            return None
        if task_id is not None:
            entry = pg_insert(model.DirectoryItem).values(task_id=task_id, path=str(path), image_id=image_id)
            if db.connection.scalar(entry.on_conflict_do_nothing().returning(model.DirectoryItem.task_id)) is not None:
                count = sa.func.coalesce(model.Task.result[outcome].as_integer(), 0) + 1
                db.execute(sa.update(model.Task).where(model.Task.id == task_id)
                           .values(result=model.Task.result.concat(sa.func.jsonb_build_object(sa.cast(outcome, sa.Text), count))))
    if counts is not None:
        counts[outcome] += 1
    if outcome != 'skipped_trashed':
        finish_deduplication(image_id)
    return image_id


@contextmanager
def import_transaction(path, meta):
    def skip(db):
        known = source_image(db, meta)
        return publisher_blocked(db, meta) or (known and known['hidden'])

    with connect() as db:
        skipped = skip(db)
    if skipped:
        with connect(True) as db:
            if skip(db):
                yield db, None
                return
    digest = file_hash(path)
    with connect() as db:
        image = db.execute(sa.select(model.Image.hidden).where(model.Image.sha256 == digest)).fetchone()
    if image and image['hidden']:
        with connect(True) as db:
            if db.execute(sa.select(sa.literal(1)).select_from(model.Image).where(model.Image.sha256 == digest, model.Image.hidden.is_(True))).fetchone():
                yield db, digest
                return
    with prepare_media(path, digest) as prepared, connect(True) as db:
        yield db, prepared


def import_media(db, path, meta, prepared, *, tier='bulk'):
    if publisher_blocked(db, meta):
        return None, 'blocked'
    known = source_image(db, meta)
    if known and known['hidden']:
        image = known
    else:
        digest = prepared if isinstance(prepared, str) else prepared.digest
        if known and known['sha256'] != digest:
            raise ValueError('该来源的文件已变化，不能覆盖已收录的审核记录')
        image = db.execute(sa.select(model.Image).where(model.Image.sha256 == digest)).fetchone()
    if image and image['hidden']:
        save_source(db, image['id'], meta)
        record_location(db, image['id'], path)
        return image['id'], 'skipped_trashed'
    prepared.publish()
    filename, original, mode = prepared.filename, prepared.original, prepared.mode
    if image:
        image_id = image['id']
        if mode == 'original' and image['display_mode'] != 'original':
            retire_display(db, image)
        if image['original_filename'] and image['original_filename'] != original.name:
            storage.queue_file_cleanup(db, image, [DATA / 'originals' / image['original_filename']])
    else:
        group = db.execute(sa.insert(model.DuplicateGroup).returning(model.DuplicateGroup.id)).fetchone()[0]
        image_id = db.execute(
            sa.insert(model.Image)
            .values(
                sha256=digest,
                filename=filename,
                width=prepared.width,
                height=prepared.height,
                phash=prepared.phash,
                group_id=group,
                file_size=prepared.size,
            )
            .returning(model.Image.id),
        ).fetchone()[0]
        from .db import schedule_detection
        schedule_detection(db, image_id, tier=tier)
        db.execute(sa.insert(model.PendingDeduplication).values(image_id=image_id))
    db.execute(
        sa.update(model.Image)
        .where(model.Image.id == image_id)
        .values(
            display_mode=mode,
            image_evicted=False,
            original_evicted=False,
            cache_retry_at=None,
            original_failures=0,
            original_lost=False,
            image_used=sa.extract('epoch', sa.func.statement_timestamp()),
            original_used=sa.extract('epoch', sa.func.statement_timestamp()),
            image_sha256=prepared.display_hash,
            original_filename=original.name,
            file_size=prepared.size,
        ),
    )
    thumbnails.record(db, image_id, image, prepared.thumbnail_hash)
    save_source(db, image_id, meta)
    record_location(db, image_id, path)
    return image_id, 'skipped_existing' if image else 'imported'


def finish_deduplication(image_id):
    with connect() as db:
        if not db.execute(sa.select(sa.literal(1)).select_from(model.PendingDeduplication).where(model.PendingDeduplication.image_id == image_id)).fetchone():
            return
    if deduplicate(image_id) is False:
        with connect(True) as db:
            db.execute(
                pg_insert(model.DuplicateBackfill)
                .from_select(['image_id'], sa.select(model.Image.id).where(model.Image.id == image_id, ~model.Image.hidden))
                .on_conflict_do_nothing()
            )
        return
    with connect(True) as db:
        db.execute(sa.delete(model.PendingDeduplication).where(model.PendingDeduplication.image_id == image_id))


def recover_deduplications(stop):
    with connect() as db:
        pending = [r[0] for r in db.execute(sa.select(model.PendingDeduplication.image_id).order_by(model.PendingDeduplication.image_id))]
    for image_id in pending:
        if stop.is_set():
            break
        try:
            finish_deduplication(image_id)
        except Exception:
            # Keep the durable entry for a later retry without blocking startup
            # for unrelated images when an existing file is unavailable.
            logging.getLogger(__name__).exception("Could not resume deduplication for image %s", image_id)


def pair_match(first, second, local, cached, classify_unregistered=True):
    def descriptor(row):
        return cached[row['id']][1] if row['id'] in cached else duplicate_index.features(row, local=local)

    first_features, second_features = descriptor(first), descriptor(second)
    near = any((int(left, 16) ^ int(right, 16)).bit_count() <= duplicate_vision.PHASH_CANDIDATE_DISTANCE
               for left in (first['phash'], first_features.trimmed_hash) if left
               for right in (second['phash'], second_features.trimmed_hash) if right)
    aligned = None
    if not near:
        shapes = [(row['height'], row['width']) for row in (first, second)]
        aligned = duplicate_vision.geometry(first_features, second_features, shapes)
        if not aligned and not classify_unregistered:
            return duplicate_vision.Match('no_geometry')
    left, right = [cached[row['id']][0] if row['id'] in cached else duplicate_index.pixels(row, local)
                   for row in (first, second)]
    if not near and not aligned:
        return duplicate_vision.edited_match(left, right, (duplicate_vision.bounds(left), duplicate_vision.bounds(right)), 'whole', False)
    return duplicate_vision.verify(left, right, first_features, second_features, aligned)


def consider_pair(first, second, config, *, local=False, cached=None):
    pair = tuple(sorted((first, second)))
    image, check, decision = model.Image, model.DuplicateCheck, model.DuplicateDecision
    pair_filter = image.id.in_(pair)
    pair_query = sa.select(image).where(pair_filter).order_by(image.id)
    state_query = sa.select(sa.select(decision.decision).where(decision.a == pair[0], decision.b == pair[1]).scalar_subquery(),
                            sa.select(check.version).where(check.a == pair[0], check.b == pair[1]).scalar_subquery())

    def membership(rows):
        return [(row['id'], row['group_id'], row['hidden'], row['image_sha256']) for row in rows]

    def automatic(match, left, right):
        if match.edits or match.score is None or match.score < float(config['ssim_threshold']):
            return False
        if match.kind == 'padding':
            return True
        if match.kind != 'whole' or not left['phash'] or not right['phash']:
            return False
        distance = (int(left['phash'], 16) ^ int(right['phash'], 16)).bit_count()
        ratio = abs(left['width'] * right['height'] / (left['height'] * right['width']) - 1)
        return distance <= int(config['phash_distance']) and ratio <= float(config['aspect_tolerance'])

    while True:
        with connect() as db:
            state = tuple(db.execute(state_query).fetchone())
            if state[0] not in (None, 'pending') or (state[1] or 0) >= duplicate_vision.VERSION:
                return
            rows = db.execute(pair_query).fetchall()
        if len(rows) != 2 or any(row['hidden'] for row in rows):
            return
        left, right = rows
        # Only a pending decision needs a precise unregistered negative tag:
        # distinct withdraws it, while no_geometry and uncertain retain it.
        match = pair_match(left, right, local, cached or {}, state[0] == 'pending')
        groups = (left['group_id'], right['group_id'])
        auto = state[0] is None and groups[0] != groups[1] and automatic(match, left, right)
        lock_filter = pair_filter
        if auto:
            lock_filter = image.group_id.in_(groups)
            with connect() as db:
                others = db.execute(sa.select(image).where(lock_filter, ~pair_filter)).fetchall()
            rows = sorted([*rows, *others], key=lambda row: row['id'])
            auto = all(not row['hidden'] for row in others)
        if auto:
            for member in rows:
                if member['group_id'] != groups[0]:
                    continue
                for other in rows:
                    if other['group_id'] != groups[1] or (member['id'], other['id']) == pair:
                        continue
                    try:
                        cross = pair_match(member, other, local, cached or {})
                    except (FileNotFoundError, Unavailable):
                        auto = False
                        break
                    if not automatic(cross, member, other):
                        auto = False
                        break
                if not auto:
                    break
        with connect(True) as db:
            locked = sa.select(image.id, image.group_id, image.hidden, image.image_sha256).where(lock_filter).order_by(image.id)
            if membership(rows) != [tuple(row) for row in db.execute(locked.with_for_update())]:
                continue
            # A concurrent merge can add members while SELECT FOR UPDATE waits
            # on the original rows. Re-read membership after acquiring the locks.
            if auto and membership(rows) != [tuple(row) for row in db.execute(locked)]:
                continue
            if tuple(db.execute(state_query).fetchone()) != state:
                return
            if auto:
                first_image, second_image = aliased(image), aliased(image)
                auto = not db.execute(
                    sa.select(decision.a)
                    .join(first_image, first_image.id == decision.a)
                    .join(second_image, second_image.id == decision.b)
                    .where(
                        decision.decision == 'separate',
                        sa.tuple_(first_image.group_id, second_image.group_id).in_([groups, groups[::-1]]),
                    )
                    .limit(1)
                ).fetchone()
                if auto:
                    db.execute(sa.update(image).where(image.group_id == groups[1]).values(group_id=groups[0]))
            if match.score is not None:
                outcome = 'auto' if auto else 'pending'
                db.execute(replace_on_conflict(decision, dict(a=pair[0], b=pair[1], decision=outcome, score=match.score), key=['a', 'b'], replace=['score']))
                if state[0]:
                    outcome = 'updated'
            elif match.kind in ('distinct', 'burst') and state[0] == 'pending':
                db.execute(sa.delete(model.DuplicateDecision).where(model.DuplicateDecision.a == pair[0], model.DuplicateDecision.b == pair[1]))
                outcome = 'withdrawn'
            else:
                outcome = 'retained' if state[0] else 'excluded'
            if outcome in ('excluded', 'withdrawn'):
                a_hash, b_hash = left['phash'], right['phash']
                if not a_hash or not b_hash or (int(a_hash, 16) ^ int(b_hash, 16)).bit_count() > duplicate_vision.PHASH_CANDIDATE_DISTANCE:
                    if state[1] is not None:
                        db.execute(sa.delete(check).where(check.a == pair[0], check.b == pair[1]))
                    return
            db.execute(
                replace_on_conflict(
                    check,
                    dict(
                        a=pair[0],
                        b=pair[1],
                        version=duplicate_vision.VERSION,
                        kind=match.kind,
                        tags=match.tags,
                        ssim=match.score,
                        rects=match.rects or None,
                        outcome=outcome,
                    ),
                    key=['a', 'b'],
                    replace=['version', 'kind', 'tags', 'ssim', 'rects', 'outcome'],
                )
            )
            return


def deduplicate(image_id, *, local=False):
    with connect() as db:
        current = db.execute(sa.select(model.Image).where(model.Image.id == image_id, model.Image.hidden.is_(False))).fetchone()
        if not current:
            return True
        config = settings(db)
    try:
        try:
            pixels = duplicate_index.pixels(current, True)
        except FileNotFoundError:
            if local:
                raise
            pixels = duplicate_index.pixels(current, False)
        descriptor = duplicate_index.features(current, local=local, image=pixels)
    except (FileNotFoundError, Unavailable):
        return False
    with connect() as db:
        others = set(duplicate_index.candidates(db, current, descriptor))
        if local:
            others.update(
                other
                for (other,) in db.execute(
                    sa.union(
                        sa.select(model.DuplicateDecision.b).where(
                            model.DuplicateDecision.a == image_id, model.DuplicateDecision.decision == 'pending'
                        ),
                        sa.select(model.DuplicateDecision.a).where(
                            model.DuplicateDecision.b == image_id, model.DuplicateDecision.decision == 'pending'
                        ),
                    )
                )
            )
    complete = True
    for other in sorted(others):
        try:
            consider_pair(image_id, other, config, local=local, cached={image_id: (pixels, descriptor)})
        except (FileNotFoundError, Unavailable):
            logging.getLogger(__name__).info('Deferring unavailable duplicate comparison %s/%s', image_id, other)
            complete = False
    return complete


def safe_directory(relative):
    path = (IMPORT / relative).resolve()
    if not path.is_relative_to(IMPORT) or not path.is_dir():
        raise ValueError("只能选择挂载的导入目录")
    return path
