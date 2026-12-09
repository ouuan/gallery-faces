"""Durable checkpoints for a single claimed download round."""
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import sqlalchemy as sa

from . import schema as model
from .task_queue import increment_result
from .upserts import replace_on_conflict
from . import db as storage
from .metadata import publisher_blocked, save_source, source_image
from .feed_scope import feeds


ROUND_SECONDS = 300
STALL_LIMIT = 3
KINDS = ('download', 'monitor')
EMPTY_RESULT = {'imported': 0, 'skipped_existing': 0, 'skipped_trashed': 0}


class YieldRound(Exception):
    pass


@dataclass
class RoundProgress:
    done: int
    errors: int
    cursor: str | None
    ready: str | None
    validator: str | None
    offset: int
    size: int

    @classmethod
    def read(cls, db, task_id):
        row = db.execute(
            sa.select(
                model.Task.done,
                sa.select(sa.func.count())
                .select_from(model.DownloadItemError)
                .where(model.DownloadItemError.task_id == model.Task.id)
                .scalar_subquery(),
                model.DownloadCursor.cursor,
                model.DownloadReady.filename,
                model.DownloadPart.validator,
                model.DownloadPart.resume_offset,
                model.DownloadPart.filename,
            )
            .select_from(model.Task)
            .outerjoin(model.DownloadCursor, model.DownloadCursor.task_id == model.Task.id)
            .outerjoin(model.DownloadReady, model.DownloadReady.task_id == model.Task.id)
            .outerjoin(model.DownloadPart, model.DownloadPart.task_id == model.Task.id)
            .where(model.Task.id == task_id)
        ).fetchone()
        size = 0
        if row[4]:
            try:
                size = (storage.DATA / 'downloads' / row[6]).stat().st_size
            except FileNotFoundError:
                pass
        return cls(*tuple(row)[:6], size)

    def advanced_from(self, previous):
        return (self.done > previous.done or self.errors > previous.errors
                or bool(self.cursor and self.cursor != previous.cursor)
                or bool(self.ready and self.ready != previous.ready)
                or (self.size > previous.size and (not previous.size or
                    (self.validator == previous.validator and self.offset >= previous.size))))


def item_error_summary(db, task_id):
    count = db.execute(sa.select(sa.func.count()).select_from(model.DownloadItemError).where(model.DownloadItemError.task_id == task_id)).fetchone()[0]
    if count:
        rows = db.execute(
            sa.select(
                model.DownloadItemError.platform,
                model.DownloadItemError.post_key,
                model.DownloadItemError.media,
                model.DownloadItemError.reason,
            )
            .where(model.DownloadItemError.task_id == task_id)
            .order_by(model.DownloadItemError.platform, model.DownloadItemError.post_key, model.DownloadItemError.media)
            .limit(10)
        )
        details = '；'.join(f'{platform}/{post}/{media}: {reason}' for platform, post, media, reason in rows)
        return f'{count} 张图片导入失败，其他已入库图片保留：{details}'


