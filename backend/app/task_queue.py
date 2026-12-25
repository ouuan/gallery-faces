from typing import Literal

import sqlalchemy as sa
from .schema import Task


Subtype = Literal['recognition', 'post', 'account', 'list', 'monitor_scheduled', 'monitor_now', 'monitor_initial',
                  'monitor_backfill', 'monitor', 'auto', 'highres', 'unknown', 'all_faces', 'deduplicate', 'duplicate_recheck', 'import', 'restore', 'avatar', 'trash_restore', 'cache_restore']
Tier = Literal['interactive', 'avatar', 'single', 'scheduled', 'bulk', 'maintenance']
TIERS = ('avatar', 'single', 'scheduled', 'bulk', 'maintenance')


def priority(column):
    return sa.case({tier: rank for rank, tier in enumerate(TIERS)}, value=column)


def increment_result(task_id, outcome, **values):
    count = sa.func.coalesce(Task.result[outcome].as_integer(), 0) + 1
    result = Task.result.concat(sa.func.jsonb_build_object(sa.cast(outcome, sa.Text), count))
    return sa.update(Task).where(Task.id == task_id).values(done=Task.done + 1, result=result, **values)


def finish_compute_round(db, task_id, *, status, stage, download_after=None, **values):
    # A cancellation may arrive during the last comparison.
    cancelled = Task.cancel_requested
    now = sa.func.statement_timestamp()
    db.execute(sa.update(Task).where(Task.id == task_id).values(
        status=sa.case((cancelled, 'cancelled'), else_=status),
        stage=sa.case((cancelled, '已取消'), else_=stage),
        finished_at=sa.case((cancelled, now), else_=None if status == 'queued' else now),
        download_after=sa.case((cancelled, None), else_=download_after) if download_after is not None else None,
        **values,
    ))
