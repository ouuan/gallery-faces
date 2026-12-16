"""Persistent publisher scheduling; mutations use row locks and transactions."""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import download_queue as downloads, schema as model
from .db import connect
from .download_accounts import retry_bindings
from .hashtags import Hashtags
from .security import download_url
from .feed_scope import XScope, InstagramScope


def monitor_scope(platform, options):
    model = XScope if platform == 'x' else InstagramScope
    if options is None or not options.model_fields_set:
        return model().model_dump()
    if not isinstance(options, model):
        raise HTTPException(422, '抓取范围与监控平台不匹配')
    return options.model_dump()


def saved_scope(row):
    defaults = monitor_scope(row['platform'], None)
    return defaults | row['scope']

def now():
    return datetime.now(timezone.utc).replace(microsecond=0)

def instant(value):
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if date.tzinfo is None or 'T' not in value:
            raise ValueError()
        return date.astimezone(timezone.utc).replace(microsecond=0)
    except (ValueError, OverflowError):
        raise HTTPException(400, '请选择带时区的日期时间；旧日期链接请重新选择') from None

def date_bounds(start, end):
    lower, upper = instant(start) if start else None, instant(end) if end else None
    if lower and upper and lower >= upper:
        raise HTTPException(400, '结束时间必须晚于开始时间')
    return lower, upper

def download_bounds(start, end):
    return tuple(value.isoformat().replace('+00:00', 'Z') if value else None
                 for value in date_bounds(start, end))

def monitor_url(row):
    return f"https://{'x.com' if row['platform'] == 'x' else 'www.instagram.com'}/{row['username']}/"

def active(db, mid):
    return db.execute(
        sa.select(model.Task).where(
            model.Task.kind == 'monitor',
            sa.cast(model.Task.payload['monitor_id'].as_string(), sa.BigInteger) == mid,
            model.Task.status.in_(['queued', 'running']),
            model.Task.cancel_requested.is_(False),
        ).with_for_update()
    ).fetchone()

def progress_time(task):
    payload = task['payload']
    # Older tasks have an explicit download limit, even when retried later.
    saved = payload.get('end') or payload.get('cursor_started_at')
    return instant(saved) if saved else task['started_at'].replace(microsecond=0)

