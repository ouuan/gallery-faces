import shutil
import os
import tempfile
import logging
import json
from contextlib import contextmanager
from pathlib import Path
from PIL import Image, ImageOps
from .db import DATA, IMPORT, connect, settings, file_hash
from . import db as storage, thumbnails
from .vision import phash
from .media_cache import Unavailable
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


def store_original(path, digest, suffix):
    original = DATA / 'originals' / (digest + suffix)
    if not original.exists() or file_hash(original) != digest:
        with atomic_asset(original) as temporary:
            shutil.copyfile(path, temporary)
            if file_hash(temporary) != digest:
                raise ValueError('导入期间原文件发生变化，请重试')
    return original


def write_assets(path, digest, *, refresh=False):
    """Caller holds the database write transaction, shared with file cleanup."""
    with Image.open(path) as im:
        suffix = original_suffix(im, path)
        mode = 'frame' if getattr(im, 'n_frames', 1) > 1 else 'original'
        im.load()
        im = ImageOps.exif_transpose(im)
        width, height = im.size
        filename = digest + ".jpg"
        target = DATA / "images" / filename
        if mode == 'frame' and (refresh or not valid_image(target, 'jpeg')):
            with atomic_asset(target) as temporary:
                encode_display(im, temporary)
        thumbnail = DATA / 'thumbs' / thumbnails.filename(filename, thumbnails.WRITE_FORMAT)
        if refresh or not valid_image(thumbnail, thumbnails.WRITE_FORMAT):
            with atomic_asset(thumbnail) as temporary:
                thumbnails.encode(im, temporary)
    original = store_original(path, digest, suffix)
    return filename, width, height, original, mode, file_hash(thumbnail)


def retire_display(db, row):
    storage.queue_file_cleanup(db, row, [DATA / 'images' / row['filename']])


def record_location(db, image_id, path):
    resolved = path.resolve()
    if resolved.is_relative_to(IMPORT):
        db.execute("INSERT OR IGNORE INTO import_locations VALUES(?,?)", (image_id, str(resolved.relative_to(IMPORT))))


def import_file(path, raw, start=None, end=None, *, counts=None, task_id=None):
    meta = metadata(raw, path.name)
    if not in_date_range(meta, start, end):
        return None
    with connect(True) as db:
        image_id, outcome = import_media(db, path, meta)
        if image_id is None:
            return None
        if task_id is not None and db.execute('INSERT OR IGNORE INTO directory_items VALUES(?,?,?)',
                                              (task_id, str(path), image_id)).rowcount:
            field = '$.' + outcome
            db.execute('UPDATE tasks SET result=json_set(result,?,coalesce(json_extract(result,?),0)+1) WHERE id=?',
                       (field, field, task_id))
    if counts is not None:
        counts[outcome] += 1
    if outcome != 'skipped_trashed':
        finish_deduplication(image_id)
    return image_id


def import_media(db, path, meta, *, tier='bulk'):
    if publisher_blocked(db, meta):
        return None, 'blocked'
    known = source_image(db, meta)
    if known and known['hidden']:
        image = known
    else:
        digest = file_hash(path)
        if known and known['sha256'] != digest:
            raise ValueError('该来源的文件已变化，不能覆盖已收录的审核记录')
        image = db.execute('SELECT * FROM images WHERE sha256=?', (digest,)).fetchone()
    if image and image['hidden']:
        save_source(db, image['id'], meta)
        record_location(db, image['id'], path)
        return image['id'], 'skipped_trashed'
    filename, width, height, original, mode, thumbnail_digest = write_assets(path, digest)
    target = original if mode == 'original' else DATA / 'images' / filename
    if image:
        image_id = image['id']
        if mode == 'original' and image['display_mode'] != 'original':
            retire_display(db, image)
        if image['original_filename'] and image['original_filename'] != original.name:
            storage.queue_file_cleanup(db, image, [DATA / 'originals' / image['original_filename']])
    else:
        group = db.execute('INSERT INTO duplicate_groups DEFAULT VALUES').lastrowid
        image_id = db.execute(
            '''INSERT INTO images(id,sha256,filename,width,height,phash,group_id,file_size)
               VALUES((SELECT max(CAST(value AS INTEGER),coalesce((SELECT max(id) FROM images),0))+1
                       FROM private_config WHERE key='purged_image_id'),?,?,?,?,?,?,?)''',
            (digest, filename, width, height, phash(target), group, path.stat().st_size),
        ).lastrowid
        from .db import schedule_detection
        schedule_detection(db, image_id, tier=tier)
        db.execute('INSERT INTO pending_deduplications(image_id) VALUES(?)', (image_id,))
    db.execute(
        'UPDATE images SET display_mode=?,image_evicted=0,original_evicted=0,cache_retry_at=0,original_failures=0,original_lost=0,image_used=unixepoch(),original_used=unixepoch(),image_sha256=?,original_filename=?,file_size=? WHERE id=?',
        (mode, digest if mode == 'original' else file_hash(target), original.name, path.stat().st_size, image_id),
    )
    thumbnails.record(db, image_id, image, thumbnail_digest)
    save_source(db, image_id, meta)
    record_location(db, image_id, path)
    return image_id, 'skipped_existing' if image else 'imported'