class DownloadRound:
    def __init__(self, task_id, number):
        self.task_id = task_id
        self.number = number
        self.started = time.monotonic()
        self.processed = 0
        with storage.connect() as db:
            row = self.owner(db)
            self.payload = row['payload']
            saved = db.execute(sa.select(model.DownloadCursor.cursor).where(model.DownloadCursor.task_id == task_id)).fetchone()
        self.cursor = saved[0] if saved else None
        self.feeds = feeds(self.payload)
        self.feed_index = 0
        if self.cursor and len(self.feeds) > 1:
            try:
                self.feed_index, self.cursor = json.loads(self.cursor)
            except json.JSONDecodeError:
                self.feed_index = 0
            if self.feed_index > 0 and urlsplit(self.payload['url']).hostname in ('x.com', 'www.x.com', 'twitter.com', 'www.twitter.com'):
                self.cursor = None
        self.started_from_cursor = False
        self.advanced = False
        self.saw_item = False

    def owner(self, db):
        row = db.execute(
            sa.select(model.Task.payload, model.Task.tier).where(
                model.Task.id == self.task_id,
                model.Task.rounds == self.number,
                model.Task.status == 'running',
                model.Task.cancel_requested.is_(False),
            )
        ).fetchone()
        if not row:
            raise ValueError('下载轮次已结束')
        return row

    def checkpoint(self, cursor, *, db=None):
        if db is None:
            with storage.connect(True) as db:
                return self.checkpoint(cursor, db=db)
        if len(self.feeds) > 1 and (cursor or self.feed_index):
            cursor = json.dumps([self.feed_index, cursor])
        self.owner(db)
        if cursor:
            db.execute(replace_on_conflict(model.DownloadCursor, dict(task_id=self.task_id, cursor=cursor), key=['task_id'], replace=['cursor']))
        else:
            db.execute(sa.delete(model.DownloadCursor).where(model.DownloadCursor.task_id == self.task_id))
        self.advanced = True

    def next_feed(self):
        if self.feed_index + 1 == len(self.feeds):
            return False
        self.feed_index += 1
        self.checkpoint(None)
        return True

    def identity(self, meta):
        if meta['key'].startswith('incomplete:') or not meta['media']:
            raise ValueError('缺少下载来源标识')
        return self.task_id, meta['platform'], meta['key'], meta['media']

    def record(self, db, meta, image_id, outcome):
        task_id, platform, post_key, media = self.identity(meta)
        db.execute(sa.insert(model.DownloadItem).values(task_id=task_id, platform=platform, post_key=post_key, media=media, image_id=image_id))
        self.processed += 1
        speed = self.processed / max(0.01, time.monotonic() - self.started)
        db.execute(increment_result(self.task_id, outcome, speed=speed))

    def skip(self, meta):
        self.saw_item = True
        meta['collected'] = urlsplit(self.payload['url']).path.strip('/').split('/')[0]
        if meta['url']:
            meta['url'] = urlsplit(meta['url'])._replace(query='', fragment='').geturl()
        with storage.connect(True) as db:
            self.owner(db)
            if publisher_blocked(db, meta):
                return True
            identity = self.identity(meta)
            def recorded(table):
                return sa.select(table.task_id).where(sa.tuple_(table.task_id, table.platform, table.post_key, table.media) == identity).exists()
            if db.connection.scalar(sa.select(sa.or_(recorded(model.DownloadItem), recorded(model.DownloadItemError)))):
                return True
            known = source_image(db, meta)
            if known:
                save_source(db, known['id'], meta)
                self.record(db, meta, known['id'], 'skipped_trashed' if known['hidden'] else 'skipped_existing')
                return True
        return False

    def stage(self, path, meta, directory):
        from .importer import EXTENSIONS
        path = Path(path).resolve(strict=True)
        if not path.is_relative_to(directory.resolve()) or path.suffix.lower() not in EXTENSIONS:
            raise ValueError('下载文件路径或类型无效')
        filename = f'ready-{self.task_id}-{uuid.uuid4().hex}{path.suffix.lower()}'
        target = storage.DATA / 'downloads' / filename
        with storage.connect(True) as db:
            self.owner(db)
            with path.open('rb') as handle:
                os.fsync(handle.fileno())
            path.replace(target)
            descriptor = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            db.execute(sa.insert(model.DownloadReady).values(task_id=self.task_id, filename=filename, meta=meta))
            db.execute(sa.delete(model.DownloadPart).where(model.DownloadPart.task_id == self.task_id))

    def import_ready(self):
        from contextlib import ExitStack
        from .importer import import_transaction, import_media, finish_deduplication
        from PIL import Image
        with storage.connect() as db:
            self.owner(db)
            row = db.execute(sa.select(model.DownloadReady).where(model.DownloadReady.task_id == self.task_id)).fetchone()
            if not row:
                return
            path = storage.DATA / 'downloads' / row['filename']
            meta = row['meta']
        errors = (ValueError, OSError, SyntaxError, EOFError, Image.DecompressionBombError)
        with ExitStack() as stack:
            preparation_error = None
            try:
                db, prepared = stack.enter_context(import_transaction(path, meta))
            except errors as exc:
                preparation_error = exc
                db = stack.enter_context(storage.connect(True))
            owner = self.owner(db)
            if not db.execute(
                sa.select(sa.literal(1))
                .select_from(model.DownloadReady)
                .where(model.DownloadReady.task_id == self.task_id, model.DownloadReady.filename == row['filename'])
            ).fetchone():
                return
            try:
                with db.connection.begin_nested():
                    if preparation_error:
                        raise preparation_error
                    image_id, outcome = import_media(db, path, meta, prepared, tier=owner['tier'])
            except errors as exc:
                if isinstance(exc, OSError) and exc.errno is not None:
                    raise
                task_id, platform, post_key, media = self.identity(meta)
                db.session.add(model.DownloadItemError(task_id=task_id, platform=platform, post_key=post_key,
                                                      media=media, reason=type(exc).__name__))
                image_id = None
            else:
                if image_id is not None:
                    self.record(db, meta, image_id, outcome)
            db.execute(sa.delete(model.DownloadReady).where(model.DownloadReady.task_id == self.task_id))
        path.unlink(missing_ok=True)
        if image_id is not None and outcome != 'skipped_trashed':
            finish_deduplication(image_id)

    def resume(self):
        from .importer import finish_deduplication
        with storage.connect() as db:
            pending = db.execute(
                sa.select(model.DownloadItem.image_id)
                .join(model.PendingDeduplication, model.PendingDeduplication.image_id == model.DownloadItem.image_id)
                .where(model.DownloadItem.task_id == self.task_id)
                .distinct()
            ).fetchall()
        for row in pending:
            finish_deduplication(row[0])
        self.import_ready()


def cleanup_ready():
    for prefix, table in [('ready', model.DownloadReady), ('partial', model.DownloadPart)]:
        for path in (storage.DATA / 'downloads').glob(f'{prefix}-*-*'):
            with storage.connect(True) as db:
                if not db.execute(sa.select(table.task_id).where(table.filename == path.name)).fetchone():
                    path.unlink(missing_ok=True)
