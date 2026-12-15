"""Compare and resolve active downloads while holding the source or monitor lock."""
from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field

from .schema import Task
from .security import download_url


class Resolution(BaseModel):
    confirmed_ids: list[int] = Field(min_length=1)
    # An empty selection keeps all existing downloads.
    replace_ids: list[int]


class RetryInput(BaseModel):
    resolution: Resolution | None = None


class TaskSummary(BaseModel):
    id: int | None
    subtype: str
    start: str | None
    end: str | None
    scope: dict[str, bool]
    hashtags: list[str]
    status: str
    stage: str
    done: int
    imported: int


class TaskConflict(BaseModel):
    kind: Literal['download', 'monitor']
    url: str
    requested: TaskSummary
    existing: list[TaskSummary]


class ImportResult(BaseModel):
    value: str
    status: Literal['queued', 'duplicate', 'invalid', 'conflict']
    task_id: int | None = None
    conflict: TaskConflict | None = None


class ActionResult(BaseModel):
    ok: bool
    task: dict | None = None
    task_id: int | None = None
    conflict: TaskConflict | None = None
    duplicate: bool = False


def source_url(value):
    platform, url = download_url(value)
    if platform == 'x':
        return url.replace('https://twitter.com/', 'https://x.com/').lower()
    # Instagram post shortcodes are case sensitive.
    return url if url.startswith(('https://instagram.com/p/', 'https://instagram.com/reel/',
                                  'https://instagram.com/tv/')) else url.lower()


def cancel_tasks(db, condition):
    queued = Task.status == 'queued'
    db.execute(sa.update(Task).where(condition, Task.status.in_(['queued', 'running'])).values(
        cancel_requested=True,
        status=sa.case((queued, 'cancelled'), else_=Task.status),
        stage=sa.case((queued, '已取消'), else_=Task.stage),
        finished_at=sa.case((queued, sa.func.statement_timestamp()), else_=Task.finished_at),
    ))


def summary(payload, subtype, row=None):
    return TaskSummary(
        id=row['id'] if row else None, subtype=subtype,
        start=payload.get('start'), end=payload.get('end'),
        scope=payload.get('scope', {}), hashtags=payload.get('hashtags', []),
        status=row['status'] if row else 'new', stage=row['stage'] if row else '待提交',
        done=row['done'] if row else 0, imported=row['result'].get('imported', 0) if row else 0,
    )


def resolve(db, kind, payload, subtype, existing, choice, retry=None):
    if not existing:
        return None
    ids = {row['id'] for row in existing}
    if choice and ids <= set(choice.confirmed_ids):
        replace = ids.intersection(choice.replace_ids)
        if replace == ids or (kind == 'download' and (replace or not choice.replace_ids)):
            if replace:
                cancel_tasks(db, Task.id.in_(replace))
            return None
    return TaskConflict(kind=kind, url=payload['url'], requested=summary(payload, subtype, retry),
                        existing=[summary(row['payload'], row['subtype'], row) for row in existing])


def lock_sources(db, urls):
    # There may be no task row to lock. Take locks in the same order for overlapping batches.
    for url in sorted(set(urls)):
        db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended('download:' + url, 0))))


def check_download(db, payload, choice, retry=None):
    url = source_url(payload['url'])
    stored = Task.payload['url'].as_string()
    if url.startswith('https://x.com/'):
        stored = sa.func.replace(sa.func.lower(stored), 'https://twitter.com/', 'https://x.com/')
    elif not url.startswith(('https://instagram.com/p/', 'https://instagram.com/reel/', 'https://instagram.com/tv/')):
        stored = sa.func.lower(stored)
    existing = db.execute(sa.select(Task).where(
        Task.kind == 'download', stored == url, Task.status.in_(['queued', 'running']),
        Task.cancel_requested.is_(False),
    ).order_by(Task.id).with_for_update()).fetchall()
    if existing and existing[0]['subtype'] == 'post':
        return dict(status='duplicate', task_id=existing[0]['id'])
    subtype = 'list' if '/i/lists/' in url else 'account'
    conflict = resolve(db, 'download', payload, subtype, existing, choice, retry)
    if conflict:
        return dict(status='conflict', conflict=conflict)


def create_download(db, url, start, end, hashtags, scope, choice):
    payload = dict(url=url, start=start, end=end, hashtags=hashtags, scope=scope)
    result = check_download(db, payload, choice)
    if result:
        return result
    tid = db.execute(sa.insert(Task).values(kind='download', payload=payload).returning(Task.id)).fetchone()[0]
    return dict(status='queued', task_id=tid)
