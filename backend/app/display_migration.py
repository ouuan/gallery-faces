import logging

from . import db as storage, importer, media_cache


def migrate_one(identifier):
    with storage.connect() as db:
        row = db.execute("SELECT * FROM images WHERE id=? AND hidden=false AND display_mode='legacy'", (identifier,)).fetchone()
        if not row:
            return
        original = media_cache.asset_path(row, 'original')
        sources = [original, *(path for _, path in media_cache.locations(db, row))]
    source = next((path for path in sources if path and media_cache.matches_original(path, row['sha256'])), None)
    if not source:
        return
    with importer.prepare_media(source, row['sha256'], thumbnail=False, calculate_phash=False,
                                expected_display=row['image_sha256'], display_name=row['filename'], original_hint=original) as media, storage.connect(True) as db:
        current = db.execute('SELECT * FROM images WHERE id=?', (identifier,)).fetchone()
        if not current or any(current[key] != row[key] for key in ('hidden', 'display_mode', 'sha256', 'original_filename', 'image_sha256')):
            return
        if (media.width, media.height) != (row['width'], row['height']):
            raise ValueError('Stored geometry differs from original')
        media.publish()
        installed = media.original
        frame = media.mode == 'frame'
        if not frame:
            importer.retire_display(db, row)
        if original and original != installed:
            storage.queue_file_cleanup(db, row, [original])
        db.execute('''UPDATE images SET display_mode=?,image_sha256=?,original_filename=?,image_evicted=false,
            original_used=CASE WHEN ? IS TRUE THEN original_used ELSE greatest(coalesce(original_used,0),coalesce(image_used,0)) END,
            original_evicted=false,original_lost=false,original_failures=0,cache_retry_at=NULL WHERE id=?''',
                   (media.mode, media.display_hash, installed.name, frame, identifier))


def run(stop):
    while not stop.is_set():
        after = 0
        while not stop.is_set():
            with storage.connect() as db:
                ids = db.execute("SELECT id FROM images WHERE hidden=false AND display_mode='legacy' AND id>? ORDER BY id LIMIT 100", (after,)).fetchall()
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
