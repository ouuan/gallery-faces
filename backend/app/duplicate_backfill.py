from datetime import timedelta
import logging

import sqlalchemy as sa

from . import schema as model
from . import db as storage, importer
from .media_cache import Unavailable
from .task_queue import finish_compute_round
from .duplicate_vision import VERSION, rect_matrix


logger = logging.getLogger(__name__)
jobs = model.DuplicateRecheck


def current_recheck():
    return sa.select(model.Task).where(
        model.Task.kind == 'duplicate_recheck', model.Task.payload['version'].astext == str(VERSION),
    ).order_by(model.Task.id.desc()).limit(1)


def ensure_recheck_task(db):
    lookup = current_recheck().with_only_columns(model.Task.id)
    existing = db.connection.scalar(lookup)
    if existing is not None:
        return existing
    remaining = sa.select(jobs.a).where(jobs.version == VERSION)
    if not db.connection.scalar(sa.select(remaining.exists())):
        return None
    # Serialize the initial count and creation, including against a concurrent
    # worker that may already have created and then cancelled this job.
    db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(f'duplicate_recheck:{VERSION}', 0))))
    existing = db.connection.scalar(lookup)
    if existing is not None:
        return existing
    pending = db.connection.scalar(remaining.with_only_columns(sa.func.count()))
    return db.connection.scalar(sa.insert(model.Task).values(
        kind='duplicate_recheck', payload={'version': VERSION}, tier='maintenance', total=pending,
    ).returning(model.Task.id))


def execute_recheck_task(task, *, cancel):
    for _ in range(8):
        if cancel() or not recheck_step(task['id']):
            break
    with storage.connect(True) as db:
        # Probe both ranges of duplicate_recheck_ready without scanning the backlog.
        remaining = sa.select(jobs.retry_at).where(jobs.version == VERSION).limit(1)
        next_job = db.execute(remaining.where(jobs.retry_at.is_(None))).fetchone()
        if not next_job:
            next_job = db.execute(remaining.where(jobs.retry_at.is_not(None)).order_by(jobs.retry_at)).fetchone()
        if not next_job:
            # Image deletion may have removed checkpoints by cascade.
            finish_compute_round(db, task['id'], status='done', stage='已完成',
                                 done=task['total'], result={'completed': task['total']})
        else:
            retry_at = next_job['retry_at']
            finish_compute_round(db, task['id'], status='queued', download_after=retry_at,
                                 stage='等待复查重试' if retry_at else '继续复查')


def recheck_progress(db):
    deferred = jobs.retry_at > sa.func.statement_timestamp()
    task = current_recheck().with_only_columns(model.Task.done, model.Task.total).subquery()
    completed = sa.func.coalesce(sa.select(task.c.done).scalar_subquery(), 0)
    total = sa.func.coalesce(sa.select(task.c.total).scalar_subquery(), sa.func.count() + completed)
    return dict(db.execute(sa.select(total.label('total'), completed.label('completed'),
        sa.func.count().filter(sa.or_(jobs.retry_at.is_(None), ~deferred)).label('pending'),
        sa.func.count().filter(deferred).label('deferred')).where(jobs.version == VERSION)).fetchone())


def recheck_step(task_id=None):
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
            if task_id is not None:
                db.execute(sa.update(model.Task).where(model.Task.id == task_id).values(done=model.Task.done + 1))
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


def run(stop):
    while not stop.is_set():
        try:
            worked = alignment_step()
        except Exception:
            logger.exception('Could not advance duplicate maintenance')
            worked = False
        stop.wait(.05 if worked else 30)
