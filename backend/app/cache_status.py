import json
import os
import time
from typing import Literal, NotRequired, TypedDict

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from .upserts import replace_on_conflict
from . import db as storage


class CacheConfig(TypedDict):
    reported_at: float
    low_bytes: int | None
    target_bytes: int | None
    min_idle_seconds: NotRequired[float]


class Inventory(TypedDict):
    folder: str
    present: int
    evicted: int
    lost: int
    missing: int
    unknown: int


class Activity(TypedDict):
    folder: str
    hits: int
    misses: int
    recoveries: int


class Evictions(TypedDict):
    count: int
    min_idle_days: float | None
    min_score: float | None


class Cleanup(TypedDict):
    finished_at: float
    before_bytes: int
    after_bytes: int | None
    target_bytes: int
    outcome: Literal['target', 'exhausted', 'error']
    removals: dict[str, Evictions]


class Volume(TypedDict):
    folders: list[str]
    free_bytes: int | None
    last_cleanup: Cleanup | None


class RestoreResult(TypedDict):
    id: int
    status: str
    restored: int
    failed: int
    space_skipped: int
    low_water: bool
    error: str | None


class RestoreSource(RestoreResult):
    source: str
    stage: str


class OriginalRestore(RestoreResult):
    sources: list[RestoreSource]


class CacheStatus(TypedDict):
    config: CacheConfig | None
    inventory: list[Inventory]
    activity_24h: list[Activity]
    volumes: list[Volume]
    restore: OriginalRestore | None


def latest_restore(db):
    from .download_accounts import account_ready
    batch = db.execute(
        sa.select(model.RestoreBatch.id, model.RestoreBatch.legacy_task)
        .order_by(
            sa.select(sa.literal(1))
            .select_from(model.RestoreSource)
            .join(model.Task, model.Task.id == model.RestoreSource.task_id)
            .where(model.RestoreSource.batch_id == model.RestoreBatch.id, model.Task.status.in_(['queued', 'running']))
            .exists()
            .desc(),
            model.RestoreBatch.id.desc(),
        )
        .limit(1)
    ).fetchone()
    if batch:
        sources = []
        totals = dict(restored=0, failed=0, space_skipped=0)
        if batch['legacy_task']:
            legacy = db.execute(sa.select(model.Task.result).where(model.Task.id == batch['legacy_task'])).fetchone()[0]
            totals.update({key: legacy.get(key, 0) for key in totals})
        task, source = model.Task, model.RestoreSource
        for row in db.execute(sa.select(task.id, task.status, task.stage, task.result, task.error, source.source,
                                        account_ready(task).label('ready')).join(source, source.task_id == task.id)
                              .where(source.batch_id == batch['id']).order_by(task.id)):
            result = row['result']
            counts = {key: result.get(key, 0) for key in totals}
            for key, count in counts.items():
                totals[key] += count
            stage = '等待可用下载账号' if row['status'] == 'queued' and not row['ready'] else row['stage']
            sources.append(RestoreSource(id=row['id'], status=row['status'], source=row['source'], stage=stage,
                                         low_water=bool(result.get('low_water')), error=row['error'], **counts))
        statuses = {source['status'] for source in sources}
        status = next((status for status in ('running', 'queued', 'failed', 'cancelled') if status in statuses), 'done')
        return OriginalRestore(id=batch['id'], status=status, sources=sources, low_water=any(source['low_water'] for source in sources),
                               error=next((source['error'] for source in sources if source['error']), None), **totals)
    task = db.execute(
        sa.select(model.Task.id, model.Task.status, model.Task.result, model.Task.error)
        .where(model.Task.kind == 'restore', model.Task.subtype == 'cache_restore')
        .order_by(model.Task.status.in_(['queued', 'running']).desc(), model.Task.id.desc())
        .limit(1)
    ).fetchone()
    if task:
        result = task['result']
        return OriginalRestore(id=task['id'], status=task['status'], sources=[], restored=result.get('restored', 0),
                               failed=result.get('failed', 0), space_skipped=result.get('space_skipped', 0),
                               low_water=result.get('low_water', False), error=task['error'])


def record(key, value):
    with storage.connect(True) as db:
        db.execute(replace_on_conflict(model.PrivateConfig, dict(key='media-cache:' + key, value=json.dumps(value)), key=['key'], replace=['value']))


def report_config(limits, min_idle):
    low, target = limits or (None, None)
    record('config', CacheConfig(reported_at=time.time(), low_bytes=low, target_bytes=target, min_idle_seconds=min_idle))


def count_activity(db, now, variant, *, hits=0, misses=0, recoveries=0):
    activity = model.MediaCacheActivity
    values = pg_insert(activity).values(minute=int(now // 60), variant=variant, hits=hits, misses=misses, recoveries=recoveries)
    db.execute(values.on_conflict_do_update(index_elements=[activity.minute, activity.variant], set_=dict(
        hits=activity.hits + values.excluded.hits, misses=activity.misses + values.excluded.misses,
        recoveries=activity.recoveries + values.excluded.recoveries)))


def status() -> CacheStatus:
    from .media_cache import FOLDERS, device, free_bytes
    inventory = []
    activity = []
    volumes = {}
    with storage.connect(snapshot=True) as db:
        restore = latest_restore(db)
        reports = {
            key: json.loads(value)
            for key, value in db.execute(
                sa.select(model.PrivateConfig.key, model.PrivateConfig.value).where(
                    model.PrivateConfig.key.like('media-cache:%')
                )
            )
        }
        minute = int(time.time() // 60)
        for variant, folder in FOLDERS.items():
            hits, misses, recoveries = db.execute(
                sa.select(
                    sa.func.coalesce(sa.func.sum(model.MediaCacheActivity.hits), 0),
                    sa.func.coalesce(sa.func.sum(model.MediaCacheActivity.misses), 0),
                    sa.func.coalesce(sa.func.sum(model.MediaCacheActivity.recoveries), 0),
                ).where(
                    model.MediaCacheActivity.minute.between(minute - 1439, minute),
                    model.MediaCacheActivity.variant == variant,
                )
            ).fetchone()
            activity.append(Activity(folder=folder, hits=hits, misses=misses, recoveries=recoveries))
            try:
                with os.scandir(storage.DATA / folder) as entries:
                    names = {entry.name for entry in entries if entry.is_file()}
            except OSError:
                names = None
            counts = Inventory(folder=folder, present=0, evicted=0, lost=0, missing=0, unknown=0)
            image = model.Image
            name_column = image.filename if variant == 'image' else image.original_filename
            query = sa.select(name_column, getattr(image, variant + '_evicted'), image.original_lost).where(~image.hidden)
            if variant == 'image':
                query = query.where(image.display_mode != 'original')
            for name, evicted, lost in db.execute(query):
                bucket = ('lost' if variant == 'original' and lost else 'unknown' if names is None else
                          'present' if name in names else 'evicted' if evicted else 'missing')
                counts[bucket] += 1
            inventory.append(counts)
    for folder in ('data', *FOLDERS.values()):
        path = storage.DATA if folder == 'data' else storage.DATA / folder
        try:
            volume = device(path)
        except OSError:
            volume = folder
        if volume not in volumes:
            try:
                remaining = free_bytes(path)
            except OSError:
                remaining = None
            volumes[volume] = Volume(folders=[], free_bytes=remaining, last_cleanup=reports.get(f'media-cache:volume:{volume}'))
        volumes[volume]['folders'].append(folder)
    return CacheStatus(config=reports.get('media-cache:config'), inventory=inventory, activity_24h=activity, volumes=list(volumes.values()), restore=restore)