def enqueue(db, mid, *, retry=None, trigger='monitor_now', tier=None, manual=False, choice=None):
    row = db.execute(sa.select(model.Monitor).where(model.Monitor.id == mid).with_for_update()).fetchone()
    if not row:
        raise HTTPException(404, '监控不存在')
    old = active(db, mid)
    if old and not (manual or retry):
        return old['id']
    if retry:
        payload = retry['payload']
        if payload.get('generation') != row['generation']:
            raise HTTPException(409, '监控起点已更改，请立刻更新')
    else:
        lower = row['start_at'].isoformat().replace('+00:00', 'Z')
        if row['progress_at']:
            overlap = (row['progress_at'] - timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            lower = max(lower, overlap)
        payload = dict(monitor_id=mid, generation=row['generation'], trigger=trigger, mode='incremental', start=lower, end=None,
                       hashtags=row['hashtags'],
                       scope=saved_scope(row),
                       url=monitor_url(row))
    if old:
        conflict = downloads.resolve(db, 'monitor', payload, retry['subtype'] if retry else trigger,
                                     [old], choice, retry)
        if conflict:
            return conflict
    if retry:
        cursor = model.DownloadCursor
        checkpoint = db.connection.scalar(sa.select(cursor.cursor).where(cursor.task_id == retry['id']))
        if payload['mode'] == 'incremental' and not payload.get('end'):
            # Resuming a page skips newer posts until the next incremental check.
            payload = payload.copy()
            if checkpoint:
                payload['cursor_started_at'] = progress_time(retry).isoformat().replace('+00:00', 'Z')
            else:
                payload.pop('cursor_started_at', None)
    task_id = db.execute(sa.insert(model.Task).values(kind='monitor', payload=payload, tier=retry['tier'] if retry else tier).returning(model.Task.id)).fetchone()[0]
    if retry:
        retry_bindings(db, retry['id'], task_id)
        if checkpoint:
            db.execute(sa.insert(cursor).values(task_id=task_id, cursor=checkpoint))
    return task_id

def cancel(db, mid):
    downloads.cancel_tasks(db, sa.and_(
        model.Task.kind == 'monitor',
        sa.cast(model.Task.payload['monitor_id'].as_string(), sa.BigInteger) == mid,
    ))

def finish(db, task):
    payload = task['payload']
    current = db.execute(sa.select(model.Task).where(model.Task.id == task['id'])).fetchone()
    completed = now()
    row = db.execute(sa.select(model.Monitor).where(model.Monitor.id == payload['monitor_id'], model.Monitor.generation == payload['generation'])).fetchone()
    if not row:
        return
    due = completed + timedelta(minutes=row['interval_minutes'])
    db.execute(
        sa.update(model.Monitor)
        .values(
            last_checked_at=completed,
            last_task_id=task['id'],
            next_check_at=due if payload['mode'] == 'incremental' else row['next_check_at'],
        )
        .where(model.Monitor.id == row['id'])
    )
    if current['status'] == 'done' and payload['mode'] == 'incremental':
        db.execute(
            sa.update(model.Monitor)
            .values(
                progress_at=sa.func.greatest(
                    sa.func.coalesce(model.Monitor.progress_at, model.Monitor.start_at), progress_time(current)
                )
            )
            .where(model.Monitor.id == row['id'])
        )

def schedule_due():
    with connect(True) as db:
        for row in db.execute(sa.select(model.Monitor.id).where(model.Monitor.paused == 0, model.Monitor.next_check_at <= now())
                              .order_by(model.Monitor.id).with_for_update(skip_locked=True)).fetchall():
            enqueue(db, row['id'], trigger='monitor_scheduled')

class Create(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: XScope | InstagramScope | None = None
    hashtags: Hashtags = Field(default_factory=list)
    platform: Literal['instagram', 'x']
    username: str = Field(min_length=1, max_length=100)
    interval_minutes: int = Field(default=60, ge=5)
    start: str = ''

class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: XScope | InstagramScope | None = None
    hashtags: Hashtags | None = None
    interval_minutes: int | None = Field(default=None, ge=5)
    paused: bool | None = None

ResumeMode = Literal['catch_up', 'new', 'start']

class Resume(BaseModel):
    mode: ResumeMode = 'catch_up'
    start: str = ''

class Batch(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    action: Literal['delete', 'update', 'download', 'interval', 'scope', 'pause', 'resume']
    start: str = ''
    end: str = ''
    resolutions: dict[int, downloads.Resolution] = Field(default_factory=dict)
    mode: ResumeMode = 'catch_up'
    interval_minutes: int | None = Field(default=None, ge=5)
    scope: XScope | InstagramScope | None = None

class TaskResult(BaseModel):
    task_id: int

class Created(TaskResult):
    id: int

class BatchResult(BaseModel):
    id: int
    status: Literal['deleted', 'queued', 'updated', 'paused', 'resumed', 'conflict', 'error']
    conflict: downloads.TaskConflict | None = None
    task_id: int | None = None
    error: str | None = None

class Candidate(BaseModel):
    platform: str
    username: str
    label: str | None

class Monitor(BaseModel):
    scope: XScope | InstagramScope
    hashtags: list[str]
    id: int
    platform: str
    username: str
    nickname: str | None
    interval_minutes: int
    paused: int
    start_at: datetime
    progress_at: datetime | None
    next_check_at: datetime
    last_checked_at: datetime | None
    last_task_id: int | None
    generation: int
    last_status: str | None
    last_result: dict | None
    last_error: str | None
    active_task_id: int | None

def listing() -> list[Monitor]:
    with connect() as db:
        monitor, task, post = model.Monitor, model.Task, model.Post
        author = (sa.select(sa.func.trim(post.author_name)).where(post.platform == monitor.platform,
                  sa.func.lower(post.author) == monitor.username, sa.func.trim(post.author_name) != '').order_by(post.id.desc()).limit(1).scalar_subquery())
        names = (sa.select(sa.func.string_agg(model.Person.name, '、')).join(model.Account, model.Account.person_id == model.Person.id)
                 .where(model.Account.platform == monitor.platform, sa.func.lower(model.Account.username) == monitor.username).scalar_subquery())
        active_id = (sa.select(task.id).where(task.kind == 'monitor', task.payload['monitor_id'].as_integer() == monitor.id,
                     task.status.in_(['queued', 'running']), task.cancel_requested.is_(False)).correlate(monitor).scalar_subquery())
        rows = db.execute(sa.select(monitor, task.status.label('last_status'), task.result.label('last_result'),
                          task.error.label('last_error'), sa.func.coalesce(monitor.list_title, author, names).label('nickname'),
                          active_id.label('active_task_id')).outerjoin(task, task.id == monitor.last_task_id).order_by(monitor.id.desc()))
        return [{**row, 'hashtags': row['hashtags'], 'scope': saved_scope(row)} for row in rows]

def candidates(q: str = '') -> list[Candidate]:
    with connect() as db:
        rows = db.execute(
            sa.union_all(
                sa.select(model.Account.platform, model.Account.username, model.Person.name.label('label'))
                .select_from(model.Account)
                .join(model.Person, model.Person.id == model.Account.person_id),
                sa.select(
                    model.Post.platform, model.Post.author, sa.func.coalesce(model.Post.author_name, model.Post.author)
                ).where(model.Post.author.is_not(None)),
            )
        ).fetchall()
    unique = {}
    for row in rows:
        if row['platform'] in ('x', 'instagram') and q.casefold() in (' '.join(str(v or '') for v in row)).casefold():
            unique.setdefault((row['platform'], row['username'].lower()), dict(row))
    return list(unique.values())[:100]

def create(body: Create) -> Created:
    username = body.username.strip().lstrip('@').lower()
    # Lists use their canonical path as the monitor key, distinct from usernames.
    if body.platform == 'x' and username.startswith('https://'):
        try:
            platform, url = download_url(username)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        if platform != 'x' or not url.startswith('https://x.com/i/lists/'):
            raise HTTPException(400, '请输入 Twitter List 链接或账号用户名')
        username = url.removeprefix('https://x.com/')
    import re
    if not (re.fullmatch(r'[a-z0-9_.]{1,100}', username) or
            (body.platform == 'x' and re.fullmatch(r'i/lists/[0-9]+', username))):
        raise HTTPException(400, '请输入有效用户名')
    try:
        download_url(f"https://{'x.com' if body.platform == 'x' else 'www.instagram.com'}/{username}/")
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    timestamp = now()
    start = instant(body.start) if body.start else timestamp
    if start > timestamp:
        raise HTTPException(400, '起始时间不能晚于当前时间')
    with connect(True) as db:
        created = db.execute(
            pg_insert(model.Monitor)
            .values(
                platform=body.platform,
                username=username,
                interval_minutes=body.interval_minutes,
                start_at=start,
                next_check_at=timestamp,
                hashtags=body.hashtags,
                scope=monitor_scope(body.platform, body.scope),
            )
            .on_conflict_do_nothing(index_elements=['platform', 'username'])
            .returning(model.Monitor.id)
        ).fetchone()
        if not created:
            raise HTTPException(409, '该发布者已在监控列表中')
        mid = created[0]
        tid = enqueue(db, mid, trigger='monitor_initial', tier='scheduled' if start == timestamp else 'bulk')
    return {'id': mid, 'task_id': tid}

def edit(monitor_id: int, body: Edit):
    with connect(True) as db:
        row = db.execute(sa.select(model.Monitor.platform).where(model.Monitor.id == monitor_id)).fetchone()
        if not row:
            raise HTTPException(404, '监控不存在')
        if body.scope is not None:
            db.execute(sa.update(model.Monitor).values(scope=monitor_scope(row['platform'], body.scope)).where(model.Monitor.id == monitor_id))
        if body.paused is False:
            raise HTTPException(400, '请选择恢复方式')
        if body.hashtags is not None:
            db.execute(sa.update(model.Monitor).values(hashtags=body.hashtags).where(model.Monitor.id == monitor_id))
        if body.interval_minutes is not None:
            db.execute(sa.update(model.Monitor).values(interval_minutes=body.interval_minutes).where(model.Monitor.id == monitor_id))
        if body.paused:
            pause(db, monitor_id)
    return {'ok': True}

def pause(db, mid):
    db.execute(sa.update(model.Monitor).values(paused=1).where(model.Monitor.id == mid))
    cancel(db, mid)

def resume_start(body, timestamp):
    start = instant(body.start) if body.mode == 'start' else timestamp
    if start > timestamp:
        raise HTTPException(400, '起始时间不能晚于当前时间')
    return start

def resume_task(db, mid, paused, mode, start, timestamp):
    if active(db, mid):
        raise HTTPException(409, '请等待活动任务结束后恢复')
    if not paused:
        raise HTTPException(409, '监控已恢复')
    if mode != 'catch_up':
        db.execute(sa.update(model.Monitor).values(start_at=start, progress_at=None, generation=model.Monitor.generation + 1).where(model.Monitor.id == mid))
    db.execute(sa.update(model.Monitor).values(paused=0, next_check_at=timestamp).where(model.Monitor.id == mid))
    return enqueue(db, mid, trigger='monitor_initial')

def resume(monitor_id: int, body: Resume) -> TaskResult:
    timestamp = now()
    start = resume_start(body, timestamp)
    with connect(True) as db:
        row = db.execute(sa.select(model.Monitor.paused).where(model.Monitor.id == monitor_id).with_for_update()).fetchone()
        if not row:
            raise HTTPException(404, '监控不存在')
        tid = resume_task(db, monitor_id, row['paused'], body.mode, start, timestamp)
    return {'task_id': tid}

def batch_scope(body: Batch):
    if body.scope is None:
        raise HTTPException(400, '请选择抓取范围')
    ids = list(dict.fromkeys(body.ids))
    with connect(True) as db:
        rows = db.execute(sa.select(model.Monitor.id, model.Monitor.platform).where(model.Monitor.id.in_(ids))).fetchall()
        platforms = {row['platform'] for row in rows}
        if len(platforms) > 1:
            raise HTTPException(422, '只能批量修改同一平台的抓取范围')
        if rows:
            scope = monitor_scope(rows[0]['platform'], body.scope)
            db.execute(sa.update(model.Monitor).where(model.Monitor.id.in_(ids)).values(scope=scope))
    found = {row['id'] for row in rows}
    return [dict(id=mid, status='updated') if mid in found else dict(id=mid, status='error', error='监控不存在') for mid in ids]

def batch(body: Batch) -> list[BatchResult]:
    if body.action == 'scope':
        return batch_scope(body)
    if body.action == 'interval' and body.interval_minutes is None:
        raise HTTPException(400, '请输入检查间隔（分钟）')
    if body.action == 'download':
        start, end = download_bounds(body.start, body.end)
    if body.action == 'resume':
        timestamp = now()
        start = resume_start(body, timestamp)
    results = []
    for mid in dict.fromkeys(body.ids):
        try:
            with connect(True) as db:
                row = db.execute(sa.select(model.Monitor).where(model.Monitor.id == mid).with_for_update()).fetchone()
                if not row:
                    raise HTTPException(404, '监控不存在')
                if body.action == 'delete':
                    cancel(db, mid)
                    db.execute(sa.delete(model.Monitor).where(model.Monitor.id == mid))
                    tid = None
                elif body.action == 'interval':
                    db.execute(sa.update(model.Monitor).values(interval_minutes=body.interval_minutes).where(model.Monitor.id == mid))
                    tid = None
                elif body.action == 'pause':
                    if not row['paused']:
                        pause(db, mid)
                    tid = None
                elif body.action == 'resume':
                    tid = resume_task(db, mid, row['paused'], body.mode, start, timestamp)
                elif body.action == 'download':
                    url = downloads.source_url(monitor_url(row))
                    downloads.lock_sources(db, [url])
                    result = downloads.create_download(
                        db, url, start, end, row['hashtags'], saved_scope(row), body.resolutions.get(mid),
                    )
                    results.append(dict(id=mid, **result))
                    continue
                else:
                    tid = enqueue(db, mid, manual=True, choice=body.resolutions.get(mid))
                    if isinstance(tid, downloads.TaskConflict):
                        results.append(dict(id=mid, status='conflict', conflict=tid))
                        continue
            status = {'delete': 'deleted', 'interval': 'updated', 'pause': 'paused', 'resume': 'resumed'}.get(body.action, 'queued')
            results.append(dict(id=mid, status=status, task_id=tid))
        except HTTPException as error:
            results.append(dict(id=mid, status='error', error=error.detail, task_id=None))
    return results

def install(app, admin):
    from fastapi import Depends
    for path, method, endpoint in [
        ('/monitors', 'GET', listing), ('/publisher-candidates', 'GET', candidates),
        ('/monitors', 'POST', create), ('/monitors/{monitor_id}', 'PATCH', edit),
        ('/monitors/{monitor_id}/resume', 'POST', resume), ('/monitors/batch', 'POST', batch),
    ]:
        app.add_api_route('/api/v1/admin' + path, endpoint, methods=[method], dependencies=[Depends(admin)])
