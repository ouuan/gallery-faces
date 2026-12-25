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
import zlib
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import cv2
import sqlalchemy as sa
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pydantic import BaseModel, Field

from . import db as storage, duplicate_index, duplicate_stats, duplicate_vision, social
from .representatives import public_image
from .request_guard import client_key
from .schema import Image as Photo, Person, Post, PrivateConfig, RecognitionClaim as Claim, ReferenceImage, Source, Task
from .vision import DetectionCancelled, MODEL_VERSION, Vision, candidates, phash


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


class RecognitionSource(BaseModel):
    key: str
    platform: str
    author: str
    author_name: str | None = None
    published_at: datetime
    url: str


class RecognitionDuplicate(BaseModel):
    group_id: int
    image_id: int
    width: int
    height: int
    image_url: str
    thumbnail_url: str
    sources: list[RecognitionSource]
    ssim: float
    alignment: tuple[float, float, float, float, float, float] = Field(
        description='SVG matrix mapping oriented upload pixels to the matched image.')


class RecognitionStatus(BaseModel):
    status: Literal['queued', 'running', 'done', 'failed', 'cancelled']
    faces: list[RecognitionFace] | None = None
    duplicates: list[RecognitionDuplicate] | None = None
    duplicates_incomplete: bool | None = None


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
                result = json.loads((directory(digest) / 'result').read_bytes())
            except FileNotFoundError:
                deny(410, '结果已过期，请重新上传')
            if isinstance(result, list):  # In-flight ticket from an older worker.
                return {'status': status, 'faces': result}
            result['duplicates'] = public_duplicates(db, result['duplicates'])
            return {'status': status, **result}
        return {'status': status}


def public_duplicates(db, matches):
    from .main import media_urls

    if not matches:
        return []
    ids = [match['image_id'] for match in matches]
    rows = {row['id']: row for row in db.execute(sa.select(Photo).where(Photo.id.in_(ids), public_image(Photo)))}
    groups = {}
    for match in matches:
        row = rows.get(match['image_id'])
        if row and row['group_id'] not in groups:
            groups[row['group_id']] = RecognitionDuplicate(**match, group_id=row['group_id'], sources=[],
                width=row['width'], height=row['height'], **media_urls(row))
    selected = {item.image_id: item for item in groups.values()}
    posts = (sa.select(Source.image_id, Post.id, Post.platform, Post.embed_id, Post.author, Post.author_name,
                       Post.published_at, Post.url)
             .join(Post, Post.id == Source.post_id)
             .where(Source.image_id.in_(selected), Post.author.is_not(None), Post.published_at.is_not(None),
                    Post.url.is_not(None))
             .distinct().order_by(Post.published_at, Post.id))
    for post in db.execute(posts):
        selected[post['image_id']].sources.append(RecognitionSource(key=social.post_key(post), **post))
    return list(groups.values())


class StepTimings:
    """Time consecutive worker steps, accumulating repeated faces and candidates."""

    def __init__(self):
        self.elapsed = {}
        self.current = None

    def step(self, name):
        now = time.monotonic_ns()
        if self.current is not None:
            self.elapsed[self.current] = self.elapsed.get(self.current, 0) + now - self.started
        self.current = name
        self.started = now

    def finish(self):
        self.step(None)
        return {name: round(ns / 1_000_000, 3) for name, ns in self.elapsed.items()}


def find_duplicates(path, task_id, deadline, *, step=lambda name: None):
    from .worker import cancelled

    matches = []
    incomplete = False
    exact = None

    def expired():
        if cancelled(task_id):
            raise DetectionCancelled()
        return time.monotonic() >= deadline

    try:
        step('exact_match')
        digest = storage.file_hash(path)
        with storage.connect() as db:
            exact = db.connection.scalar(sa.select(Photo.id).where(Photo.sha256 == digest, public_image(Photo)))
        if exact is not None:
            matches.append(dict(image_id=exact, ssim=1., alignment=[1, 0, 0, 1, 0, 0]))
        if expired():
            return matches, True
        step('image_features')
        pixels = duplicate_index.decode(path)
        descriptor = duplicate_vision.extract(pixels)
        image_hash = phash(path)
        if expired():
            return matches, True
        step('candidate_search')
        with storage.connect() as db:
            ids = duplicate_index.retrieve(db, image_hash, descriptor, exclude=exact, visibility=public_image(Photo))
            rows = db.execute(sa.select(Photo).where(Photo.id.in_(ids), public_image(Photo)).order_by(Photo.id)).fetchall()
        duplicate_stats.count('candidates', len(rows))
        duplicate_stats.count('prefiltered', 0)
        duplicate_stats.count('verified', 0)
        duplicate_stats.count('missing_features', 0)
        for row in rows:
            if expired():
                incomplete = True
                break
            try:
                # A visitor search must not trigger remote restores or write index entries.
                step('candidate_load')
                loaded = duplicate_index.candidate(row, image_hash, descriptor, local=True, persist=False)
                if loaded is None:
                    continue
                other, features = loaded
                step('candidate_verify')
                match = duplicate_vision.verify(pixels, other, descriptor, features, similarity_only=True)
                duplicate_stats.count('verified')
            except (OSError, ValueError, cv2.error, zlib.error):
                incomplete = True
                continue
            if match:
                matches.append(dict(image_id=row['id'], ssim=match.score, alignment=match.matrix))
    except DetectionCancelled:
        raise
    except Exception as error:
        logging.getLogger(__name__).warning('Public image comparison incomplete for task %s (%s)', task_id, type(error).__name__)
        incomplete = True
    matches.sort(key=lambda item: (item['image_id'] != exact, -item['ssim'], item['image_id']))
    return matches, incomplete


def run(task_id, person_ids, step):
    step('references')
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
        step('image_info')
        with Image.open(path / 'input') as image:
            width, height = image.size
            if image.getexif().get(274) in (5, 6, 7, 8):
                width, height = height, width
        names = {row['person_id']: row['name'] for row in refs}
        faces = []
        portraits = {}
        step('models')
        vision = Vision()
        step('face_detection')
        detected = vision.detect(path / 'input', cancel=stopped, threshold=threshold,
                                 on_features=lambda: step('face_features'))
        for box, embedding in detected:
            step('face_matching')
            ranked = candidates(embedding, refs, with_reference=True)
            winner = ranked[0]['reference_id'] if ranked else None
            if winner is not None and winner not in portraits:
                step('portraits')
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
        duplicates, incomplete = find_duplicates(path / 'input', task_id, deadline, step=step)
        step('result_write')
        result = dict(faces=faces, duplicates=duplicates, duplicates_incomplete=incomplete)
        (path / 'result').write_text(json.dumps(result, allow_nan=False))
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
