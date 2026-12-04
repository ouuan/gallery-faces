import logging

from PIL import Image, ImageOps

from . import db as storage, importer, media_cache


def migrate_one(identifier):
    with storage.connect(True) as db:
        row = db.execute("SELECT * FROM images WHERE id=? AND hidden=0 AND display_mode='legacy'", (identifier,)).fetchone()
        if not row:
            return
        original = media_cache.asset_path(row, 'original')
        sources = [original, *(path for _, path in media_cache.locations(db, row))]
        source = next((path for path in sources if path and media_cache.matches_original(path, row['sha256'])), None)
        if not source:
            return
        with Image.open(source) as image:
            suffix = importer.original_suffix(image, original or source)
            frame = getattr(image, 'n_frames', 1) > 1
            image.load()
            oriented = ImageOps.exif_transpose(image)
            if oriented.size != (row['width'], row['height']):
                raise ValueError('Stored geometry differs from original')
            installed = importer.store_original(source, row['sha256'], suffix)
            if frame:
                display = media_cache.asset_path(row, 'image')
                if not importer.valid_image(display, 'jpeg') or storage.file_hash(display) != row['image_sha256']:
                    with importer.atomic_asset(display) as temporary:
                        importer.encode_display(oriented, temporary)
                digest = storage.file_hash(display)
            else:
                digest = row['sha256']
                importer.retire_display(db, row)
        if original and original != installed:
            storage.queue_file_cleanup(db, row, [original])
        db.execute('''UPDATE images SET display_mode=?,image_sha256=?,original_filename=?,image_evicted=0,
            original_used=CASE WHEN ? THEN original_used ELSE max(coalesce(original_used,0),coalesce(image_used,0)) END,
            original_evicted=0,original_lost=0,original_failures=0,cache_retry_at=0 WHERE id=?''',
                   ('frame' if frame else 'original', digest, installed.name, frame, identifier))


def run(stop):
    while not stop.is_set():
        after = 0
        while not stop.is_set():
            with storage.connect() as db:
                ids = db.execute("SELECT id FROM images WHERE hidden=0 AND display_mode='legacy' AND id>? ORDER BY id LIMIT 100", (after,)).fetchall()
            if not ids:
                break
            for identifier, in ids:
                if stop.is_set():
                    return
                try:
                    migrate_one(identifier)
                except Exception:
                    logging.getLogger(__name__).exception('Could not migrate display for image %s', identifier)
                after = identifier
        stop.wait(3600)
