import json

from .security import download_url


def create(db, last_id, *, after=0, legacy_task=None):
    from . import media_cache
    batch = db.execute('INSERT INTO restore_batches(last_id,legacy_task) VALUES(?,?)', (last_id, legacy_task)).lastrowid
    scan = db.execute('''SELECT id,original_filename,original_evicted,original_lost FROM images
        WHERE id>? AND id<=? AND hidden=0 AND original_filename IS NOT NULL ORDER BY id''', (after, last_id))
    while rows := scan.fetchmany(128):
        pending = []
        for row in rows:
            path = media_cache.asset_path(row, 'original')
            if path is None or (not row['original_evicted'] and not row['original_lost'] and path.is_file()):
                continue
            sources = {download_url(url)[0] for url in media_cache.post_urls(db, row)}
            if (not sources or path.is_file() or db.execute('SELECT 1 FROM import_locations WHERE image_id=? LIMIT 1',
                                                             (row['id'],)).fetchone()):
                sources.add('local')
            pending.extend((batch, source, row['id']) for source in sources)
        db.executemany('INSERT INTO restore_pending VALUES(?,?,?)', pending)
    for source, in db.execute("SELECT DISTINCT source FROM restore_pending WHERE batch_id=? ORDER BY source!='local',source", (batch,)):
        payload = json.dumps(dict(mode='cache_restore', batch_id=batch, source=source, last_id=last_id))
        task = db.execute("INSERT INTO tasks(kind,payload,tier) VALUES('restore',?,'maintenance')", (payload,)).lastrowid
        db.execute('INSERT INTO restore_sources VALUES(?,?,?)', (task, batch, source))
    return batch


def migrate(db):
    rows = db.execute("""SELECT t.id,t.payload,c.cursor,t.cancel_requested FROM tasks t LEFT JOIN download_cursors c ON c.task_id=t.id
        WHERE t.subtype='cache_restore' AND t.status IN ('queued','running') AND json_extract(t.payload,'$.source') IS NULL""").fetchall()
    for row in rows:
        if not row['cancel_requested']:
            create(db, json.loads(row['payload'])['last_id'], after=int(row['cursor'] or 0), legacy_task=row['id'])
        db.execute("""UPDATE tasks SET status='cancelled',stage=?,finished_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?""",
                   ('已取消' if row['cancel_requested'] else '已按来源拆分', row['id']))


def finish_empty(db, batch, *, low_water=False):
    db.execute("""UPDATE tasks SET status='done',stage='已完成',total=done,finished_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'),
        result=CASE WHEN ? THEN json_set(result,'$.low_water',1) ELSE result END
        WHERE status='queued' AND id IN (SELECT s.task_id FROM restore_sources s WHERE s.batch_id=? AND
        (? OR NOT EXISTS(SELECT 1 FROM restore_pending p WHERE p.batch_id=s.batch_id AND p.source=s.source)))""",
        (low_water, batch, low_water))


def record_item(db, task, image_id, outcome):
    batch, source = task['_restore_batch'], task['_restore_source']
    removed = db.execute('DELETE FROM restore_pending WHERE batch_id=? AND image_id=? AND source=?', (batch, image_id, source))
    if not removed.rowcount:
        return False
    if outcome != 'failed':
        db.execute('DELETE FROM restore_pending WHERE batch_id=? AND image_id=?', (batch, image_id))
    elif db.execute('SELECT 1 FROM restore_pending WHERE batch_id=? AND image_id=?', (batch, image_id)).fetchone():
        outcome = None
    db.execute('INSERT OR REPLACE INTO download_cursors VALUES(?,?)', (task['id'], str(image_id)))
    if outcome:
        field = '$.' + outcome
        db.execute('UPDATE tasks SET result=json_set(result,?,coalesce(json_extract(result,?),0)+1),done=done+1 WHERE id=?',
                   (field, field, task['id']))
    finish_empty(db, batch)
    return outcome == 'failed'
