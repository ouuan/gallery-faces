from .database import jsonb
from .security import download_url


def create(db, last_id, *, after=0, legacy_task=None):
    from . import media_cache
    batch = db.execute('INSERT INTO restore_batches(last_id,legacy_task) VALUES(?,?) RETURNING id', (last_id, legacy_task)).fetchone()[0]
    scan = db.execute('''SELECT id,original_filename,original_evicted,original_lost FROM images
        WHERE id>? AND id<=? AND hidden=false AND original_filename IS NOT NULL ORDER BY id''', (after, last_id))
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
    for source, in db.execute("SELECT source FROM restore_pending WHERE batch_id=? GROUP BY source ORDER BY source!='local',source", (batch,)):
        payload = jsonb(dict(mode='cache_restore', batch_id=batch, source=source, last_id=last_id))
        task = db.execute("INSERT INTO tasks(kind,payload,tier) VALUES('restore',?,'maintenance') RETURNING id", (payload,)).fetchone()[0]
        db.execute('INSERT INTO restore_sources VALUES(?,?,?)', (task, batch, source))
    return batch


def finish_empty(db, batch, *, low_water=False):
    db.execute("""UPDATE tasks SET status='done',stage='已完成',total=done,finished_at=statement_timestamp(),
        result=CASE WHEN ? IS TRUE THEN jsonb_set(result,'{low_water}','true'::jsonb) ELSE result END
        WHERE status='queued' AND id IN (SELECT s.task_id FROM restore_sources s WHERE s.batch_id=? AND
        (? IS TRUE OR NOT EXISTS(SELECT 1 FROM restore_pending p WHERE p.batch_id=s.batch_id AND p.source=s.source)))""",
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
    db.execute('INSERT INTO download_cursors VALUES(?,?) ON CONFLICT(task_id) DO UPDATE SET cursor=excluded.cursor', (task['id'], str(image_id)))
    if outcome:
        db.execute('UPDATE tasks SET result=jsonb_set(result,ARRAY[?],to_jsonb(coalesce((result->>?)::bigint,0)+1)),done=done+1 WHERE id=?',
                   (outcome, outcome, task['id']))
    finish_empty(db, batch)
    return outcome == 'failed'
