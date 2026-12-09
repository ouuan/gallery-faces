import sqlalchemy as sa

from . import schema as model
from .task_queue import increment_result
from .upserts import replace_on_conflict
from .security import download_url


def create(db, last_id, *, after=0, legacy_task=None):
    from . import media_cache
    batch = db.execute(sa.insert(model.RestoreBatch).values(last_id=last_id, legacy_task=legacy_task).returning(model.RestoreBatch.id)).fetchone()[0]
    scan = db.execute(
        sa.select(model.Image.id, model.Image.original_filename, model.Image.original_evicted, model.Image.original_lost)
        .where(
            model.Image.id > after,
            model.Image.id <= last_id,
            model.Image.hidden.is_(False),
            model.Image.original_filename.is_not(None),
        )
        .order_by(model.Image.id)
    )
    while rows := scan.fetchmany(128):
        pending = []
        for row in rows:
            path = media_cache.asset_path(row, 'original')
            if path is None or (not row['original_evicted'] and not row['original_lost'] and path.is_file()):
                continue
            sources = {download_url(url)[0] for url in media_cache.post_urls(db, row)}
            if (
                not sources
                or path.is_file()
                or db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.ImportLocation)
                    .where(model.ImportLocation.image_id == row['id'])
                    .limit(1)
                ).fetchone()
            ):
                sources.add('local')
            pending.extend(dict(batch_id=batch, source=source, image_id=row['id']) for source in sources)
        db.executemany(sa.insert(model.RestorePending), pending)
    for (source,) in db.execute(
        sa.select(model.RestorePending.source)
        .where(model.RestorePending.batch_id == batch)
        .group_by(model.RestorePending.source)
        .order_by(model.RestorePending.source != 'local', model.RestorePending.source)
    ):
        payload = dict(mode='cache_restore', batch_id=batch, source=source, last_id=last_id)
        task = db.execute(sa.insert(model.Task).values(kind='restore', payload=payload, tier='maintenance').returning(model.Task.id)).fetchone()[0]
        db.execute(sa.insert(model.RestoreSource).values(task_id=task, batch_id=batch, source=source))
    return batch


def finish_empty(db, batch, *, low_water=False):
    task, source, pending = model.Task, model.RestoreSource, model.RestorePending
    sources = sa.select(source.task_id).where(source.batch_id == batch)
    statement = sa.update(task).values(status='done', stage='已完成', total=task.done, finished_at=sa.func.statement_timestamp())
    if low_water:
        statement = statement.values(result=task.result.concat({'low_water': True}))
    else:
        sources = sources.where(~sa.select(pending.image_id).where(pending.batch_id == source.batch_id, pending.source == source.source).exists())
    db.execute(statement.where(task.status == 'queued', task.id.in_(sources)))


def record_item(db, task, image_id, outcome):
    batch, source = task['_restore_batch'], task['_restore_source']
    removed = db.execute(
        sa.delete(model.RestorePending).where(
            model.RestorePending.batch_id == batch,
            model.RestorePending.image_id == image_id,
            model.RestorePending.source == source,
        )
    )
    if not removed.rowcount:
        return False
    if outcome != 'failed':
        db.execute(sa.delete(model.RestorePending).where(model.RestorePending.batch_id == batch, model.RestorePending.image_id == image_id))
    elif db.execute(
        sa.select(sa.literal(1))
        .select_from(model.RestorePending)
        .where(model.RestorePending.batch_id == batch, model.RestorePending.image_id == image_id)
    ).fetchone():
        outcome = None
    db.execute(replace_on_conflict(model.DownloadCursor, dict(task_id=task['id'], cursor=str(image_id)), key=['task_id'], replace=['cursor']))
    if outcome:
        db.execute(increment_result(task['id'], outcome))
    finish_empty(db, batch)
    return outcome == 'failed'
