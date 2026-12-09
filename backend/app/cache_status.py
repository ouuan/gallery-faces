import json
import os
import time
from typing import Literal, NotRequired, TypedDict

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
    from .download_accounts import ACCOUNT_READY
    batch = db.execute('''SELECT id,legacy_task FROM restore_batches ORDER BY EXISTS(SELECT 1 FROM restore_sources s
        JOIN tasks t ON t.id=s.task_id WHERE s.batch_id=restore_batches.id AND t.status IN ('queued','running')) DESC,id DESC LIMIT 1''').fetchone()
    if batch:
        sources = []
        totals = dict(restored=0, failed=0, space_skipped=0)
        if batch['legacy_task']:
            legacy = db.execute('SELECT result FROM tasks WHERE id=?', (batch['legacy_task'],)).fetchone()[0]
            totals.update({key: legacy.get(key, 0) for key in totals})
        for row in db.execute(f'''SELECT t.id,t.status,t.stage,t.result,t.error,s.source,{ACCOUNT_READY} AS ready
                FROM restore_sources s JOIN tasks t ON t.id=s.task_id WHERE s.batch_id=? ORDER BY t.id''', (batch['id'],)):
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
    task = db.execute("""SELECT id,status,result,error FROM tasks WHERE kind='restore' AND subtype='cache_restore'
        ORDER BY (status IN ('queued','running')) DESC,id DESC LIMIT 1""").fetchone()
    if task:
        result = task['result']
        return OriginalRestore(id=task['id'], status=task['status'], sources=[], restored=result.get('restored', 0),
                               failed=result.get('failed', 0), space_skipped=result.get('space_skipped', 0),
                               low_water=result.get('low_water', False), error=task['error'])


def record(key, value):
    with storage.connect(True) as db:
        db.execute('INSERT INTO private_config VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('media-cache:' + key, json.dumps(value)))


def report_config(limits, min_idle):
    low, target = limits or (None, None)
    record('config', CacheConfig(reported_at=time.time(), low_bytes=low, target_bytes=target, min_idle_seconds=min_idle))


def count_activity(db, now, variant, *, hits=0, misses=0, recoveries=0):
    db.execute('''INSERT INTO media_cache_activity(minute,variant,hits,misses,recoveries) VALUES(?,?,?,?,?)
                  ON CONFLICT(minute,variant) DO UPDATE SET hits=media_cache_activity.hits+excluded.hits,
                  misses=media_cache_activity.misses+excluded.misses,
                  recoveries=media_cache_activity.recoveries+excluded.recoveries''',
                 (int(now // 60), variant, hits, misses, recoveries))


def status() -> CacheStatus:
    from .media_cache import FOLDERS, device, free_bytes
    inventory = []
    activity = []
    volumes = {}
    with storage.connect() as db:
        db.execute('BEGIN')
        restore = latest_restore(db)
        reports = {key: json.loads(value) for key, value in db.execute("SELECT key,value FROM private_config WHERE key LIKE 'media-cache:%'")}
        minute = int(time.time() // 60)
        for variant, folder in FOLDERS.items():
            hits, misses, recoveries = db.execute('''SELECT coalesce(sum(hits),0), coalesce(sum(misses),0), coalesce(sum(recoveries),0)
                                                     FROM media_cache_activity WHERE minute BETWEEN ? AND ? AND variant=?''',
                                                  (minute - 1439, minute, variant)).fetchone()
            activity.append(Activity(folder=folder, hits=hits, misses=misses, recoveries=recoveries))
            try:
                with os.scandir(storage.DATA / folder) as entries:
                    names = {entry.name for entry in entries if entry.is_file()}
            except OSError:
                names = None
            counts = Inventory(folder=folder, present=0, evicted=0, lost=0, missing=0, unknown=0)
            column = 'filename' if variant == 'image' else 'original_filename'
            owned = " AND display_mode!='original'" if variant == 'image' else ''
            for name, evicted, lost in db.execute(f'SELECT {column},{variant}_evicted,original_lost FROM images WHERE hidden=false' + owned):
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
