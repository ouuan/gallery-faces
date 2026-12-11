import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import secrets
import shutil
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pydantic import BaseModel, Field

from . import db as storage
from .request_guard import client_key
from .schema import Person, PrivateConfig, RecognitionClaim as Claim, ReferenceImage, Task
from .vision import DetectionCancelled, MODEL_VERSION, Vision, candidates


router = APIRouter(prefix='/api/v1/face-recognition')
MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 24_000_000
LEASE = timedelta(seconds=30)
RETENTION = timedelta(minutes=5)
HEADERS = {'Cache-Control': 'no-store'}


def directory(digest):
    return storage.DATA / 'recognition-tmp' / digest


def deny(status, message, retry=None):
    headers = dict(HEADERS)
    if retry:
        headers['Retry-After'] = str(retry)
    raise HTTPException(status, message, headers=headers)


def reserve(host, digest):
    now = datetime.now(timezone.utc)
    with storage.connect() as db:
        db.execute(sa.select(sa.func.pg_advisory_xact_lock(183710492)))
        secret = db.connection.scalar(sa.select(PrivateConfig.value).where(PrivateConfig.key == 'recognition_secret'))
        network = hmac.new(secret.encode(), f'{now.date()}:{client_key(host)}'.encode(), hashlib.sha256).hexdigest()
        backlog = len(db.execute(sa.select(Task.id).where(Task.kind.in_(['detect', 'rematch']), Task.status == 'queued').limit(16)).fetchall())
        capacity, rate = (5, 6) if backlog < 4 else (3, 3) if backlog < 16 else (2, 1)
        active = db.execute(sa.select(Claim.network).outerjoin(Task, Task.id == Claim.task_id).where(sa.or_(
            Task.status == 'running', sa.and_(Claim.lease > now, sa.or_(Claim.task_id.is_(None), Task.status == 'queued'))))).fetchall()
        if any(row[0] == network for row in active):
            deny(429, '当前网络已有识别请求', 3)
        recent = db.connection.scalar(sa.select(sa.func.count()).select_from(Claim).where(Claim.network == network, Claim.created_at > now - timedelta(minutes=1)))
        if recent >= rate:
            deny(429, '提交过于频繁', 60)
        if len(active) >= capacity:
            deny(503, '识别繁忙，请稍后再试', 3)
        db.execute(sa.insert(Claim).values(digest=digest, network=network, lease=now + LEASE))


def enqueue(digest, content, person_ids):
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format not in ('JPEG', 'PNG', 'WEBP') or image.width * image.height > MAX_PIXELS or getattr(image, 'is_animated', False):
                deny(422, '请上传不超过 2400 万像素的静态 JPEG、PNG 或 WebP 图片')
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        deny(422, '图片无效或过大')
    path = directory(digest)
    with storage.connect() as db:
        claim = db.execute(sa.select(Claim).where(Claim.digest == digest, Claim.lease > sa.func.now()).with_for_update()).fetchone()
        if not claim:
            deny(408, '上传已超时')
        path.mkdir(mode=0o700, parents=True)
        (path / 'input').write_bytes(content)
        payload = {'network': claim['network']}
        if person_ids:
            payload['person_ids'] = sorted(set(person_ids))
        task_id = db.connection.scalar(sa.insert(Task).values(kind='recognition', tier='interactive', payload=payload).returning(Task.id))
        db.execute(sa.update(Claim).where(Claim.digest == digest).values(task_id=task_id, lease=datetime.now(timezone.utc) + LEASE))


def abandon(digest):
    with storage.connect() as db:
        removed = db.execute(sa.delete(Claim).where(Claim.digest == digest, Claim.task_id.is_(None)))
        if removed.rowcount:
            shutil.rmtree(directory(digest), ignore_errors=True)


class RecognitionTicket(BaseModel):
    token: str


class RecognitionCandidate(BaseModel):
    person_id: int
    name: str
    score: float


class RecognitionFace(BaseModel):
    box: tuple[float, float, float, float]
    candidates: list[RecognitionCandidate]
    portrait: str | None = None


class RecognitionStatus(BaseModel):
    status: Literal['queued', 'running', 'done', 'failed', 'cancelled']
    faces: list[RecognitionFace] | None = None


@router.post('', status_code=202, response_model=RecognitionTicket, openapi_extra={'requestBody': {'required': True, 'content': {
    mime: {'schema': {'type': 'string', 'format': 'binary'}} for mime in ('image/jpeg', 'image/png', 'image/webp')}}})
async def submit(request: Request, response: Response,
                 person_id: Annotated[list[Annotated[int, Field(gt=0, le=2**63-1)]] | None, Query(max_length=4096)] = None):
    if request.headers.get('x-gallery-request') != '1':
        deny(403, '缺少请求校验')
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    await run_in_threadpool(reserve, request.client.host if request.client else 'unknown', digest)
    try:
        content = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(content) + len(chunk) > MAX_BYTES:
                    deny(413, '图片超过 10 MiB')
                content.extend(chunk)
        await run_in_threadpool(enqueue, digest, content, person_id)
    except BaseException as error:
        await run_in_threadpool(abandon, digest)
        if isinstance(error, TimeoutError):
            deny(408, '上传已超时')
        raise
    response.headers.update(HEADERS)
    return RecognitionTicket(token=token)


