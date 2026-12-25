"""Image lifecycle. Records outlive the full-size files they describe."""
import hashlib
import json

from fastapi import HTTPException
import sqlalchemy as sa

from . import schema as model
from . import db as storage
from . import thumbnails


def require_active(db, image_id):
    row = db.execute(sa.select(model.Image).where(model.Image.id == image_id)).fetchone()
    if not row:
        raise HTTPException(404, "图片不存在")
    if row["hidden"]:
        raise HTTPException(409, "图片在回收站中，请先恢复")
    return row


def require_active_face(db, face_id):
    row = db.execute(sa.select(model.Face.image_id).where(model.Face.id == face_id)).fetchone()
    if not row:
        raise HTTPException(404, "人脸不存在")
    return require_active(db, row[0])


def scope(db, ids):
    ids = sorted(set(ids))
    selected = db.execute(sa.select(model.Image.id, model.Image.group_id).where(model.Image.id.in_(ids))).fetchall()
    if len(selected) != len(ids):
        raise HTTPException(404, "部分图片已不存在，请刷新后重新选择")
    # Only input IDs are bound, so a group may contain more than 500 members.
    rows = db.execute(
        sa.select(model.Image).where(model.Image.group_id.in_([row['group_id'] for row in selected])).order_by(model.Image.id),
    ).fetchall()
    signature = [(r["id"], r["group_id"], r["hidden"]) for r in rows]
    return rows, hashlib.sha256(json.dumps(signature).encode()).hexdigest()


def preview(db, ids):
    rows, token = scope(db, ids)
    return {
        "scope_token": token, "ids": [r["id"] for r in rows],
        "groups": len({r["group_id"] for r in rows}), "total": len(rows),
        "already_trashed": sum(bool(r["hidden"]) for r in rows),
    }


def has_references(db, image_ids):
    if not image_ids:
        return False
    return bool(db.execute(
        sa.select(model.ReferenceImage.id).where(model.ReferenceImage.image_id.in_(image_ids)).limit(1),
    ).fetchone())


def recycle(ids, token):
    with storage.connect(True) as db:
        rows, actual = scope(db, ids)
        if not token or token != actual:
            raise HTTPException(409, "重复组成员或回收状态已变化，请刷新后重新确认")
        result = recycle_rows(db, rows)
    return {**result, "cleanup_pending": storage.cleanup_deleted_files()}


def recycle_pair(first, second, action):
    with storage.connect(True) as db:
        left, right = require_active(db, first), require_active(db, second)
        rows = {"delete_a": [left], "delete_b": [right], "delete_both": [left, right]}[action]
        result = recycle_rows(db, rows)
        result['affected_groups'] = sorted({row['group_id'] for row in rows})
    return {**result, "cleanup_pending": storage.cleanup_deleted_files()}


def recycle_rows(db, rows):
    if db.execute(sa.select(sa.literal(1)).select_from(model.Task).where(model.Task.status == 'running', model.Task.kind.in_(['download', 'import']))).fetchone():
        raise HTTPException(409, "下载或导入任务正在运行，请等待完成或取消后重试")
    for row in rows:
        if db.execute(sa.select(sa.literal(1)).select_from(model.Task).where(model.Task.image_id == row['id'], model.Task.status == 'running')).fetchone():
            raise HTTPException(409, "图片正在处理，请等待完成或取消后重试")
    changed = [r for r in rows if not r["hidden"]]
    references_changed = has_references(db, [row["id"] for row in changed])
    for row in rows:
        db.execute(
            sa.update(model.Task)
            .values(status='cancelled', stage='已取消', cancel_requested=True, finished_at=sa.func.statement_timestamp())
            .where(model.Task.image_id == row['id'], model.Task.status == 'queued')
        )
    for row in changed:
        db.execute(sa.update(model.Image).values(trashed_at=sa.func.statement_timestamp()).where(model.Image.id == row['id']))
        storage.queue_image_cleanup(db, row)
    if references_changed:
        storage.schedule_rematch(db)
    return {"ok": True, "deleted": len(changed), "ids": [r["id"] for r in rows]}


