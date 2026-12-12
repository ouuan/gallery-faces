from datetime import timedelta
import logging
import time

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from . import schema as model
from . import db as storage, duplicate_index, importer
from .media_cache import Unavailable
from .duplicate_vision import VERSION, rect_matrix


logger = logging.getLogger(__name__)
jobs = model.DuplicateRecheck


def recheck_progress(db):
    deferred = jobs.retry_at > sa.func.statement_timestamp()
    counters = model.DuplicateRecheckProgress
    completed = sa.func.coalesce(sa.select(counters.completed).where(counters.version == VERSION).scalar_subquery(), 0)
    return dict(db.execute(sa.select((sa.func.count() + completed).label('total'), completed.label('completed'),
        sa.func.count().filter(sa.or_(jobs.retry_at.is_(None), ~deferred)).label('pending'),
        sa.func.count().filter(deferred).label('deferred')).where(jobs.version == VERSION)).fetchone())


def recheck_step():
    with storage.connect() as db:
        # Each range follows duplicate_recheck_ready in index order.
        claim = (sa.select(jobs).where(jobs.version == VERSION)
                 .order_by(jobs.retry_at, jobs.a, jobs.b).limit(1).with_for_update(skip_locked=True))
        job = db.execute(claim.where(jobs.retry_at.is_(None))).fetchone()
        if not job:
            job = db.execute(claim.where(jobs.retry_at <= sa.func.statement_timestamp())).fetchone()
        if not job:
            return False
        key = (jobs.a == job['a'], jobs.b == job['b'], jobs.version == VERSION)
        try:
            importer.consider_pair(job['a'], job['b'], storage.settings(db), local=True)
        except (OSError, Unavailable):
            values = dict(retry_at=sa.func.statement_timestamp() + timedelta(hours=1))
        except Exception:
            logger.exception('Could not recheck duplicate pair %s/%s', job['a'], job['b'])
            values = dict(retry_at=sa.func.statement_timestamp() + timedelta(hours=1))
        else:
            db.execute(sa.delete(jobs).where(*key))
            counters = model.DuplicateRecheckProgress
            db.execute(insert(counters).values(version=VERSION, completed=1).on_conflict_do_update(
                index_elements=[counters.version], set_={'completed': counters.completed + 1}))
            return True
        db.execute(sa.update(jobs).where(*key).values(**values))
        return True


def alignment_step():
    alignment = model.DuplicateAlignment
    with storage.connect() as db:
        job = db.execute(sa.select(alignment.a, alignment.b)
            .where(alignment.retry_at <= sa.func.statement_timestamp())
            .order_by(alignment.retry_at, alignment.a, alignment.b)
            .limit(1).with_for_update(skip_locked=True)).fetchone()
        if not job:
            return False
        a, b = job
        check = model.DuplicateCheck
        evidence = db.execute(sa.select(check.tags, check.rects).where(check.a == a, check.b == b)).fetchone()
        try:
            if (evidence and evidence['rects'] and not {'rotation', 'flip', 'no_geometry', 'legacy_difference'}
                    .intersection(evidence['tags'])):
                matrix = rect_matrix(evidence['rects'])
            else:
                images = db.execute(sa.select(model.Image).where(model.Image.id.in_((a, b)))
                                    .order_by(model.Image.id)).fetchall()
                matrix = importer.pair_match(*images, local=True, cached={}).matrix
        except (OSError, Unavailable):
            values = dict(retry_at=sa.func.statement_timestamp() + timedelta(hours=1))
        except Exception:
            logger.exception('Could not recover alignment for pair %s/%s', a, b)
            values = dict(retry_at=sa.func.statement_timestamp() + timedelta(hours=1))
        else:
            values = dict(matrix=matrix, retry_at=None)
        db.execute(sa.update(alignment).where(alignment.a == a, alignment.b == b).values(**values))
        return True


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
    logger.setLevel(logging.INFO)
    phase = None
    previous = None
    next_report = 0.
    while not stop.is_set():
        try:
            now = time.monotonic()
            if phase != 'complete' and now >= next_report:
                with storage.connect() as db:
                    progress = recheck_progress(db)
                state = ('running' if progress['pending'] else 'waiting for retry' if progress['deferred'] else 'complete')
                if state != phase or progress != previous:
                    event = state
                    if state == 'running' and phase != state:
                        event = 'resuming' if progress['completed'] or progress['deferred'] or phase else 'starting'
                    logger.info('Duplicate recheck %s version=%d completed=%d/%d pending=%d deferred=%d',
                                event, VERSION, progress['completed'], progress['total'], progress['pending'], progress['deferred'])
                    previous = progress
                next_report = time.monotonic() + 60
                phase = state
            worked = duplicate_index.compress_batch()
            worked = step() or worked
            if not worked and phase == 'running':
                for _ in range(8):
                    if stop.is_set():
                        break
                    if not recheck_step():
                        next_report = 0.
                        break
                    worked = True
            if not worked:
                worked = alignment_step()
        except Exception:
            logging.getLogger(__name__).exception('Could not advance duplicate backfill')
            worked = False
        stop.wait(.05 if worked else 30)
