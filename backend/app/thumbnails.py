from pathlib import Path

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
