from datetime import timedelta
import logging

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from . import schema as model
from . import db as storage, importer
from .media_cache import Unavailable
from .duplicate_vision import VERSION, rect_matrix


logger = logging.getLogger(__name__)
jobs = model.DuplicateRecheck


def current_recheck():
    return sa.select(model.Task).where(
        model.Task.kind == 'duplicate_recheck', model.Task.payload['version'].astext == str(VERSION),
    ).order_by(model.Task.id.desc()).limit(1)


def ensure_recheck_task(db):
    existing = db.execute(current_recheck()).fetchone()
    if existing:
        return existing['id']
    pending = db.connection.scalar(sa.select(sa.func.count()).select_from(jobs).where(jobs.version == VERSION))
    if not pending:
        return None
    created = db.connection.scalar(insert(model.Task).values(
        kind='duplicate_recheck', payload={'version': VERSION}, tier='maintenance', total=pending,
    ).on_conflict_do_nothing().returning(model.Task.id))
    return created or db.execute(current_recheck()).fetchone()['id']


def execute_recheck_task(task):
    for _ in range(8):
        if not recheck_step():
            break
    with storage.connect(True) as db:
        progress = recheck_progress(db)
        completed = max(0, progress['total'] - progress['pending'] - progress['deferred'])
        if progress['pending'] == 0 and progress['deferred'] == 0:
            db.execute(sa.update(model.Task).where(model.Task.id == task['id']).values(
                status='done', stage='已完成', done=completed, total=progress['total'],
                finished_at=sa.func.statement_timestamp(), result={'completed': completed},
            ))
        else:
            waiting = progress['pending'] == 0
            retry_at = sa.select(sa.func.min(jobs.retry_at)).where(jobs.version == VERSION).scalar_subquery()
            db.execute(sa.update(model.Task).where(model.Task.id == task['id']).values(
                status='queued', stage='等待复查重试' if waiting else '继续复查',
                done=completed, total=progress['total'], finished_at=None,
                download_after=retry_at if waiting else None,
            ))


def recheck_progress(db):
    deferred = jobs.retry_at > sa.func.statement_timestamp()
    task = current_recheck().with_only_columns(model.Task.done, model.Task.total).subquery()
    completed = sa.func.coalesce(sa.select(task.c.done).scalar_subquery(), 0)
    total = sa.func.coalesce(sa.select(task.c.total).scalar_subquery(), sa.func.count() + completed)
    return dict(db.execute(sa.select(total.label('total'), completed.label('completed'),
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
