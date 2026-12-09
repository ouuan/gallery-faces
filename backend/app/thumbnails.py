import hashlib
import logging
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

import sqlalchemy as sa

from . import schema as model
from . import db as storage


FORMATS = {'jpeg': ('.jpg', 'image/jpeg'), 'webp': ('.webp', 'image/webp')}
WRITE_FORMAT = 'webp'


def filename(display, encoding):
    return str(Path(display).with_suffix(FORMATS[encoding][0]))


def name(row):
    return filename(row['filename'], row['thumbnail_format'])


def open_file(row):
    try:
        return (storage.DATA / 'thumbs' / name(row)).open('rb'), row
    except FileNotFoundError:
        with storage.connect() as db:
            current = db.execute(sa.select(model.Image).where(model.Image.id == row['id'])).fetchone()
        if not current or name(row) == name(current):
            raise
        return (storage.DATA / 'thumbs' / name(current)).open('rb'), current


def available(row):
    if (storage.DATA / 'thumbs' / name(row)).is_file():
        return True
    try:
        handle, _ = open_file(row)
    except FileNotFoundError:
        return False
    handle.close()
    return True


def encode(image, output):
    image.thumbnail((640, 640))
    image.convert('RGB').save(output, format=WRITE_FORMAT, quality=85)


def record(db, image_id, old, digest):
    if old and old['thumbnail_format'] != WRITE_FORMAT:
        storage.queue_file_cleanup(db, old, [storage.DATA / 'thumbs' / name(old)])
    db.execute(sa.update(model.Image).values(thumbnail_format=WRITE_FORMAT, thumbnail_sha256=digest).where(model.Image.id == image_id))


def sources(row):
    from .media_cache import asset_path, locations

    original = asset_path(row, 'original')
    if original:
        yield original
    with storage.connect() as db:
        mounted = list(locations(db, row))
    for _, path in mounted:
        try:
            if storage.file_hash(path) == row['sha256']:
                yield path
        except OSError:
            continue
    yield storage.DATA / 'images' / row['filename']
    yield storage.DATA / 'thumbs' / name(row)


def convert(row):
    from .importer import atomic_asset

    for source in sources(row):
        try:
            with Image.open(source) as image, BytesIO() as output:
                encode(ImageOps.exif_transpose(image), output)
                data = output.getvalue()
            break
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    else:
        raise ValueError('No decodable local thumbnail source')

    digest = hashlib.sha256(data).hexdigest()
    with storage.connect(True) as db:
        current = db.execute(sa.select(model.Image).where(model.Image.id == row['id'])).fetchone()
        if not current or any(current[key] != row[key] for key in ('sha256', 'filename', 'thumbnail_format', 'thumbnail_sha256')):
            return
        target = storage.DATA / 'thumbs' / filename(row['filename'], WRITE_FORMAT)
        owner = db.execute(
            sa.select(model.Image.thumbnail_sha256)
            .where(model.Image.filename == row['filename'], model.Image.thumbnail_format == WRITE_FORMAT)
            .limit(1)
        ).fetchone()
        if owner:
            digest = storage.file_hash(target)
            if owner['thumbnail_sha256'] != digest:
                raise ValueError('Shared thumbnail does not match its recorded hash')
        else:
            with atomic_asset(target) as temporary:
                temporary.write_bytes(data)
        record(db, row['id'], row, digest)


def migrate(stop):
    after = 0
    while not stop.is_set():
        with storage.connect() as db:
            rows = db.execute(sa.select(model.Image).where(model.Image.thumbnail_format == 'jpeg', model.Image.id > after).order_by(model.Image.id).limit(100)).fetchall()
        if not rows:
            return
        for row in rows:
            if stop.is_set():
                return
            try:
                convert(row)
            except Exception:
                logging.getLogger(__name__).exception('Could not migrate thumbnail for image %s', row['id'])
        after = rows[-1]['id']
