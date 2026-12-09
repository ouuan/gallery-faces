from datetime import timedelta
import logging

import sqlalchemy as sa

from . import schema as model
from . import db as storage, duplicate_index, importer
from .media_cache import Unavailable


def step():
    with storage.connect() as db:
        job = None
        for phase in (0, 1):
            job = db.execute(
                sa.select(model.DuplicateBackfill.phase, model.Image)
                .select_from(model.DuplicateBackfill)
                .join(model.Image, model.Image.id == model.DuplicateBackfill.image_id)
                .where(
                    model.DuplicateBackfill.phase == phase,
                    sa.or_(
                        model.DuplicateBackfill.retry_at.is_(None),
                        model.DuplicateBackfill.retry_at <= sa.func.statement_timestamp(),
                    ),
                )
                .order_by(model.DuplicateBackfill.retry_at, model.DuplicateBackfill.image_id)
                .limit(1)
            ).fetchone()
            if job:
                break
    if not job:
        return False
    identifier, phase = job['id'], job['phase']
    try:
        complete = True
        if phase == 0:
            duplicate_index.features(job, local=True)
        else:
            complete = importer.deduplicate(identifier, local=True)
    except (OSError, Unavailable):
        complete = False
    except Exception:
        logging.getLogger(__name__).exception('Duplicate backfill deferred image %s', identifier)
        complete = False
    with storage.connect(True) as db:
        if not complete:
            db.execute(
                sa.update(model.DuplicateBackfill)
                .values(retry_at=sa.func.statement_timestamp() + timedelta(hours=1))
                .where(model.DuplicateBackfill.image_id == identifier, model.DuplicateBackfill.phase == phase)
            )
        elif phase == 0:
            db.execute(
                sa.update(model.DuplicateBackfill)
                .values(phase=1, retry_at=None)
                .where(model.DuplicateBackfill.image_id == identifier, model.DuplicateBackfill.phase == 0)
            )
        else:
            db.execute(sa.delete(model.DuplicateBackfill).where(model.DuplicateBackfill.image_id == identifier, model.DuplicateBackfill.phase == 1))
            db.execute(sa.delete(model.PendingDeduplication).where(model.PendingDeduplication.image_id == identifier))
    return True


def run(stop):
    while not stop.is_set():
        try:
            worked = duplicate_index.compress_batch()
            worked = step() or worked
        except Exception:
            logging.getLogger(__name__).exception('Could not advance duplicate backfill')
            worked = False
        stop.wait(.05 if worked else 30)
