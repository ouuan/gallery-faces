import logging

import sqlalchemy as sa

from . import schema as model
from . import db as storage, importer, media_cache


def migrate_one(identifier):
    with storage.connect() as db:
        row = db.execute(sa.select(model.Image).where(model.Image.id == identifier, model.Image.hidden.is_(False), model.Image.display_mode == 'legacy')).fetchone()
        if not row:
            return
        original = media_cache.asset_path(row, 'original')
        sources = [original, *(path for _, path in media_cache.locations(db, row))]
    source = next((path for path in sources if path and media_cache.matches_original(path, row['sha256'])), None)
    if not source:
        return
    with importer.prepare_media(source, row['sha256'], thumbnail=False, calculate_phash=False,
                                expected_display=row['image_sha256'], display_name=row['filename'], original_hint=original) as media, storage.connect(True) as db:
        current = db.execute(sa.select(model.Image).where(model.Image.id == identifier)).fetchone()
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
        db.execute(
            sa.update(model.Image)
            .values(
                display_mode=media.mode,
                image_sha256=media.display_hash,
                original_filename=installed.name,
                image_evicted=False,
                original_used=sa.case(
                    (sa.literal(frame).is_(True), model.Image.original_used),
                    else_=sa.func.greatest(
                        sa.func.coalesce(model.Image.original_used, 0), sa.func.coalesce(model.Image.image_used, 0)
                    ),
                ),
                original_evicted=False,
                original_lost=False,
                original_failures=0,
                cache_retry_at=None,
            )
            .where(model.Image.id == identifier)
        )


def run(stop):
    while not stop.is_set():
        after = 0
        while not stop.is_set():
            with storage.connect() as db:
                ids = db.execute(
                    sa.select(model.Image.id)
                    .where(model.Image.hidden.is_(False), model.Image.display_mode == 'legacy', model.Image.id > after)
                    .order_by(model.Image.id)
                    .limit(100)
                ).fetchall()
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