def finish_deduplication(image_id):
    with connect() as db:
        if not db.execute("SELECT 1 FROM pending_deduplications WHERE image_id=?", (image_id,)).fetchone():
            return
    if deduplicate(image_id) is False:
        with connect(True) as db:
            db.execute('INSERT OR IGNORE INTO duplicate_backfill(image_id) SELECT id FROM images WHERE id=? AND hidden=0', (image_id,))
        return
    with connect(True) as db:
        db.execute("DELETE FROM pending_deduplications WHERE image_id=?", (image_id,))


def recover_deduplications(stop):
    with connect() as db:
        pending = [r[0] for r in db.execute("SELECT image_id FROM pending_deduplications ORDER BY image_id")]
    for image_id in pending:
        if stop.is_set():
            break
        try:
            finish_deduplication(image_id)
        except Exception:
            # Keep the durable entry for a later retry without blocking startup
            # for unrelated images when an existing file is unavailable.
            logging.getLogger(__name__).exception("Could not resume deduplication for image %s", image_id)


def pair_match(first, second, local, cached):
    def descriptor(row):
        return cached[row['id']][1] if row['id'] in cached else duplicate_index.features(row, local=local)

    first_features, second_features = descriptor(first), descriptor(second)
    near = any((int(left, 16) ^ int(right, 16)).bit_count() <= 10
               for left in (first['phash'], first_features.trimmed_hash) if left
               for right in (second['phash'], second_features.trimmed_hash) if right)
    aligned = None
    if not near:
        shapes = [(row['height'], row['width']) for row in (first, second)]
        aligned = duplicate_vision.geometry(first_features, second_features, shapes)
        if not aligned:
            return duplicate_vision.Match('no_geometry')
    left, right = [cached[row['id']][0] if row['id'] in cached else duplicate_index.pixels(row, local)
                   for row in (first, second)]
    return duplicate_vision.verify(left, right, first_features, second_features, aligned)


def consider_pair(first, second, config, *, local=False, cached=None):
    pair = tuple(sorted((first, second)))
    query = 'SELECT * FROM images WHERE group_id IN (SELECT group_id FROM images WHERE id IN (?,?)) ORDER BY id'
    state_query = '''SELECT (SELECT decision FROM duplicate_decisions WHERE a=?1 AND b=?2),
        (SELECT version FROM duplicate_checks WHERE a=?1 AND b=?2)'''

    def membership(rows):
        return [(row['id'], row['group_id'], row['hidden'], row['image_sha256']) for row in rows]

    def automatic(match, left, right):
        if match.score is None or match.score < float(config['ssim_threshold']):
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
            state = tuple(db.execute(state_query, pair).fetchone())
            if state[0] not in (None, 'pending') or state[1] == duplicate_vision.VERSION:
                return
            rows = db.execute(query, pair).fetchall()
        images = {row['id']: row for row in rows}
        if any(identifier not in images or images[identifier]['hidden'] for identifier in pair):
            return
        left, right = (images[identifier] for identifier in pair)
        match = pair_match(left, right, local, cached or {})
        auto = state[0] is None and automatic(match, left, right) and all(not row['hidden'] for row in rows)
        groups = (left['group_id'], right['group_id'])
        if auto and groups[0] != groups[1]:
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
            if tuple(db.execute(state_query, pair).fetchone()) != state:
                return
            if membership(rows) != membership(db.execute(query, pair)):
                continue
            if auto and groups[0] != groups[1]:
                auto = not db.execute('''SELECT 1 FROM duplicate_decisions d JOIN images l ON l.id=d.a
                    JOIN images r ON r.id=d.b WHERE decision='separate' AND
                    ((l.group_id=? AND r.group_id=?) OR (l.group_id=? AND r.group_id=?)) LIMIT 1''', (*groups, *reversed(groups))).fetchone()
                if auto:
                    db.execute('UPDATE images SET group_id=? WHERE group_id=?', tuple(images[identifier]['group_id'] for identifier in pair))
            if match.score is not None:
                outcome = 'auto' if auto and groups[0] != groups[1] else 'pending'
                db.execute('INSERT INTO duplicate_decisions VALUES(?,?,?,?) ON CONFLICT(a,b) DO UPDATE SET score=excluded.score',
                           (*pair, outcome, match.score))
                if state[0]:
                    outcome = 'updated'
            elif match.kind == 'different' and state[0] == 'pending':
                db.execute('DELETE FROM duplicate_decisions WHERE a=? AND b=?', pair)
                outcome = 'withdrawn'
            else:
                outcome = 'retained' if state[0] else 'excluded'
            db.execute('INSERT OR REPLACE INTO duplicate_checks VALUES(?,?,?,?,?,?)',
                       (*pair, duplicate_vision.VERSION, match.kind, json.dumps(match.rects) if match.rects else None, outcome))
            return


def deduplicate(image_id, *, local=False):
    with connect() as db:
        current = db.execute('SELECT * FROM images WHERE id=? AND hidden=0', (image_id,)).fetchone()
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
            others.update(other for (other,) in db.execute('''SELECT b FROM duplicate_decisions WHERE a=? AND decision='pending'
                UNION SELECT a FROM duplicate_decisions WHERE b=? AND decision='pending' ''', (image_id, image_id)))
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