def enqueue_restore(ids, directory=None):
    from .importer import safe_directory
    if directory is not None:
        safe_directory(directory)
    with storage.connect(True) as db:
        rows = []
        for image_id in sorted(set(ids)):
            row = db.execute(sa.select(model.Image).where(model.Image.id == image_id)).fetchone()
            if not row:
                raise HTTPException(404, "图片不存在")
            rows.append(row)
        tasks = []
        for row in rows:
            if not row["hidden"]:
                continue
            active = db.execute(
                sa.select(model.Task.id).where(
                    model.Task.image_id == row['id'],
                    model.Task.kind == 'restore',
                    model.Task.status.in_(['queued', 'running']),
                )
            ).fetchone()
            task_id = (
                active[0]
                if active
                else db.execute(
                    sa.insert(model.Task)
                    .values(
                        kind='restore',
                        image_id=row['id'],
                        payload={'directory': directory},
                        tier='single' if len(rows) == 1 else 'bulk',
                    )
                    .returning(model.Task.id),
                ).fetchone()[0]
            )
            tasks.append({"image_id": row["id"], "task_id": task_id})
        return {"ok": True, "tasks": tasks}


def restore_file(task, path):
    from .importer import prepare_media, record_location
    from .vision import DetectionCancelled
    with storage.connect() as db:
        row = db.execute(sa.select(model.Image).where(model.Image.id == task['image_id'])).fetchone()
    if not row or not row['hidden']:
        return True
    if not path.is_file() or storage.file_hash(path) != row['sha256']:
        return False
    hint = storage.DATA / 'originals' / row['original_filename'] if row['original_filename'] else None
    with prepare_media(path, row['sha256'], refresh=True, calculate_phash=False, original_hint=hint) as media, storage.connect(True) as db:
        db.execute(sa.text('LOCK TABLE pending_file_deletions IN SHARE ROW EXCLUSIVE MODE'))
        current = db.execute(sa.select(model.Task).where(model.Task.id == task['id'])).fetchone()
        if not current or current["cancel_requested"] or current["status"] != "running":
            raise DetectionCancelled()
        row = db.execute(sa.select(model.Image).where(model.Image.id == task['image_id'])).fetchone()
        if not row or not row["hidden"]:
            return True
        if row['sha256'] != media.digest or current['rounds'] != task['rounds']:
            return False
        references_changed = has_references(db, [row["id"]])
        media.publish()
        filename, original, mode = media.filename, media.original, media.mode
        db.execute(
            sa.update(model.Image)
            .where(model.Image.id == row['id'])
            .values(
                trashed_at=None,
                display_mode=mode,
                image_evicted=False,
                original_evicted=False,
                cache_retry_at=None,
                original_failures=0,
                original_lost=False,
                image_used=sa.extract('epoch', sa.func.statement_timestamp()),
                original_used=sa.extract('epoch', sa.func.statement_timestamp()),
                width=media.width,
                height=media.height,
                original_extension=original.suffix,
                display_sha256=media.display_hash,
                file_size=media.size,
            ),
        )
        db.execute(sa.delete(model.PendingFileDeletion).where(model.PendingFileDeletion.path == str(original.relative_to(storage.DATA))))
        if mode == 'frame':
            db.execute(sa.delete(model.PendingFileDeletion).where(model.PendingFileDeletion.path == 'images/' + filename))
        thumbnails.record(db, row['id'], row, media.thumbnail_hash)
        record_location(db, row["id"], path)
        storage.schedule_deduplication(db, row["id"], tier=current['tier'])
        if row["detection"] != "done":
            storage.schedule_detection(db, row["id"], tier=current['tier'])
        if references_changed:
            storage.schedule_rematch(db)
        # Commit completion with activation: a late cancellation cannot report a
        # successful restore as cancelled, or let a retry reapply old intent.
        db.execute(sa.update(model.Task).values(status='done', stage='已恢复', done=1, total=1, finished_at=sa.func.statement_timestamp()).where(model.Task.id == task['id']))
    return True