@router.get('/status', response_model=RecognitionStatus, response_model_exclude_none=True)
def poll(response: Response, authorization: str = Header(default='')):
    token = authorization.removeprefix('Bearer ')
    if token == authorization or len(token) != 43:
        deny(404, '查询凭证无效或已过期')
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    with storage.connect() as db:
        row = db.execute(sa.select(Task.status, Task.finished_at, Claim.lease).join(Claim, Claim.task_id == Task.id)
            .where(Claim.digest == digest).with_for_update(of=Claim)).fetchone()
        if not row or (row['finished_at'] and row['finished_at'] + RETENTION <= now):
            deny(410, '识别已过期，请重新上传')
        status = row['status']
        if status == 'queued':
            if row['lease'] <= now:
                status = 'cancelled'
            else:
                db.execute(sa.update(Claim).where(Claim.digest == digest).values(lease=now + LEASE))
        response.headers.update(HEADERS)
        if status == 'done':
            try:
                return {'status': status, 'faces': json.loads((directory(digest) / 'result').read_bytes())}
            except FileNotFoundError:
                deny(410, '结果已过期，请重新上传')
        return {'status': status}


def run(task_id, person_ids):
    deadline = time.monotonic() + 60
    def stopped():
        if time.monotonic() >= deadline:
            raise ValueError('识别计算超时')
        from .worker import cancelled
        return cancelled(task_id)
    with storage.connect() as db:
        digest = db.connection.scalar(sa.select(Claim.digest).where(Claim.task_id == task_id))
        references = sa.select(ReferenceImage.id.label('reference_id'), ReferenceImage.person_id, ReferenceImage.embedding, ReferenceImage.model_version, Person.name).join(Person).where(
            storage.active_reference, ReferenceImage.model_version == MODEL_VERSION)
        if person_ids is not None:
            references = references.where(ReferenceImage.person_id.in_(person_ids))
        refs = db.execute(references.order_by(ReferenceImage.id)).fetchall()
        threshold = float(storage.settings(db)['detection_threshold'])
    path = directory(digest)
    try:
        with Image.open(path / 'input') as image:
            width, height = image.size
            if image.getexif().get(274) in (5, 6, 7, 8):
                width, height = height, width
        names = {row['person_id']: row['name'] for row in refs}
        faces = []
        portraits = {}
        for box, embedding in Vision().detect(path / 'input', cancel=stopped, threshold=threshold):
            ranked = candidates(embedding, refs, with_reference=True)
            winner = ranked[0]['reference_id'] if ranked else None
            if winner is not None and winner not in portraits:
                from .main import MediaRead, reference_crop
                try:
                    with MediaRead() as reads:
                        crop = reference_crop(winner, reads)
                    portraits[winner] = 'data:image/jpeg;base64,' + base64.b64encode(crop.body).decode('ascii')
                except (HTTPException, OSError):
                    portraits[winner] = None
            faces.append({'box': [value / scale for value, scale in zip(box, (width, height, width, height))],
                'portrait': portraits.get(winner),
                'candidates': [dict(person_id=item['person_id'], score=item['score'], name=names[item['person_id']]) for item in ranked]})
            if stopped():
                raise DetectionCancelled()
        if stopped():
            raise DetectionCancelled()
        (path / 'result').write_text(json.dumps(faces, allow_nan=False))
    finally:
        (path / 'input').unlink(missing_ok=True)


def sweep():
    now = datetime.now(timezone.utc)
    with storage.connect() as db:
        expired = sa.select(Claim.task_id).where(Claim.lease <= now)
        db.execute(sa.update(Task).where(Task.kind == 'recognition', Task.status == 'queued', Task.id.in_(expired)).values(
            status='cancelled', stage='等待查询超时', finished_at=now))
        terminal = sa.select(Task.id).where(Task.kind == 'recognition', Task.finished_at <= now - RETENTION)
        stale = db.execute(sa.delete(Claim).where(sa.or_(sa.and_(Claim.task_id.is_(None), Claim.lease <= now),
            Claim.task_id.in_(terminal))).returning(Claim.digest)).fetchall()
        for row in stale:
            shutil.rmtree(directory(row[0]), ignore_errors=True)
        for row in db.execute(sa.select(Claim.digest).join(Task, Task.id == Claim.task_id).where(Task.status.in_(['cancelled', 'failed']))):
            shutil.rmtree(directory(row[0]), ignore_errors=True)
    root = storage.DATA / 'recognition-tmp'
    if root.exists():
        for path in root.iterdir():
            if path.is_dir() and path.stat().st_mtime < now.timestamp() - RETENTION.total_seconds():
                with storage.connect() as db:
                    if not db.connection.scalar(sa.select(Claim.digest).where(Claim.digest == path.name)):
                        shutil.rmtree(path, ignore_errors=True)


@asynccontextmanager
async def service():
    access = logging.getLogger('uvicorn.access')
    def protect_address(record):
        return not (isinstance(record.args, tuple) and len(record.args) >= 3 and
                    str(record.args[2]).split('?')[0].rstrip('/') in (router.prefix, router.prefix + '/status'))
    await run_in_threadpool(sweep)
    access.addFilter(protect_address)
    async def clean():
        while True:
            await asyncio.sleep(5)
            try:
                await run_in_threadpool(sweep)
            except Exception:
                logging.getLogger(__name__).error('Recognition cleanup failed')
    cleanup = asyncio.create_task(clean())
    try:
        yield
    finally:
        access.removeFilter(protect_address)
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup
