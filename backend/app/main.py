import base64
import ipaddress
import math
import mimetypes
import hashlib
import hmac
import json
import os
import secrets
import re
import resource
import threading
import time
from contextlib import asynccontextmanager, AsyncExitStack, ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import (
    FastAPI,
    Depends,
    HTTPException,
    Request,
    Response,
    UploadFile,
    File,
    Query,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl, TypeAdapter, field_validator, model_validator
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert as pg_insert

from . import draw_crop, face_draw, schema as model
from .open_graph import render_open_graph
from . import announcements, game_admin, game_boards, game_rooms, list_queries, photo_draw, publisher_avatars, publishers, review_packages, social
from .review_format import fits
from .group_index import REVIEW_FLAGS
from .db import DATA, IMPORT, connect, init, settings, schedule_rematch, schedule_below_threshold_rematch, cleanup_deleted_files, startup_phase
from .security import cookie_bytes
from . import download_queue as downloads
from .monitors import date_bounds, download_bounds
from . import account_management, download_accounts
from .feed_scope import ImportScope, effective_scope
from .importer import validate_url, safe_directory
from .vision import MODEL_VERSION, Vision, candidates, models_ready, validate_embedding
from .db import schedule_detection, active_reference, existing_originals
from .task_queue import Subtype, Tier
from .trash import require_active, require_active_face
from . import duplicate_alignment, duplicate_review
from .representatives import complete_source, public_image, representative_id, require_representative, require_representative_face
from .archives import stream_zip
from . import media_cache
from . import cache_status, thumbnails
from . import relationships
from . import recognition
from .hashtags import Hashtags
from .upserts import replace_on_conflict


@asynccontextmanager
async def lifespan(app):
    async with AsyncExitStack() as services:
        with startup_phase('total'):
            media_wait_seconds()
            init()
            with startup_phase('pending file deletions'):
                cleanup_deleted_files()
            feedback_limits()
            await services.enter_async_context(recognition.service())
            services.enter_context(review_packages.service())
            await services.enter_async_context(game_rooms.service())
        yield


app = FastAPI(title="Gallery Faces", version="1.0.0", lifespan=lifespan)
from .request_guard import RequestGuard
app.add_middleware(RequestGuard)
app.include_router(recognition.router)


@app.exception_handler(Exception)
async def uncaught_error(request: Request, error: Exception):
    return PlainTextResponse("Internal Server Error", status_code=500, headers={
        "Cache-Control": "no-store", "Cloudflare-CDN-Cache-Control": "no-store",
    })


def fail(message, code=400):
    raise HTTPException(code, message)


def media_wait_seconds():
    value = os.getenv('MEDIA_CACHE_WAIT_SECONDS') or '10'
    if not value.isascii() or not value.isdecimal() or int(value) > threading.TIMEOUT_MAX // 3:
        raise ValueError('MEDIA_CACHE_WAIT_SECONDS must be a non-negative integer within the supported timeout range')
    return int(value)


class MediaRead(ExitStack):
    def __init__(self, *, background=False):
        super().__init__()
        self.wait_seconds = media_wait_seconds()
        self.deadline = None if background else time.monotonic() + self.wait_seconds

    def thumbnail(self, row):
        try:
            handle, current = thumbnails.open_file(row)
        except FileNotFoundError:
            fail('图片不存在', 404)
        self.enter_context(handle)
        return Path('/dev/fd') / str(handle.fileno()), current

    def pin(self, row, variant, *, recover_missing=True, recovery=None):
        try:
            timeout = None if self.deadline is None else max(0, self.deadline - time.monotonic())
            return self.enter_context(media_cache.asset(row, variant, timeout=timeout,
                                                       descriptor=True, recover_missing=recover_missing, recovery=recovery))
        except FileNotFoundError:
            fail('图片不存在', 404)
        except media_cache.Unavailable as error:
            raise HTTPException(503, '图片暂不可用，请稍后重试', headers={'Retry-After': str(error.retry_after)}) from None


def media_read():
    with MediaRead() as reads:
        yield reads


MediaReads = Annotated[MediaRead, Depends(media_read, scope='request')]


def admin(request: Request):
    token = request.cookies.get("session", "")
    with connect() as db:
        session = db.execute(
            sa.select(sa.literal(1))
            .select_from(model.Session)
            .where(
                model.Session.token_hash == hashlib.sha256(token.encode()).hexdigest(),
                model.Session.expires > sa.func.statement_timestamp(),
            ),
        ).fetchone()
    if not session:
        fail("请先登录管理员", 401)
    if (
        request.method not in ("GET", "HEAD")
        and request.headers.get("x-gallery-request") != "1"
    ):
        fail("缺少请求校验", 403)


app.include_router(account_management.routes(admin))

from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith(('/api/v1/admin/accounts', '/api/v1/admin/proxies', '/api/v1/admin/credentials', '/api/v1/admin/cookies')):
        return JSONResponse({'detail': '账号或代理字段格式无效'}, status_code=422)
    return await request_validation_exception_handler(request, error)


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from starlette.datastructures import MutableHeaders
        async def forward(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers.update({'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY'})
                path = scope['path']
                if message['status'] >= 400:
                    headers.update({'Cache-Control': 'no-store', 'Cloudflare-CDN-Cache-Control': 'no-store'})
                elif path.startswith('/assets/'):
                    headers['Cache-Control'] = IMMUTABLE
                elif path.startswith(('/api/v1/media/by-hash/', '/api/v1/publisher-avatars/by-hash/')):
                    headers.setdefault('Cache-Control', 'no-store')
                elif path.startswith('/api/'):
                    headers['Cache-Control'] = 'no-store'
            await send(message)
        await self.app(scope, receive, forward)


app.add_middleware(SecurityHeaders)


class Login(BaseModel):
    password: str = Field(max_length=1024)


attempts = {}
login_lock = threading.Lock()


@app.post("/api/v1/login")
def login(body: Login, request: Request, response: Response):
    with login_lock:
        return login_locked(body, request, response)


def login_locked(body, request, response):
    from .request_guard import client_key
    key = client_key(request.client.host)
    now = time.time()
    for old in list(attempts):
        if not attempts[old] or attempts[old][-1] <= now - 300:
            del attempts[old]
    if key not in attempts and len(attempts) >= 10000:
        fail("尝试过于频繁", 429)
    attempts[key] = [t for t in attempts.get(key, []) if t > now - 300]
    if len(attempts[key]) >= 10:
        fail("尝试过于频繁，请五分钟后重试", 429)
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not password:
        fail("尚未配置 ADMIN_PASSWORD", 503)
    if not hmac.compare_digest(body.password.encode(), password.encode()):
        attempts[key].append(now)
        fail("密码错误", 401)
    token = secrets.token_urlsafe(32)
    with connect(True) as db:
        db.execute(sa.delete(model.Session).where(model.Session.expires < sa.func.statement_timestamp()))
        db.execute(sa.insert(model.Session).values(token_hash=hashlib.sha256(token.encode()).hexdigest(), expires=sa.func.statement_timestamp() + timedelta(days=1)))
    response.set_cookie(
        "session",
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("COOKIE_SECURE", "true") == "true",
        max_age=86400,
    )
    return {"ok": True}


@app.get("/api/v1/session")
def session(_: None = Depends(admin)):
    return {"admin": True}


@app.post("/api/v1/logout")
def logout(request: Request, response: Response, _: None = Depends(admin)):
    with connect(True) as db:
        db.execute(
            sa.delete(model.Session).where(model.Session.token_hash == hashlib.sha256(request.cookies.get('session', '').encode()).hexdigest()),
        )
    response.delete_cookie("session")
    return {"ok": True}


class Account(BaseModel):
    platform: Literal["instagram", "x"]
    username: str = Field(min_length=1, max_length=100, pattern=r"^[\w.]+$")


class UploadedReference(BaseModel):
    token: str = Field(pattern="^[a-f0-9]{32}$")
    index: int = Field(ge=0)


class GroupName(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    name_ja: str | None = Field(default=None, max_length=100)


class PersonInput(BaseModel):
    name_ja: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    group_ids: list[int] = []
    new_groups: list[str | GroupName] = []
    accounts: list[Account] = []
    removed_reference_ids: list[int] = []
    uploaded_references: list[UploadedReference] = []


class GroupOrder(BaseModel):
    group_ids: list[int]


class MemberOrder(BaseModel):
    group_id: int
    person_ids: list[int]


class PeopleOrder(BaseModel):
    groups: list[MemberOrder]


def check_order(ids, expected):
    if len(ids) != len(set(ids)):
        fail("排序中有重复项")
    if set(ids) != set(expected):
        fail("分组或成员已变化，请刷新后重新排序", 409)


@app.put("/api/v1/admin/groups/order")
def order_groups(body: GroupOrder, _: None = Depends(admin)):
    with connect(True) as db:
        db.connection.exec_driver_sql("LOCK TABLE groups IN SHARE ROW EXCLUSIVE MODE")
        check_order(body.group_ids, db.session.scalars(sa.select(model.Group.id)))
        db.executemany(
            sa.update(model.Group).where(model.Group.id == sa.bindparam("gid")).values(display_order=sa.bindparam("position")),
            [dict(gid=gid, position=i) for i, gid in enumerate(body.group_ids, 1)],
        )
        return {"groups": group_list(db)}


@app.put("/api/v1/admin/people/order")
def order_people(body: PeopleOrder, _: None = Depends(admin)):
    with connect(True) as db:
        db.connection.exec_driver_sql("LOCK TABLE groups, person_groups IN SHARE ROW EXCLUSIVE MODE")
        current = {group['id']: group['person_ids'] for group in group_list(db)}
        check_order([group.group_id for group in body.groups], current)
        updates = []
        for group in body.groups:
            members = current[group.group_id]
            check_order(group.person_ids, members)
            if group.person_ids != members:
                updates.extend(dict(gid=group.group_id, pid=pid, position=i) for i, pid in enumerate(group.person_ids, 1))
        link = model.PersonGroup
        db.executemany(
            sa.update(link).where(link.group_id == sa.bindparam("gid"), link.person_id == sa.bindparam("pid"))
            .values(display_order=sa.bindparam("position")), updates,
        )
        return {"groups": group_list(db)}


def write_person(db, body, person_id=None):
    name = body.name.strip()
    if not name:
        fail("姓名不能为空")
    if person_id:
        person = db.session.get(model.Person, person_id)
        if person is None:
            fail("人物不存在", 404)
    else:
        person = model.Person()
        db.session.add(person)
    person.name = name
    if 'name_ja' in body.model_fields_set:
        person.name_ja = (body.name_ja or '').strip() or None
    db.session.flush()
    person_id = person.id
    ids = set(body.group_ids)
    for group in body.new_groups:
        value = (group if isinstance(group, str) else group.name).strip()
        name_ja = None if isinstance(group, str) else (group.name_ja or '').strip() or None
        if not value or len(value) > 100:
            fail("分组名称不能为空且不能超过 100 字")
        db.execute(pg_insert(model.Group).values(name=value, name_ja=name_ja).on_conflict_do_nothing())
        ids.add(
            db.execute(sa.select(model.Group.id).where(model.Group.name == value)).fetchone()[0]
        )
    if ids and set(db.session.scalars(sa.select(model.Group.id).where(model.Group.id.in_(ids)))) != ids:
        fail("分组不存在")
    link = model.PersonGroup
    previous = set(db.session.scalars(sa.select(link.group_id).where(link.person_id == person_id)))
    if previous - ids:
        db.execute(sa.delete(link).where(link.person_id == person_id, link.group_id.in_(previous - ids)))
    db.executemany(sa.insert(link), [dict(group_id=gid, person_id=person_id) for gid in sorted(ids - previous)])
    db.execute(sa.delete(model.Account).where(model.Account.person_id == person_id))
    db.executemany(
        pg_insert(model.Account).on_conflict_do_nothing(),
        [dict(person_id=person_id, platform=account.platform, username=account.username) for account in body.accounts],
    )
    reference_changed = False
    for reference_id in set(body.removed_reference_ids):
        reference = db.execute(
            sa.select(model.ReferenceImage.person_id).where(model.ReferenceImage.id == reference_id)
        ).fetchone()
        if reference and reference["person_id"] != person_id:
            fail("参考图不属于该人物", 409)
        if reference:
            was_active = db.execute(
                sa.select(model.ReferenceImage.id).where(model.ReferenceImage.id == reference_id, active_reference),
            ).fetchone()
            db.execute(sa.delete(model.ReferenceImage).where(model.ReferenceImage.id == reference_id))
            reference_changed = reference_changed or bool(was_active)
    for uploaded in body.uploaded_references:
        write_uploaded_reference(db, person_id, uploaded)
        reference_changed = True
    if reference_changed:
        schedule_rematch(db)
    return person_id


def save_person(body, person_id=None):
    with connect(True) as db:
        previous = [row[0] for row in db.execute(sa.select(model.PersonGroup.group_id).where(model.PersonGroup.person_id == person_id))]
        person_id = write_person(db, body, person_id)
        result = person_change(db, person_id, previous)
    for uploaded in body.uploaded_references:
        (DATA / "references" / f"{uploaded.token}.json").unlink(missing_ok=True)
    return result


def person_change(db, person_id, previous=()):
    person = dict(db.execute(sa.select(model.Person).where(model.Person.id == person_id)).fetchone())
    person['groups'] = [
        dict(row)
        for row in db.execute(
            sa.select(model.Group)
            .select_from(model.PersonGroup)
            .join(model.Group, model.Group.id == model.PersonGroup.group_id)
            .where(model.PersonGroup.person_id == person_id)
            .order_by(model.Group.display_order, model.Group.id)
        )
    ]
    person['accounts'] = [
        dict(row)
        for row in db.execute(
            sa.select(model.Account.platform, model.Account.username)
            .where(model.Account.person_id == person_id)
            .order_by(model.Account.id)
        )
    ]
    person['reference_count'], person['avatar_reference_id'] = db.execute(
        sa.select(sa.func.count(), sa.func.min(model.ReferenceImage.id)).where(
            model.ReferenceImage.person_id == person_id, active_reference
        )
    ).fetchone()
    person['photo_group_count'] = db.execute(
        sa.select(sa.func.count()).select_from(model.PublicGroupPerson).where(model.PublicGroupPerson.person_id == person_id)
    ).fetchone()[0]
    affected = sorted(set(previous).union(group['id'] for group in person['groups']))
    return dict(id=person_id, person=person, groups=group_list(db, affected))


def group_list(db, ids=None):
    link = model.PersonGroup
    members = sa.select(sa.func.array_agg(aggregate_order_by(
        link.person_id, link.display_order, link.person_id
    ))).where(link.group_id == model.Group.id).scalar_subquery()
    query = sa.select(model.Group, members.label('person_ids')).order_by(model.Group.display_order, model.Group.id)
    if ids is not None:
        query = query.where(model.Group.id.in_(ids))
    return [dict(row, person_ids=row['person_ids'] or [], members=len(row['person_ids'] or [])) for row in db.execute(query)]


@app.post("/api/v1/admin/people")
def create_person(body: PersonInput, _: None = Depends(admin)):
    return save_person(body)


@app.put("/api/v1/admin/people/{person_id}")
def update_person(person_id: int, body: PersonInput, _: None = Depends(admin)):
    return save_person(body, person_id)


@app.delete("/api/v1/admin/people/{person_id}")
def delete_person(person_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        affected = [row[0] for row in db.execute(sa.select(model.PersonGroup.group_id).where(model.PersonGroup.person_id == person_id))]
        if not db.execute(sa.select(sa.literal(1)).select_from(model.Person).where(model.Person.id == person_id)).fetchone():
            fail("人物不存在", 404)
        db.execute(
            sa.delete(model.ReviewHistory).where(
                sa.or_(
                    model.ReviewHistory.face_id.in_(sa.select(model.Face.id).where(model.Face.person_id == person_id)),
                    sa.cast(model.ReviewHistory.before_json['person_id'].as_string(), sa.BigInteger) == person_id,
                )
            ),
        )
        db.execute(
            sa.update(model.Face).values(person_id=None, locked=False, ignored=False, revision=model.Face.revision + 1).where(model.Face.person_id == person_id),
        )
        for face in db.execute(sa.select(model.Face.id, model.Face.candidates)).fetchall():
            candidates = face["candidates"]
            remaining = [c for c in candidates if c["person_id"] != person_id]
            if remaining != candidates:
                db.execute(
                    sa.update(model.Face).values(candidates=remaining).where(model.Face.id == face['id']),
                )
        db.execute(sa.delete(model.Person).where(model.Person.id == person_id))
        schedule_rematch(db)
        return {"ok": True, "groups": group_list(db, affected)}


@app.get("/api/v1/people")
def people():
    with connect(snapshot=True) as db:
        result = {
            row['id']: dict(row, groups=[], accounts=[], reference_count=0, avatar_reference_id=None)
            for row in db.execute(
                sa.select(
                    model.Person,
                    sa.select(sa.func.count())
                    .select_from(model.PublicGroupPerson)
                    .where(model.PublicGroupPerson.person_id == model.Person.id)
                    .scalar_subquery()
                    .label('photo_group_count'),
                ).order_by(model.Person.id)
            )
        }
        for row in db.execute(
            sa.select(model.PersonGroup.person_id, model.Group)
            .select_from(model.PersonGroup)
            .join(model.Group, model.Group.id == model.PersonGroup.group_id)
            .order_by(model.PersonGroup.person_id, model.Group.display_order, model.Group.id)
        ):
            group = dict(row)
            result[group.pop('person_id')]['groups'].append(group)
        for person_id, platform, username in db.execute(
            sa.select(model.Account.person_id, model.Account.platform, model.Account.username).order_by(
                model.Account.person_id, model.Account.platform, model.Account.username
            )
        ):
            result[person_id]['accounts'].append(dict(platform=platform, username=username))
        for person_id, count, avatar in db.execute(
            sa.select(model.ReferenceImage.person_id, sa.func.count(), sa.func.min(model.ReferenceImage.id))
            .where(active_reference)
            .group_by(model.ReferenceImage.person_id)
        ):
            result[person_id].update(reference_count=count, avatar_reference_id=avatar)
        return list(result.values())


class PublisherCandidate(BaseModel):
    platform: Literal["x", "instagram"]
    username: str
    label: str


@app.get("/api/v1/publisher-candidates", response_model=list[PublisherCandidate])
def publisher_candidates() -> list[PublisherCandidate]:
    """Return account names found in posts that are not linked to a person."""
    with connect() as db:
        post, account = model.Post, model.Account
        named = sa.func.max(post.id).filter(sa.func.trim(post.author_name) != '')
        counts = (sa.select(sa.func.count().label('post_count'), sa.func.coalesce(named, sa.func.max(post.id)).label('post_id'))
                  .where(post.platform.in_(['x', 'instagram']), sa.func.trim(post.author) != '')
                  .group_by(post.platform, sa.func.lower(post.author)).subquery())
        label = sa.func.coalesce(sa.func.nullif(sa.func.trim(post.author_name), ''), post.author)
        known = sa.select(account.id).where(account.platform == post.platform, sa.func.lower(account.username) == sa.func.lower(post.author))
        rows = db.execute(sa.select(post.platform, post.author.label('username'), label.label('label')).join(counts, counts.c.post_id == post.id)
                          .where(~known.exists()).order_by(counts.c.post_count.desc(), sa.func.lower(label), sa.func.lower(post.author), post.platform))
        return [dict(row) for row in rows]


@app.get("/api/v1/groups")
def groups():
    with connect() as db:
        return group_list(db)


class GroupInput(GroupName):
    person_ids: list[int] = []
    color: str | None = Field(default=None, pattern=r'^#[0-9a-fA-F]{6}$')


@app.put("/api/v1/admin/groups/{group_id}")
def group_update(group_id: int, body: GroupInput, _: None = Depends(admin)):
    with connect(True) as db:
        name = body.name.strip()
        if not name:
            fail("名称不能为空")
        if db.execute(
            sa.select(sa.literal(1)).select_from(model.Group).where(model.Group.name == name, model.Group.id != group_id)
        ).fetchone():
            fail("分组名称已存在")
        group = db.session.get(model.Group, group_id)
        if group is None:
            fail("分组不存在", 404)
        people = set(body.person_ids)
        if people and set(db.session.scalars(sa.select(model.Person.id).where(model.Person.id.in_(people)))) != people:
            fail("人物不存在")
        group.name = name
        if 'name_ja' in body.model_fields_set:
            group.name_ja = (body.name_ja or '').strip() or None
        if 'color' in body.model_fields_set:
            group.color = body.color
        db.session.flush()
        link = model.PersonGroup
        previous = set(db.session.scalars(sa.select(link.person_id).where(link.group_id == group_id)))
        if previous - people:
            db.execute(sa.delete(link).where(link.group_id == group_id, link.person_id.in_(previous - people)))
        db.executemany(sa.insert(link), [dict(group_id=group_id, person_id=pid)
                                       for pid in dict.fromkeys(body.person_ids) if pid not in previous])
        return {"ok": True, "group": group_list(db, [group_id])[0]}


@app.delete("/api/v1/admin/groups/{group_id}")
def group_delete(group_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        db.execute(sa.delete(model.Group).where(model.Group.id == group_id))
    return {"ok": True}


class ReferenceInput(BaseModel):
    face_id: int


@app.post("/api/v1/admin/people/{person_id}/references")
def reference_add(person_id: int, body: ReferenceInput, _: None = Depends(admin)):
    with connect(True) as db:
        require_active_face(db, body.face_id)
        face = db.execute(
            sa.select(model.Face).where(model.Face.id == body.face_id, model.Face.ignored.is_(False))
        ).fetchone()
        if not face or not face["embedding"]:
            fail("该人脸没有有效特征")
        if not db.execute(sa.select(sa.literal(1)).select_from(model.Person).where(model.Person.id == person_id)).fetchone():
            fail("人物不存在", 404)
        require_embedding(face["embedding"], face["model_version"])
        if db.execute(
            sa.select(sa.literal(1)).select_from(model.ReferenceImage).where(model.ReferenceImage.person_id == person_id, model.ReferenceImage.face_id == body.face_id),
        ).fetchone():
            return {"ok": True, **person_change(db, person_id)}
        db.execute(
            sa.insert(model.ReferenceImage).values(
                person_id=person_id,
                image_id=face['image_id'],
                face_id=face['id'],
                embedding=face['embedding'],
                model_version=face['model_version'],
            ),
        )
        schedule_rematch(db)
        return {"ok": True, **person_change(db, person_id)}


@app.post("/api/v1/admin/reference-upload")
def reference_upload(file: UploadFile = File(...), _: None = Depends(admin)):
    content = file.file.read(20 * 1024 * 1024 + 1)
    if len(content) > 20 * 1024 * 1024:
        fail("图片不能超过 20MB")
    from PIL import Image, ImageOps
    import io

    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
        image.load()
    except Exception:
        fail("无法读取图片")
    token = secrets.token_hex(16)
    path = DATA / "references" / f"{token}.jpg"
    image.convert("RGB").save(path)
    try:
        with connect() as db:
            detection_threshold = float(settings(db)["detection_threshold"])
        detected = Vision().detect(path, mode="highres", threshold=detection_threshold)
    except ValueError as error:
        path.unlink()
        fail(str(error))
    if not detected:
        path.unlink()
        fail("未检测到人脸，请换一张参考图")
    # Staged uploads have no effect until an explicitly selected face is saved.
    (DATA / "references" / f"{token}.json").write_text(
        json.dumps(
            {"model_version": MODEL_VERSION, "faces": [{"box": b, "embedding": base64.b64encode(e).decode()} for b, e in detected]}
        )
    )
    return {
        "token": token,
        "width": image.width,
        "height": image.height,
        "faces": [{"index": i, "box": b} for i, (b, e) in enumerate(detected)],
    }


def write_uploaded_reference(db, person_id, body):
    path = DATA / "references" / f"{body.token}.json"
    if not path.exists():
        fail("上传已失效，请重新上传", 404)
    staged = json.loads(path.read_text())
    if not isinstance(staged, dict) or staged.get('model_version') != MODEL_VERSION:
        fail("上传的特征版本不兼容，请重新上传")
    faces = staged['faces']
    if body.index < 0 or body.index >= len(faces):
        fail("请选择有效人脸")
    require_embedding(base64.b64decode(faces[body.index]['embedding']), staged['model_version'])
    db.execute(
        sa.insert(model.ReferenceImage).values(
            person_id=person_id,
            filename=body.token + '.jpg',
            box=faces[body.index]['box'],
            embedding=base64.b64decode(faces[body.index]['embedding']),
            model_version=MODEL_VERSION,
        ),
    )


@app.post("/api/v1/admin/people/{person_id}/uploaded-reference")
def reference_commit(person_id: int, body: UploadedReference, _: None = Depends(admin)):
    with connect(True) as db:
        if not db.execute(sa.select(sa.literal(1)).select_from(model.Person).where(model.Person.id == person_id)).fetchone():
            fail("人物不存在", 404)
        write_uploaded_reference(db, person_id, body)
        schedule_rematch(db)
    (DATA / "references" / f"{body.token}.json").unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/v1/admin/people/{person_id}/references")
def references(person_id: int, _: None = Depends(admin)):
    with connect() as db:
        return [
            dict(r)
            for r in db.execute(
                sa.select(
                    model.ReferenceImage.id,
                    model.ReferenceImage.face_id,
                    model.ReferenceImage.image_id,
                    model.ReferenceImage.filename,
                ).where(model.ReferenceImage.person_id == person_id, active_reference),
            )
        ]


@app.get("/api/v1/admin/faces/{face_id}/crop")
def face_crop(face_id: int, reads: MediaReads, _: None = Depends(admin), token: str | None = None):
    with connect() as db:
        face = db.execute(
            sa.select(model.Face.box, model.Image.id)
            .select_from(model.Face)
            .join(model.Image, model.Image.id == model.Face.image_id)
            .where(
                model.Face.id == face_id,
                model.Image.hidden.is_(False),
                sa.or_(
                    sa.literal(token).is_(None),
                    sa.select(sa.literal(1))
                    .select_from(model.ReviewFaceIdentity)
                    .where(model.ReviewFaceIdentity.face_id == model.Face.id, model.ReviewFaceIdentity.token == token)
                    .exists(),
                ),
            ),
        ).fetchone()
    if not face:
        fail("人脸不存在", 404)
    return cropped_image(reads.pin(face, 'image'), face["box"])


def cropped_image(path, box):
    from PIL import Image, ImageOps
    import io

    if not path.is_file():
        fail("图片不存在", 404)
    x, y, w, h = box
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        left = max(0, min(image.width - 1, math.floor(x)))
        top = max(0, min(image.height - 1, math.floor(y)))
        right = max(left + 1, min(image.width, math.ceil(x + w)))
        bottom = max(top + 1, min(image.height, math.ceil(y + h)))
        crop = image.crop((left, top, right, bottom)).convert("RGB")
        crop.thumbnail((240, 240))
        output = io.BytesIO()
        crop.save(output, format="JPEG")
    return Response(output.getvalue(), media_type="image/jpeg")


@app.get("/api/v1/admin/references/{reference_id}/crop")
def reference_crop(reference_id: int, reads: MediaReads, _: None = Depends(admin)):
    with connect() as db:
        reference = db.execute(sa.select(model.ReferenceImage).where(model.ReferenceImage.id == reference_id, active_reference)).fetchone()
    if not reference:
        fail("参考图不存在", 404)
    if reference["face_id"]:
        return face_crop(reference["face_id"], reads)
    if not reference["filename"]:
        fail("参考图不存在", 404)
    path = DATA / "references" / reference["filename"]
    if reference["box"]:
        box = reference["box"]
    else:
        # Old uploads discarded the chosen box. Recover it using the saved
        # embedding, never by choosing the first face in a multi-person image.
        if reference["model_version"] != MODEL_VERSION or not path.is_file():
            fail("无法恢复参考人脸，请重新上传参考图", 404)
        try:
            with connect() as db:
                detection_threshold = float(settings(db)["detection_threshold"])
            faces = Vision().detect(path, mode="highres", threshold=detection_threshold)
            matches = candidates(reference["embedding"], [
                {"person_id": index, "embedding": embedding}
                for index, (_, embedding) in enumerate(faces)
            ])
        except ValueError:
            fail("无法恢复参考人脸，请检查模型或重新上传参考图", 404)
        if not matches or matches[0]["score"] < 0.99:
            fail("无法恢复参考人脸，请重新上传参考图", 404)
        box = faces[matches[0]["person_id"]][0]
        with connect(True) as db:
            db.execute(sa.update(model.ReferenceImage).values(box=box).where(model.ReferenceImage.id == reference_id, model.ReferenceImage.box.is_(None)))
    return cropped_image(path, box)


@app.get("/api/v1/admin/reference-media/{filename}")
def reference_media(filename: str, _: None = Depends(admin)):
    if Path(filename).name != filename or not filename.endswith(".jpg"):
        fail("无效文件", 404)
    path = DATA / "references" / filename
    if not path.is_file():
        fail("图片不存在", 404)
    return FileResponse(path)


@app.delete("/api/v1/admin/references/{reference_id}")
def reference_delete(reference_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        was_active = db.execute(
            sa.select(model.ReferenceImage.id).where(model.ReferenceImage.id == reference_id, active_reference),
        ).fetchone()
        if db.execute(
            sa.delete(model.ReferenceImage).where(model.ReferenceImage.id == reference_id)
        ).rowcount and was_active:
            schedule_rematch(db)
    return {"ok": True}


PeopleMatch = Literal["any", "all", "exact", "subset"]


def list_edge(cursor, *, gallery=False):
    if not cursor:
        return ()
    try:
        if len(cursor) > 1024:
            raise ValueError()
        stamp, identifier = json.loads(base64.urlsafe_b64decode(cursor))
        if gallery:
            identifier = int(identifier)
        if not isinstance(stamp, str) or not isinstance(identifier, int) or not 0 < identifier <= 9223372036854775807:
            raise ValueError()
        return datetime.fromisoformat(stamp), identifier
    except (TypeError, ValueError, OverflowError):
        fail("分页游标无效")


def visible_members(db, group_id):
    return db.execute(
        sa.select(model.Image)
        .where(
            model.Image.group_id == group_id,
            model.Image.hidden.is_(False),
            model.Image.detection == 'done',
            sa.select(sa.literal(1))
            .select_from(model.Source)
            .join(model.Post, model.Post.id == model.Source.post_id)
            .where(
                model.Source.image_id == model.Image.id,
                model.Post.author.is_not(None),
                model.Post.published_at.is_not(None),
                model.Post.url.is_not(None),
            )
            .exists(),
        )
        .order_by(model.Image.file_size.desc(), model.Image.id),
    ).fetchall()


def gallery_labels(db, ids, *, include_name_ja=False):
    labels = {identifier: {} for identifier in ids}
    columns = [model.Person.id, model.Person.name]
    if include_name_ja:
        columns.append(model.Person.name_ja)
    for face in db.execute(
        sa.select(model.Face.image_id, *columns)
        .join(model.Person, model.Person.id == model.Face.person_id)
        .where(~model.Face.ignored, model.Face.image_id.in_(ids))
        .order_by(model.Face.image_id, model.Face.box[1] + model.Face.box[3] / 2.0, model.Face.id),
    ):
        person = dict(face)
        labels[person.pop('image_id')][person['id']] = person
    return {identifier: list(people.values()) for identifier, people in labels.items()}


def summary(row, image, labels, count):
    return dict(
        id=row["group_id"],
        image_id=image["id"],
        **media_urls(image),
        width=image["width"],
        height=image["height"],
        people=labels,
        source_count=count,
        matched_source={k: v for k, v in row.items() if k != "group_id"},
    )


def gallery_summaries(db, page):
    if not page:
        return []
    groups = [row['group_id'] for row in page]
    images = {row['group_id']: row for row in db.execute(
        sa.select(model.Image).join(model.PublicGroup, model.PublicGroup.representative == model.Image.id).where(model.PublicGroup.group_id.in_(groups)),
    )}
    labels = gallery_labels(db, [image['id'] for image in images.values()])
    counts = dict(
        db.execute(
            sa.select(model.Image.group_id, sa.func.count(sa.distinct(model.Source.post_id)))
            .join(model.Source, model.Source.image_id == model.Image.id)
            .where(model.Image.group_id.in_(groups), public_image(model.Image))
            .group_by(model.Image.group_id),
        )
    )
    items = []
    for row in page:
        image = images[row['group_id']]
        items.append(summary(row, image, labels[image['id']], counts[row['group_id']]))
    return items


class GalleryPhoto(BaseModel):
    model_config = {"extra": "allow"}
    id: int
    image_id: int
    width: int
    height: int
    image_url: str
    thumbnail_url: str
    download_url: str
    people: list[dict]
    source_count: int
    matched_source: dict


class GalleryPage(BaseModel):
    items: list[GalleryPhoto]
    next_cursor: str | None
    total: int | None


def source_record(row):
    source = dict(row)
    source['key'] = social.post_key(row)
    source.pop('embed_id')
    try:
        coauthors = source.get("coauthors") or []
    except (TypeError, ValueError):
        coauthors = []
    source["coauthors"] = coauthors if isinstance(coauthors, list) else []
    return source


FILTER_ID_LIMIT = 4096


def id_range(token, remaining):
    match = re.fullmatch(r'([0-9]{1,19})(?:-([0-9]{1,19}))?', token)
    if not match:
        raise ValueError()
    first = int(match[1])
    last = int(match[2] or match[1])
    if not 0 < first <= last <= 9223372036854775807 or last - first + 1 > remaining:
        raise ValueError()
    return range(first, last + 1)


def parse_people_publishers(people, publishers):
    try:
        ids = []
        for token in filter(None, people.split(',')):
            ids.extend(id_range(token, FILTER_ID_LIMIT - len(ids)))
    except ValueError:
        fail("人物编号无效，请重新选择人物")
    try:
        accounts = []
        person_count = 0
        for token in filter(None, publishers.split(',')):
            platform, author = token.split(':', 1)
            if platform == 'person':
                selected = id_range(author, FILTER_ID_LIMIT - person_count)
                person_count += len(selected)
                accounts.extend((platform, str(identifier)) for identifier in selected)
            elif platform in ('x', 'instagram') and author:
                accounts.append((platform, author))
            else:
                raise ValueError()
    except ValueError:
        fail("发布者格式无效，请重新选择发布者")
    return sorted(set(ids)), accounts


class PublicPost(BaseModel):
    id: int
    key: str
    platform: str
    url: str
    embed_id: str | None
    author: str
    author_name: str | None
    published_at: datetime


class PostPage(BaseModel):
    items: list[PublicPost]
    next_cursor: str | None


class PostPicture(BaseModel):
    id: int
    width: int
    height: int
    people: list[dict]
    image_url: str | None
    thumbnail_url: str


class PostDetail(BaseModel):
    key: str
    platform: str
    author: str
    author_name: str | None
    published_at: datetime
    url: str
    post_text: str | None
    coauthors: list[dict]
    images: list[PostPicture]


@app.get('/api/v1/publisher-avatars/by-hash/{digest}', response_class=Response,
         responses={200: {'content': {'image/jpeg': {}}}})
def publisher_avatar_image(digest: str):
    return Response(publisher_avatars.image_bytes(digest), media_type='image/jpeg', headers={'Cache-Control': IMMUTABLE})


class PublisherAvatar(BaseModel):
    image_url: str | None
    pending: bool


@app.get('/api/v1/publisher-avatars/{platform}/{username}', response_model=PublisherAvatar)
def publisher_avatar(platform: Literal['x', 'instagram'], username: str):
    return publisher_avatars.status(platform, username)


@app.get('/api/v1/posts/{key}', response_model=PostDetail)
def post_detail(key: str):
    with connect(snapshot=True) as db:
        row = social.find_post(db, key)
        if not row:
            fail('帖子不存在或已不可见', 404)
        return social.hydrate(db, [row['id']], media_urls, gallery_labels, include_trashed=True)[0]


@app.get('/api/v1/posts/{key}/thumbnails/{group_id}', response_class=FileResponse,
         responses={200: {'content': {mime: {} for _, mime in thumbnails.FORMATS.values()}}})
def post_thumbnail(key: str, group_id: int, reads: MediaReads):
    with connect(snapshot=True) as db:
        post = social.find_post(db, key)
        if post:
            rows = social.picture_rows(db, [post['id']], [model.Image.group_id == group_id], include_trashed=True)
            for row in rows:
                if row['hidden']:
                    path, current = reads.thumbnail(row)
                    return FileResponse(path, media_type=media_type(current, 'thumbnail'), headers={'Cache-Control': 'no-store'})
    fail('图片不存在', 404)


class RSSResponse(Response):
    media_type = 'application/rss+xml'


@app.get(social.RSS_PATH, response_class=RSSResponse)
def gallery_feed(request: Request, people: str = '', match: PeopleMatch = 'any', publishers: str = '',
                 start: str = '', end: str = '', include_no_faces: bool = False):
    ids, accounts = parse_people_publishers(people, publishers)
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    with connect(snapshot=True) as db:
        rows = list_queries.post_rows(db, ids, match, source, include_no_faces, 'newest', (), 20)
        entries = social.hydrate(db, [row['id'] for row in rows][:20], media_urls, gallery_labels,
                                 ids, match, source, include_no_faces)
        title = settings(db)['site_title']
    return RSSResponse(social.render_feed(title, str(request.base_url).rstrip('/'), request.query_params, entries))


@app.get('/api/v1/posts', response_model=PostPage)
def posts(people: str = '', match: PeopleMatch = 'any', publishers: str = '',
          start: str = '', end: str = '', include_no_faces: bool = False,
          sort: Literal['newest', 'oldest'] = 'newest', cursor: str = '',
          limit: int = Query(default=20, ge=1, le=100)):
    ids, accounts = parse_people_publishers(people, publishers)
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    edge = list_edge(cursor)
    with connect(snapshot=True) as db:
        rows = [dict(row) for row in list_queries.post_rows(
            db, ids, match, source, include_no_faces, sort, edge, limit)]
        page = rows[:limit]
        next_cursor = base64.urlsafe_b64encode(json.dumps([page[-1]['published_at'].isoformat(),page[-1]['id']]).encode()).decode() if len(rows) > limit else None
        return {'items': page, 'next_cursor': next_cursor}


@app.get("/api/v1/gallery", response_model=GalleryPage)
def gallery(
    people: str = "",
    match: PeopleMatch = "any",
    publishers: str = "",
    start: str = "",
    end: str = "",
    include_no_faces: bool = False,
    sort: Literal["newest", "oldest"] = "newest",
    cursor: str = "",
    limit: int = Query(default=40, ge=1, le=100),
    include_total: bool = Query(default=True, description='Return the exact matching group count; false skips counting and returns null.'),
    required: str = '', required_exact: bool = False,
):
    ids, accounts = parse_people_publishers(people, publishers)
    required_ids, _ = parse_people_publishers(required, '')
    if len(required_ids) > 2 or (required_exact and len(required_ids) != 2):
        fail('同框条件无效')
    edge = list_edge(cursor, gallery=True)
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    with connect(snapshot=True) as db:
        rows, total = list_queries.gallery_rows(db, ids, match, source, include_no_faces,
                                              sort, edge, limit, include_total, required=required_ids, required_exact=required_exact)
        page = rows[:limit]
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps([page[-1]["stamp"].isoformat(), page[-1]["group_id"]]).encode()
            ).decode()
            if len(rows) > limit
            else None
        )
        return {"items": gallery_summaries(db, page), "next_cursor": next_cursor, "total": total}


@app.get('/api/v1/gallery/relationships', response_model=relationships.RelationshipGraph)
def gallery_relationships(people: str = '', match: PeopleMatch = 'any', publishers: str = '',
                          start: str = '', end: str = '', include_no_faces: bool = False):
    ids, accounts = parse_people_publishers(people, publishers)
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    with connect(snapshot=True) as db:
        return relationships.graph(db, ids, match, source, include_no_faces)


class HeatmapDay(BaseModel):
    date: str
    new_photos: int
    posts: int


@app.get('/api/v1/gallery/heatmap', response_model=list[HeatmapDay])
def gallery_heatmap(timezone: str = Query(max_length=128), people: str = '', match: PeopleMatch = 'any',
                    publishers: str = '', start: str = '', end: str = '', include_no_faces: bool = False):
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        fail('时区无效')
    ids, accounts = parse_people_publishers(people, publishers)
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    with connect(snapshot=True) as db:
        return list_queries.heatmap_days(db, ids, match, source, include_no_faces, zone)


class GalleryDownloadInput(BaseModel):
    group_ids: list[Annotated[int, Field(strict=True, ge=1, le=9223372036854775807)]] = Field(min_length=1, max_length=200)


class GalleryDownloadLink(BaseModel):
    download_url: str
    display_count: int
    thumbnail_count: int


class ArchiveBudget:
    def __init__(self):
        self.used = 0
        self.lock = threading.Lock()

    def reserve(self, reads, count):
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        limit = 512 if soft == resource.RLIM_INFINITY else min(512, soft // 4)
        with self.lock:
            if self.used + count > limit:
                raise HTTPException(503, '下载繁忙，请稍后重试', headers={'Retry-After': '10'})
            self.used += count
        reads.callback(self.release, count)

    def release(self, count):
        with self.lock:
            self.used -= count


archive_budget = ArchiveBudget()


def gallery_download_files(group_ids, reads, *, preflight=False):
    files = []
    variants = []
    selected = []
    with connect(snapshot=True) as db:
        for group_id in dict.fromkeys(group_ids):
            row = db.execute(
                sa.select(model.Image).where(model.Image.id == representative_id(group_id, public=True)),
            ).fetchone()
            if not row:
                fail("部分照片已不可用，请刷新后重新选择", 404)
            published_at = db.execute(
                sa.select(model.Post.published_at)
                .select_from(model.Image)
                .join(model.Source, model.Source.image_id == model.Image.id)
                .join(model.Post, model.Post.id == model.Source.post_id)
                .where(
                    model.Image.group_id == group_id,
                    model.Image.hidden.is_(False),
                    model.Image.detection == 'done',
                    model.Post.author.is_not(None),
                    model.Post.published_at.is_not(None),
                    model.Post.url.is_not(None),
                )
                .order_by(model.Post.published_at, model.Post.id)
                .limit(1),
            ).fetchone()[0]
            selected.append((group_id, row, published_at))
    archive_budget.reserve(reads, 1 if preflight else len(selected) + 1)
    entries = []
    for group_id, row, published_at in selected:
        variant = download_variant(row)
        entries.append((group_id, row, published_at, variant, media_cache.prefetch(row, variant)))
    if preflight:
        missing = sum(recovery is not None for *_, recovery in entries)
        rounds = min(3, math.ceil(missing / media_cache.RECOVERY_WORKERS))
        reads.deadline += (rounds - 1) * reads.wait_seconds
        entries.sort(key=lambda entry: entry[-1] is not None)
    for group_id, row, published_at, variant, recovery in entries:
        if preflight:
            with MediaRead() as probe:
                probe.deadline = reads.deadline
                actual, _, _ = pin_public(probe, row, variant, recovery=recovery)
                variants.append(actual)
            continue
        actual, path, current = pin_public(reads, row, variant, recovery=recovery)
        files.append((f"{group_id}-{media_name(current, actual)}", path, published_at))
    with connect(snapshot=True) as db:
        for group_id, row, _ in selected:
            if db.execute(sa.select(representative_id(group_id, public=True))).fetchone()[0] != row['id']:
                fail('部分照片已不可用，请刷新后重新选择', 404)
    return files, variants


@app.post("/api/v1/gallery/downloads", response_model=GalleryDownloadLink)
def prepare_gallery_download(body: GalleryDownloadInput, reads: MediaReads):
    ids = sorted(set(body.group_ids))
    _, variants = gallery_download_files(ids, reads, preflight=True)
    # Validate before handing the request to the browser's download manager.
    # This stores no archive or job; GET rechecks visibility and availability.
    ranges = []
    first = last = ids[0]
    for identifier in ids[1:]:
        if identifier != last + 1:
            ranges.append(str(first) if first == last else f'{first}-{last}')
            first = identifier
        last = identifier
    ranges.append(str(first) if first == last else f'{first}-{last}')
    return {"download_url": "/api/v1/gallery/download.zip?prepared=true&groups=" + ",".join(ranges),
            "display_count": variants.count('image'), "thumbnail_count": variants.count('thumbnail')}


@app.get(
    "/api/v1/gallery/download.zip", response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}},
)
def download_gallery(reads: MediaReads, groups: str = Query(min_length=1, max_length=4000), prepared: bool = False):
    ids = []
    try:
        for token in groups.split(','):
            ids.extend(id_range(token, 200 - len(ids)))
    except ValueError:
        fail("请选择 1–200 张照片")
    if prepared:
        reads.deadline = time.monotonic()
    files, _ = gallery_download_files(ids, reads)
    filename = datetime.now(timezone.utc).strftime("gallery-%Y%m%d-%H%M%S.zip")
    return StreamingResponse(stream_zip(files), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Accel-Buffering": "no",
        "Cache-Control": "no-store",
        "Cloudflare-CDN-Cache-Control": "no-store",
    })


class PhotoDraw(BaseModel):
    date: date
    group_id: int
    image_url: str


DrawDimension = Annotated[int | None, Query(ge=1, le=10000, description='Target size in pixels; never upscale')]


def register_photo_draw(mode):
    def previous_random(previous: int | None = None):
        return previous

    def selection(reads: MediaReads, people: str = '', match: PeopleMatch = 'any', publishers: str = '',
                  start: str = '', end: str = '', include_no_faces: bool = False,
                  previous=Depends(previous_random if mode == 'random' else lambda: None)):
        ids, accounts = parse_people_publishers(people, publishers)
        bounds = date_bounds(start, end)
        source = list_queries.SourceFilter(accounts, *bounds)
        key = photo_draw.filter_key(ids, match, accounts, bounds, include_no_faces) if mode == 'daily' else None

        def pin(identifier):
            reads.close()
            return pin_public(reads, public_row(identifier), 'image')
        def pick():
            return photo_draw.resolve(key, (ids, match, source, include_no_faces), pin, previous=previous)
        return pick, ids

    @app.get(f'/api/v1/gallery/{mode}', name=f'{mode}_photo', response_model=PhotoDraw)
    def photo(options=Depends(selection)):
        pick, _ = options
        day, group, (variant, _, row) = pick()
        return PhotoDraw(date=day, group_id=group, image_url=variant_url(row, variant))

    @app.get(f'/api/v1/gallery/{mode}/image', name=f'{mode}_image', response_class=FileResponse, responses={
        200: {'content': {'image/*': {'schema': {'type': 'string', 'format': 'binary'}}}},
        404: {'description': 'No matching public photo is available'},
        503: {'description': 'Media temporarily unavailable; retry later'},
    })
    def image(request: Request, width: DrawDimension = None, height: DrawDimension = None, options=Depends(selection)):
        pick, selected = options
        _, group, (variant, path, row) = pick()
        content, content_type = None, media_type(row, variant)
        if width is not None or height is not None:
            result = draw_crop.render(path, width, height, (row['width'], row['height']), selected,
                                      lambda: photo_draw.crop_faces(row['id']))
            if result is not None:
                content, content_type = result
        gallery_url = str(request.base_url.replace(query=f'photo={group}'))
        return Response(photo_draw.linked_image(path, gallery_url, content), media_type=content_type)


register_photo_draw('daily')
register_photo_draw('random')


class PublicFace(BaseModel):
    id: int
    box: list[float]
    revision: int
    person_id: int | None
    locked: bool


def game_scope(filters):
    ids, accounts = parse_people_publishers(filters.people, filters.publishers)
    source = list_queries.SourceFilter(accounts, *date_bounds(filters.start, filters.end))
    return ids, filters.match, source, filters.include_no_faces


def draw_game_question(reads, scope, last_group, last_face):

    def pin(identifier):
        reads.close()
        return pin_public(reads, public_row(identifier), 'image')

    group, (variant, _, row), face, choices = photo_draw.game_question(scope, last_group, last_face, pin)
    return dict(group_id=group, image_id=row['id'], width=row['width'], height=row['height'],
                image_url=variant_url(row, variant), face=face, choices=choices)


def draw_history_question(reads, scope, last_group, cropped):
    def pin(identifier):
        reads.close()
        return pin_public(reads, public_row(identifier), 'image')

    group, (variant, _, row), first, last, answer, box = photo_draw.history_question(scope, last_group, pin, cropped)
    return dict(group_id=group, image_id=row['id'], width=row['width'], height=row['height'],
                image_url=variant_url(row, variant), first_date=first, last_date=last, correct_date=answer, box=box)


AffineMatrix = tuple[float, float, float, float, float, float]


class PairAlignment(BaseModel):
    a: int
    b: int
    matrix: AffineMatrix = Field(description='SVG matrix mapping pixel edges of image a to image b.')


class GalleryDetail(GalleryPhoto):
    alignments: list[PairAlignment]
    faces: list[PublicFace]


@app.get("/api/v1/gallery/{group_id}", response_model=GalleryDetail)
def detail(group_id: int, matched_post: int | None = None):
    with connect(snapshot=True) as db:
        members = visible_members(db, group_id)
        if not members:
            fail("图片不存在", 404)
        dimensions = {
            row['id']: dict(image_id=row['id'], width=row['width'], height=row['height'])
            for row in members
        }
        posts = db.execute(
            sa.select(model.Post, sa.func.array_agg(model.Source.image_id.distinct()).label('image_ids'))
            .join(model.Source, model.Source.post_id == model.Post.id)
            .where(model.Source.image_id.in_(dimensions))
            .group_by(model.Post.id)
            .order_by(model.Post.published_at, model.Post.id)
        ).fetchall()
        sources = []
        for post in posts:
            if any(post[key] is None for key in ('author', 'published_at', 'url')):
                continue
            source = source_record(post)
            source['images'] = [dimensions[i] for i in sorted(source.pop('image_ids'))]
            sources.append(source)
        matched = next((s for s in sources if s["id"] == matched_post), sources[0])
        faces, labels = [], {}
        for face in db.execute(
            sa.select(
                model.Face.id,
                model.Face.box,
                model.Face.revision,
                model.Face.person_id,
                model.Face.locked,
                model.Person.name,
            )
            .select_from(model.Face)
            .outerjoin(model.Person, model.Person.id == model.Face.person_id)
            .where(model.Face.image_id == members[0]['id'], model.Face.ignored.is_(False))
            .order_by(model.Face.box[1] + model.Face.box[3] / 2.0, model.Face.id)
        ):
            item = dict(face)
            name = item.pop('name')
            if name is not None:
                labels[item['person_id']] = dict(id=item['person_id'], name=name)
            faces.append(item)
        result = summary(
            dict(
                group_id=group_id,
                post_id=matched["id"],
                platform=matched["platform"],
                author=matched["author"],
                published_at=matched["published_at"],
                url=matched["url"],
            ),
            members[0], list(labels.values()), len(posts),
        )
        alignment = model.DuplicateAlignment
        result.update(
            alignments=[dict(row) for row in db.execute(sa.select(alignment.a, alignment.b, alignment.matrix)
                        .where(alignment.a.in_(dimensions), alignment.b.in_(dimensions), alignment.matrix.is_not(None)))] if len(members) > 1 else [],
            faces=faces,
            sources=sources,
            earliest_source=sources[0],
            matched_source=matched,
            members=[
                {
                    **{key: member[key] for key in member.keys() if key not in media_cache.PRIVATE_FIELDS},
                    **media_urls(member),
                }
                for member in members
            ],
            pending_feedback_count=db.execute(
                sa.select(sa.func.count())
                .select_from(model.Image)
                .join(model.Feedback, model.Feedback.image_id == model.Image.id)
                .where(model.Image.group_id == group_id, public_image(model.Image), model.Feedback.status == 'pending'),
            ).fetchone()[0],
        )
        return result


IMMUTABLE = "public, max-age=31536000, immutable"


def download_variant(row):
    original = media_cache.asset_path(row, 'original')
    return 'original' if row['display_mode'] == 'original' or original and (row['original_evicted'] or original.is_file()) else 'image'


HASH_COLUMNS = {'original': 'sha256', 'image': 'image_sha256', 'thumbnail': 'thumbnail_sha256'}


def media_name(row, variant):
    if variant == 'thumbnail':
        return thumbnails.name(row)
    return row['original_filename' if media_cache.physical_variant(row, variant) == 'original' else 'filename']


def media_type(row, variant):
    if variant == 'thumbnail':
        return thumbnails.FORMATS[row['thumbnail_format']][1]
    return mimetypes.guess_type(media_name(row, variant))[0]


def variant_url(row, variant, download=False):
    digest = row[HASH_COLUMNS[variant]]
    if digest:
        url = f'/api/v1/media/by-hash/{variant}/{digest}'
    else:
        url = f'/api/v1/media/{row["id"]}' + ('?thumbnail=true' if variant == 'thumbnail' else '')
    return url + (('&' if '?' in url else '?') + 'download=true' if download and variant != 'original' else '')


def media_urls(row):
    legacy = f"/api/v1/media/{row['id']}"
    def url(variant, column, folder, fallback):
        if variant == 'image':
            physical = media_cache.physical_variant(row, variant)
            available = row[physical + '_evicted'] or media_cache.asset_path(row, variant).is_file()
        else:
            available = (DATA / folder / media_name(row, variant)).is_file()
        if row[column] and available:
            return f"/api/v1/media/by-hash/{variant}/{row[column]}"
        return fallback
    image_url = url("image", "image_sha256", "images", legacy)
    thumbnail_url = url("thumbnail", "thumbnail_sha256", "thumbs", legacy + "?thumbnail=true")
    if row['original_lost']:
        if not media_cache.asset_path(row, 'image').is_file():
            return dict(image_url=thumbnail_url, thumbnail_url=thumbnail_url, download_url=variant_url(row, 'thumbnail', True))
        return dict(image_url=image_url, thumbnail_url=thumbnail_url, download_url=variant_url(row, 'image', True))
    download_url = (
        f"/api/v1/media/by-hash/original/{row['sha256']}"
        if download_variant(row) == 'original'
        else image_url + "?download=true"
    )
    return dict(image_url=image_url, thumbnail_url=thumbnail_url, download_url=download_url)


def public_row(identifier):
    with connect() as db:
        row = db.execute(sa.select(model.Image).where(model.Image.id == identifier, public_image(model.Image))).fetchone()
    if not row:
        fail('图片不存在', 404)
    return row


def fallback_asset(reads, row, variant, error):
    latest = public_row(row['id'])
    if latest[HASH_COLUMNS[variant]] != row[HASH_COLUMNS[variant]]:
        fail('图片不存在', 404)
    if variant == 'thumbnail' or not (latest['original_lost'] or (variant == 'original' and error.status_code == 503)):
        raise error
    candidates = ['image'] if variant == 'original' and latest['display_mode'] != 'original' else []
    if latest['original_lost']:
        candidates.append('thumbnail')
    for actual in candidates:
        try:
            if actual == 'thumbnail':
                path, pinned = reads.thumbnail(latest)
            else:
                path, pinned = reads.pin(latest, actual, recover_missing=False), latest
        except HTTPException as missing:
            if missing.status_code == 404:
                continue
            raise
        current = public_row(row['id'])
        if current[HASH_COLUMNS[variant]] != row[HASH_COLUMNS[variant]]:
            fail('图片不存在', 404)
        if current[HASH_COLUMNS[actual]] != pinned[HASH_COLUMNS[actual]] or media_name(current, actual) != media_name(pinned, actual):
            if actual == 'thumbnail':
                return pin_public(reads, current, actual)
            fail('图片不存在', 404)
        return actual, path, current
    if latest['original_lost']:
        fail('图片不存在', 404)
    raise error


def pin_public(reads, row, variant, *, recovery=None):
    if variant == 'thumbnail':
        path, pinned = reads.thumbnail(row)
        public_row(row['id'])
        return variant, path, pinned
    try:
        path = reads.pin(row, variant, recovery=recovery)
    except HTTPException as error:
        return fallback_asset(reads, row, variant, error)
    current = public_row(row['id'])
    if current[HASH_COLUMNS[variant]] != row[HASH_COLUMNS[variant]]:
        return pin_public(reads, current, variant)
    return variant, path, current


def conditional_file(request, path, *, headers, filename=None, media_type=None):
    response = FileResponse(path, filename=filename, headers=headers, stat_result=path.stat(), media_type=media_type)
    # If-None-Match takes precedence, including when it does not match.
    if "if-none-match" in request.headers:
        tags = request.headers["if-none-match"].split(",")
        unchanged = any(tag.strip() == "*" or tag.strip().removeprefix("W/") == response.headers["etag"] for tag in tags)
    else:
        unchanged = StaticFiles().is_not_modified(response.headers, request.headers)
    if unchanged:
        return Response(status_code=304, headers={key: value for key, value in response.headers.items() if key in ("etag", "last-modified", "cache-control", "cloudflare-cdn-cache-control", "content-disposition")})
    return response


@app.head("/api/v1/media/by-hash/{variant}/{digest}", response_class=FileResponse)
@app.get(
    "/api/v1/media/by-hash/{variant}/{digest}", response_class=FileResponse,
    responses={
        200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        206: {"description": "Partial file content"},
        304: {"description": "Not modified; visibility and file availability checked"},
        307: {"description": "Temporary redirect to an available lower-resolution variant"},
        404: {"description": "No public, available file for this hash"},
    },
)
def hash_media(request: Request, reads: MediaReads, variant: Literal["image", "thumbnail", "original"], digest: str, download: bool = False):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        fail("图片不存在", 404)
    image = model.Image
    matches = getattr(image, HASH_COLUMNS[variant]) == digest
    if variant == 'image':
        matches = sa.or_(sa.and_(image.display_mode == 'original', image.sha256 == digest),
                         sa.and_(image.display_mode != 'original', image.display_sha256 == digest))
    with connect() as db:
        order = (model.Image.id,) if variant == 'thumbnail' else (getattr(model.Image, variant + '_evicted'), model.Image.id)
        rows = db.execute(sa.select(image).where(matches, public_image(image)).order_by(*order)).fetchall()
    unavailable = None
    fallbacks = []
    for row in rows:
        name = media_name(row, variant)
        if not name:
            continue
        try:
            path = reads.pin(row, variant)
        except HTTPException as error:
            if error.status_code not in (404, 503):
                raise
            if error.status_code == 503 or row['original_lost']:
                fallbacks.append((row, error))
            continue
        with connect() as db:
            if not db.execute(sa.select(model.Image.id).where(model.Image.id == row['id'], matches, public_image(model.Image))).fetchone():
                continue
        return conditional_file(request, path, headers={"Cache-Control": IMMUTABLE, "ETag": f'"{digest}"'}, filename=name if download or variant == "original" else None, media_type=media_type(row, variant))
    for row, error in fallbacks:
        try:
            actual, _, current = fallback_asset(reads, row, variant, error)
        except HTTPException as failure:
            if failure.status_code == 404:
                continue
            if failure.status_code == 503:
                unavailable = failure
                continue
            raise
        return RedirectResponse(variant_url(current, actual, download or variant == 'original'), status_code=307,
                                headers={'Cache-Control': 'no-store', 'Cloudflare-CDN-Cache-Control': 'no-store'})
    if unavailable is not None:
        raise unavailable
    fail("图片不存在", 404)


@app.get("/api/v1/media/{image_id}")
@app.head("/api/v1/media/{image_id}", include_in_schema=False)
def media(image_id: int, reads: MediaReads, thumbnail: bool = False, download: bool = False):
    row = public_row(image_id)
    variant = 'thumbnail' if thumbnail else download_variant(row) if download else 'image'
    if download and not thumbnail and not row['original_filename'] and not row['original_lost']:
        original = next(existing_originals(row), None)
        if original:
            return FileResponse(original, filename=original.name)
    actual, path, current = pin_public(reads, row, variant)
    name = media_name(current, actual)
    return FileResponse(path, filename=name if download else None, media_type=media_type(current, actual))


class FeedbackInput(BaseModel):
    content: str = Field(default='', max_length=1000)
    face_id: int | None = Field(default=None, gt=0, le=9223372036854775807)
    face_revision: int | None = Field(default=None, ge=0)
    suggested_person_id: int | None = Field(default=None, gt=0, le=9223372036854775807)
    not_face: bool = False

    @model_validator(mode='after')
    def valid_target(self):
        if (self.face_id is None) != (self.face_revision is None):
            raise ValueError('请选择有效的人脸')
        if self.not_face and (self.suggested_person_id is not None or self.face_id is None):
            raise ValueError('“不是人脸”需要选定人脸框，不能同时建议人物')
        if self.face_id is None and (not self.content or self.suggested_person_id is not None):
            raise ValueError('请填写反馈内容或选择人脸')
        return self

    @field_validator("content", mode="before")
    @classmethod
    def trim_content(cls, value):
        return value.strip() if isinstance(value, str) else value


class FeedbackStatus(BaseModel):
    status: Literal["pending", "resolved"]


class FeedbackOutput(BaseModel):
    id: int
    image_id: int
    content: str
    status: Literal["pending", "resolved"]
    created_at: datetime
    resolved_at: datetime | None
    face_id: int | None
    face_revision: int | None
    original_name: str | None
    suggested_person_id: int | None
    suggested_name: str | None
    not_face: bool


class ReviewFeedback(FeedbackOutput):
    face_number: int | None = None


class FeedbackPage(BaseModel):
    items: list[ReviewFeedback]
    next_cursor: int | None


def feedback_limits():
    limits = [int(os.environ.get(name, default)) for name, default in (
        ("FEEDBACK_RATE_LIMIT_PER_MINUTE", "5"), ("FEEDBACK_RATE_LIMIT_PER_DAY", "50")
    )]
    if any(limit < 1 for limit in limits):
        raise ValueError("Feedback rate limits must be positive integers")
    return limits


def feedback_page(db, ids, before_id, limit):
    rows = db.execute(
        sa.select(model.Feedback)
        .where(model.Feedback.image_id.in_(ids), model.Feedback.id < before_id if before_id else sa.true())
        .order_by(model.Feedback.id.desc())
        .limit(limit + 1),
    ).fetchall()
    items = [dict(row) for row in rows[:limit]]
    image_ids = sorted({item['image_id'] for item in items if item['face_id'] is not None})
    if image_ids:
        numbers = dict(
            db.execute(
                sa.select(
                    model.Face.id,
                    sa.func.row_number().over(
                        partition_by=model.Face.image_id,
                        order_by=(model.Face.box[1] + model.Face.box[3] / 2.0, model.Face.id),
                    ),
                ).where(~model.Face.ignored, model.Face.image_id.in_(image_ids))
            )
        )
        for item in items:
            if item['face_id'] is not None:
                item['face_number'] = numbers.get(item['face_id'])
    return {"items": items,
            "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


@app.post("/api/v1/images/{image_id}/feedback", response_model=FeedbackOutput, status_code=201)
def feedback_create(image_id: int, body: FeedbackInput, request: Request):
    if request.headers.get("x-gallery-request") != "1":
        fail("缺少请求校验", 403)
    host = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(host)
        host = str(address.ipv4_mapped or address) if isinstance(address, ipaddress.IPv6Address) else str(address)
    except ValueError:
        pass
    with connect(True) as db:
        now = datetime.fromtimestamp(time.time(), timezone.utc)
        row = db.execute(sa.select(model.Image.group_id).where(model.Image.id == image_id)).fetchone()
        if not row or image_id not in [m["id"] for m in visible_members(db, row["group_id"])]:
            fail("图片不存在", 404)
        secret = db.execute(sa.select(model.PrivateConfig.value).where(model.PrivateConfig.key == 'feedback_secret')).fetchone()[0]
        key = hmac.new(secret.encode(), host.encode(), hashlib.sha256).hexdigest()
        db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
        db.execute(sa.delete(model.FeedbackSubmission).where(model.FeedbackSubmission.submitted_at <= now - timedelta(days=1)))
        timestamps = [r[0] for r in db.execute(
            sa.select(model.FeedbackSubmission.submitted_at).where(model.FeedbackSubmission.ip_hash == key).order_by(model.FeedbackSubmission.submitted_at)
        )]
        retry = 0
        for window, limit in zip((60, 86400), feedback_limits()):
            recent = [t for t in timestamps if t > now - timedelta(seconds=window)]
            if len(recent) >= limit:
                retry = max(retry, math.ceil((recent[-limit] + timedelta(seconds=window) - now).total_seconds()))
        if retry:
            raise HTTPException(429, f"反馈提交过于频繁，请在 {retry} 秒后重试", headers={"Retry-After": str(retry)})
        original_name = suggested_name = None
        if body.face_id is not None:
            face = db.execute(
                sa.select(model.Face.revision, model.Person.name)
                .select_from(model.Face)
                .outerjoin(model.Person, model.Person.id == model.Face.person_id)
                .where(model.Face.id == body.face_id, model.Face.image_id == image_id, model.Face.ignored.is_(False))
            ).fetchone()
            if not face or not db.execute(sa.select(sa.literal(1)).select_from(model.PublicGroup).where(model.PublicGroup.representative == image_id)).fetchone():
                fail('目标人脸已不可用，请刷新后再试', 404)
            if face['revision'] != body.face_revision:
                fail('人脸已更新，请刷新后再试', 409)
            original_name = face['name']
            if body.suggested_person_id is not None:
                suggested = db.execute(sa.select(model.Person.name).where(model.Person.id == body.suggested_person_id)).fetchone()
                if not suggested:
                    fail('建议人物已不存在', 409)
                suggested_name = suggested['name']
        feedback_id = db.execute(
            sa.insert(model.Feedback)
            .values(
                image_id=image_id,
                content=body.content,
                face_id=body.face_id,
                face_revision=body.face_revision,
                original_name=original_name,
                suggested_person_id=body.suggested_person_id,
                suggested_name=suggested_name,
                not_face=body.not_face,
            )
            .returning(model.Feedback.id)
        ).fetchone()[0]
        db.execute(sa.insert(model.FeedbackSubmission).values(ip_hash=key, submitted_at=now))
        return dict(db.execute(sa.select(model.Feedback).where(model.Feedback.id == feedback_id)).fetchone())


def face_game_scope(filters):
    scope = game_scope(filters)
    ids = scope[0]
    with connect() as conn:
        if len(conn.execute(sa.select(model.Person.id).where(model.Person.id.in_(ids) if ids else sa.true()).limit(2)).fetchall()) < 2:
            fail('请至少选择两位人物', 422)
    return scope


def draw_room_question(filters, previous, settings):
    with MediaRead() as reads:
        question = draw_game_question(reads, game_scope(filters), previous and previous['group_id'],
                                      previous and previous['face']['id'])
    return question


def save_room_feedback(question, proposal, request):
    face = question['face']
    if proposal.not_face and proposal.suggested_person_id is not None:
        fail('不能同时标记误检和建议人物', 422)
    body = FeedbackInput(face_id=face['id'], face_revision=face['revision'], content=proposal.content,
                         suggested_person_id=proposal.suggested_person_id, not_face=proposal.not_face)
    return feedback_create(question['image_id'], body, request)


app.include_router(game_rooms.router(draw_room_question, face_game_scope, save_room_feedback))
app.include_router(game_boards.router(parse_people_publishers, date_bounds))
app.include_router(game_admin.router(admin))
app.include_router(announcements.router(admin))


def draw_history_room_question(filters, previous, settings):
    with MediaRead() as reads:
        return draw_history_question(reads, game_scope(filters), previous and previous['group_id'], settings.history_cropped)


app.include_router(game_rooms.router(draw_history_room_question, game_scope, room_type=game_rooms.HistoryRoom))


@app.get("/api/v1/admin/images/{image_id}/feedback", response_model=FeedbackPage, response_model_exclude_unset=True)
def feedback_admin(image_id: int, before_id: int | None = Query(None, ge=1), limit: int = Query(20, ge=1, le=100), scope: Literal["image", "group"] = "image", _: None = Depends(admin)):
    with connect(snapshot=True) as db:
        row = db.execute(sa.select(model.Image.group_id).where(model.Image.id == image_id)).fetchone()
        if not row:
            fail("图片不存在", 404)
        ids = [image_id]
        if scope == "group":
            require_active(db, image_id)
            ids = [r[0] for r in db.execute(sa.select(model.Image.id).where(model.Image.group_id == row['group_id'], model.Image.hidden.is_(False)))]
        return feedback_page(db, ids, before_id, limit)


@app.put("/api/v1/admin/feedback/{feedback_id}", response_model=FeedbackOutput)
def feedback_update(feedback_id: int, body: FeedbackStatus, _: None = Depends(admin)):
    with connect(True) as db:
        row = db.execute(sa.select(model.Feedback).where(model.Feedback.id == feedback_id)).fetchone()
        if not row:
            fail("反馈不存在", 404)
        if row["status"] != body.status:
            db.execute(
                sa.update(model.Feedback)
                .values(
                    status=body.status,
                    resolved_at=sa.case((body.status == 'resolved', sa.func.statement_timestamp()), else_=None),
                )
                .where(model.Feedback.id == feedback_id)
            )
        return dict(db.execute(sa.select(model.Feedback).where(model.Feedback.id == feedback_id)).fetchone())


@app.delete("/api/v1/admin/feedback/{feedback_id}")
def feedback_delete(feedback_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        if not db.execute(sa.delete(model.Feedback).where(model.Feedback.id == feedback_id)).rowcount:
            fail("反馈不存在", 404)
    return {"ok": True}


@app.post('/api/v1/admin/feedback/{feedback_id}/apply')
def feedback_apply(feedback_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        row = db.execute(sa.select(model.Feedback).where(model.Feedback.id == feedback_id)).fetchone()
        if not row:
            fail('反馈不存在', 404)
        if row['status'] != 'pending' or row['face_id'] is None or (row['suggested_person_id'] is None and not row['not_face']):
            fail('此反馈没有可应用的建议', 409)
        if not db.execute(sa.select(sa.literal(1)).select_from(model.PublicGroup).where(model.PublicGroup.representative == row['image_id'])).fetchone():
            fail('代表图已变化，请重新审核', 409)
        write_face_edit(db, row['face_id'], FaceEdit(person_id=row['suggested_person_id'], ignored=bool(row['not_face']), revision=row['face_revision']))
        db.execute(sa.update(model.Feedback).values(status='resolved', resolved_at=sa.func.statement_timestamp()).where(model.Feedback.id == feedback_id))
    return {'ok': True}


@app.get("/api/v1/admin/media/{image_id}")
def admin_media(image_id: int, reads: MediaReads, thumbnail: bool = False, _: None = Depends(admin)):
    with connect() as db:
        row = db.execute(
            sa.select(model.Image).where(model.Image.id == image_id)
        ).fetchone()
    if not row:
        fail("图片不存在", 404)
    if thumbnail:
        path, current = reads.thumbnail(row)
        return FileResponse(path, media_type=media_type(current, 'thumbnail'))
    while row and not row['hidden']:
        path = reads.pin(row, 'image')
        with connect() as db:
            current = db.execute(sa.select(model.Image).where(model.Image.id == image_id, model.Image.hidden.is_(False))).fetchone()
        if current and current['image_sha256'] == row['image_sha256']:
            return FileResponse(path, media_type=media_type(current, 'image'))
        row = current
    fail('图片已移入回收站或文件不存在', 404)


def review_images(db, rows, *, grouped=False, game_ineligible=False):
    items = {row['id']: dict(row, faces=[], sources=[], pending_feedback_count=0) for row in rows}
    if not items:
        return []
    face = model.Face
    faces = sa.select(face.id, face.image_id, face.box, face.person_id, face.locked, face.ignored, face.candidates, face.revision,
                      sa.and_(face.embedding.is_not(None), sa.func.length(face.embedding) > 0).label('has_embedding'))
    if game_ineligible:
        from .face_draw import face_score, threshold
        score = sa.case((sa.func.length(face.embedding) > 0, face_score))
        faces = faces.where(sa.or_(face.ignored, sa.and_(face.person_id.is_not(None), sa.func.coalesce(score, -1) < threshold)))
    for row in db.execute(faces.where(face.image_id.in_(items)).order_by(face.image_id, face.box[1] + face.box[3] / 2.0, face.id)):
        collection = 'deleted_faces' if game_ineligible and row['ignored'] else 'faces'
        items[row['image_id']].setdefault(collection, []).append(dict(row, candidates=row['candidates']))

    by_owner = {item['group_id']: item for item in items.values()} if grouped else items
    owner = model.Image.group_id if grouped else model.Image.id
    owners = list(by_owner)
    scope = (owner.in_(owners), ~model.Image.hidden) if grouped else (owner.in_(owners),)
    if grouped:
        pending = duplicate_review.pending(duplicate_review.scored_decisions(owners))
        for item in items.values():
            item.update(member_ids=[], member_count=0, incomplete_image_ids=[], pending_duplicate_count=0)
        for first, second in db.execute(sa.select(pending.c.first_id, pending.c.second_id)):
            for group in (first, second):
                if group in by_owner:
                    by_owner[group]['pending_duplicate_count'] += 1
    incomplete = ~complete_source(model.Image) if grouped else sa.false()
    for owner_id, image_id, missing, pending in db.execute(
        sa.select(
            owner,
            model.Image.id,
            incomplete,
            sa.select(sa.func.count())
            .where(model.Feedback.image_id == model.Image.id, model.Feedback.status == 'pending')
            .scalar_subquery(),
        )
        .where(*scope)
        .order_by(owner, model.Image.id)
    ):
        item = by_owner[owner_id]
        item['pending_feedback_count'] += pending
        if grouped:
            item['member_ids'].append(image_id)
            item['member_count'] += 1
            if missing:
                item['incomplete_image_ids'].append(image_id)

    visible = sa.select(model.PublicGroupPost.post_id).where(model.PublicGroupPost.post_id == model.Post.id).exists()
    links = (sa.select(owner.label('owner'), model.Image.id.label('image_id'), model.Post, visible.label('visible')).select_from(model.Image)
             .join(model.Source, model.Source.image_id == model.Image.id).join(model.Post, model.Post.id == model.Source.post_id)
             .where(*scope).order_by(owner, model.Post.id, model.Image.id))
    for row in db.execute(links.distinct() if grouped else links):
        post = dict(row)
        sources = by_owner[post.pop('owner')]['sources']
        image_id = post.pop('image_id')
        post['key'] = social.post_key(post) if post.pop('visible') else None
        del post['embed_id']
        if grouped:
            if not sources or sources[-1]['id'] != post['id']:
                sources.append(dict(post, image_ids=[]))
            sources[-1]['image_ids'].append(image_id)
        else:
            sources.append(post)
    return list(items.values())


class ReviewSource(BaseModel):
    model_config = {"extra": "allow"}
    id: int
    key: str | None = Field(description="Gallery post key, or null when the post is not publicly visible.")
    image_ids: list[int] = Field(default_factory=list, description="Active group members associated with this post; empty for legacy single-image reads.")


class ReviewImage(BaseModel):
    model_config = {"extra": "allow"}
    pending_duplicate_count: int = Field(default=0, description="Distinct pending duplicate group pairs involving this active group.")
    id: int = Field(description="Current review representative image ID; original image ID for hidden entries.")
    group_id: int
    member_count: int = Field(default=1, description="Number of active images in this duplicate group.")
    member_ids: list[int] = Field(default_factory=list, description="All active member IDs, without the list's 500-group limit.")
    incomplete_image_ids: list[int] = Field(default_factory=list, description="Active members without any complete source.")
    faces: list[dict]
    sources: list[ReviewSource]
    pending_feedback_count: int = Field(description="Pending feedback across active group members; single-image count for hidden entries.")


class ReviewPage(BaseModel):
    items: list[ReviewImage]
    total: int
    page: int
    page_size: int


@app.get("/api/v1/admin/images", response_model=list[ReviewImage] | ReviewPage)
def admin_images(
    state: str = "review", image_id: int | None = None,
    start: str = "", end: str = "", people: str = "",
    match: PeopleMatch = "any", publishers: str = "",
    sort: Literal['default', 'newest', 'oldest', 'confidence', 'unknown_faces'] = 'default',
    page: int | None = Query(None, ge=1, description="Request a page instead of the legacy list."),
    page_size: int = Query(50, ge=1, le=100), _: None = Depends(admin)
):
    with connect(snapshot=True) as db:
        grouped, selection = review_selection(state, image_id, start, end, people, match, publishers)
        owner, representative = selection.selected_columns
        key = owner
        if sort in ('newest', 'oldest'):
            links = model.ReviewGroupPost if grouped else model.Source
            link_owner = links.group_id if grouped else links.image_id
            key = (sa.select(sa.func.min(model.Post.published_at)).select_from(links).join(model.Post, model.Post.id == links.post_id)
                   .where(link_owner == owner).scalar_subquery())
        elif sort == 'confidence':
            candidate = face_draw.candidate
            key = (sa.select(sa.func.min(candidate.c.value['score'].as_float())).select_from(model.Face).join(candidate, sa.true())
                   .where(model.Face.image_id == representative, ~model.Face.ignored, ~model.Face.locked,
                          model.Face.person_id == candidate.c.value['person_id'].as_integer()).scalar_subquery())
        elif sort == 'unknown_faces':
            key = (sa.select(sa.func.count()).select_from(model.Face).where(model.Face.image_id == representative,
                   ~model.Face.ignored, ~model.Face.locked, model.Face.person_id.is_(None)).scalar_subquery())

        def ordering(column, identifier):
            return ((column.desc() if sort in ('newest', 'unknown_faces') else column).nulls_last(), identifier)

        limit, offset = 500, 0
        if page is not None:
            total = db.connection.scalar(sa.select(sa.func.count()).select_from(selection.subquery()))
            page = min(page, max(1, (total + page_size - 1) // page_size))
            limit, offset = page_size, (page - 1) * page_size
        batch = (selection.add_columns(key.label('sort_key')).order_by(*ordering(key, owner)).limit(limit).offset(offset)
                 .cte('page').prefix_with('MATERIALIZED', dialect='postgresql'))
        rows = db.execute(sa.select(model.Image).join(batch, batch.c.image_id == model.Image.id)
                          .order_by(*ordering(batch.c.sort_key, batch.c.owner_id)))
        items = review_images(db, rows, grouped=grouped, game_ineligible=state == 'game_ineligible')
        if page is None:
            return items
        return ReviewPage(items=items, total=total, page=page, page_size=page_size)


def review_selection(state, image_id, start, end, people, match, publishers):
    ids, accounts = parse_people_publishers(people, publishers)
    if state not in (*REVIEW_FLAGS, 'game_ineligible', 'hidden', 'all'):
        fail("状态无效")
    grouped = state != 'hidden'
    owner = model.ReviewGroup.group_id if grouped else model.Image.id
    representative = model.ReviewGroup.representative if grouped else model.Image.id
    query = sa.select(owner.label('owner_id'), representative.label('image_id'))
    if not grouped:
        query = query.where(model.Image.hidden)
    elif state in REVIEW_FLAGS:
        query = query.where(getattr(model.ReviewGroup, state))
    elif state == 'game_ineligible':
        query = query.where(model.ReviewGroup.min_game_score < face_draw.threshold)
    if image_id is not None:
        group_id = sa.select(model.Image.group_id).where(model.Image.id == image_id, ~model.Image.hidden).scalar_subquery()
        query = query.where(owner == (group_id if grouped else image_id))
    source = list_queries.SourceFilter(accounts, *date_bounds(start, end))
    if source:
        links = model.ReviewGroupPost if grouped else model.Source
        link_owner = links.group_id if grouped else links.image_id
        query = query.where(owner.in_(sa.select(link_owner).join(model.Post, model.Post.id == links.post_id).where(*source.conditions())))
    if ids and grouped:
        query = query.where(owner.in_(list_queries.matching_groups(model.ReviewGroupPerson, ids, match)))
    elif ids:
        faces = sa.select(model.Face.person_id).where(model.Face.image_id == owner, ~model.Face.ignored)
        selected = faces.where(model.Face.person_id.in_(ids))
        if match in ('all', 'exact'):
            query = query.where(selected.with_only_columns(sa.func.count(model.Face.person_id.distinct())).scalar_subquery() == len(ids))
        else:
            query = query.where(selected.exists())
        if match in ('subset', 'exact'):
            query = query.where(~faces.where(model.Face.person_id.not_in(ids)).exists())
    return grouped, query


@app.get("/api/v1/admin/trash")
def trash_list(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100), _: None = Depends(admin)):
    with connect(snapshot=True) as db:
        total = db.execute(sa.select(sa.func.count()).select_from(model.Image).where(model.Image.hidden.is_(True))).fetchone()[0]
        page = min(page, max(1, (total + page_size - 1) // page_size))
        rows = db.execute(
            sa.select(model.Image)
            .where(model.Image.hidden.is_(True))
            .order_by(model.Image.trashed_at.desc(), model.Image.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).fetchall()
        items = review_images(db, rows)
        if items:
            ids = [item['id'] for item in items]
            task = model.Task
            latest = (sa.select(task.id).where(task.kind == 'restore', task.image_id == model.Image.id)
                      .order_by(task.status.in_(['queued', 'running']).desc(), task.id.desc()).limit(1).correlate(model.Image).scalar_subquery())
            tasks = {row['image_id']: {key: row[key] for key in ('id','status','error','stage')} for row in db.execute(
                sa.select(model.Image.id.label('image_id'), task.id, task.status, task.error, task.stage).join(task, task.id == latest).where(model.Image.id.in_(ids)))}
            references = {row[0] for row in db.execute(sa.select(model.ReferenceImage.image_id).where(model.ReferenceImage.image_id.in_(ids)).distinct())}
            pending = {
                row[0]
                for row in db.execute(
                    sa.select(model.PendingFileDeletion.sha256)
                    .where(model.PendingFileDeletion.sha256.in_([item['sha256'] for item in items]))
                    .distinct()
                )
            }
            for item in items:
                item.update(restore_task=tasks.get(item['id']), has_references=item['id'] in references, cleanup_pending=item['sha256'] in pending)
        return {"items": items, "total": total, "page": page, "page_size": page_size}


class FaceEdit(BaseModel):
    person_id: int | None = None
    ignored: bool = False
    locked: bool = True
    revision: int


class PersonFromFaceInput(PersonInput):
    revision: int
    add_reference: bool = True


@app.post("/api/v1/admin/faces/{face_id}/person")
def person_from_face(
    face_id: int, body: PersonFromFaceInput, _: None = Depends(admin)
):
    name = body.name.strip()
    if not name:
        fail("姓名不能为空")
    with connect(True) as db:
        require_representative_face(db, face_id)
        face = db.execute(sa.select(model.Face).where(model.Face.id == face_id)).fetchone()
        if not face:
            fail("人脸不存在", 404)
        if face["revision"] != body.revision:
            fail("人脸已更新，请刷新后再操作", 409)
        if body.add_reference and not face["embedding"]:
            fail("该人脸没有有效特征，请取消添加参考图后重试")
        person_id = write_person(db, body)
        before = {key: face[key] for key in ("id", "person_id", "ignored", "locked", "revision")}
        db.execute(
            sa.insert(model.ReviewHistory).values(face_id=face_id, before_json=before, after_revision=body.revision + 1),
        )
        db.execute(
            sa.update(model.Face).values(person_id=person_id, ignored=False, locked=True, revision=model.Face.revision + 1).where(model.Face.id == face_id),
        )
        if body.add_reference:
            require_embedding(face["embedding"], face["model_version"])
            db.execute(
                sa.insert(model.ReferenceImage).values(
                    person_id=person_id,
                    image_id=face['image_id'],
                    face_id=face_id,
                    embedding=face['embedding'],
                    model_version=face['model_version'],
                ),
            )
            schedule_rematch(db)
        from . import group_index
        group_index.refresh(db)
        return person_change(db, person_id)


def write_face_edit(db, face_id: int, body: FaceEdit):
    require_representative_face(db, face_id)
    old = db.execute(
        sa.select(model.Face.id, model.Face.person_id, model.Face.ignored, model.Face.locked, model.Face.revision).where(model.Face.id == face_id),
    ).fetchone()
    if not old:
        fail("人脸不存在", 404)
    if old["revision"] != body.revision:
        fail("人脸已更新，请刷新后再操作", 409)
    if (
        body.person_id is not None
        and not db.execute(
            sa.select(sa.literal(1)).select_from(model.Person).where(model.Person.id == body.person_id)
        ).fetchone()
    ):
        fail("人物不存在")
    db.execute(
        sa.insert(model.ReviewHistory).values(face_id=face_id, before_json=dict(old), after_revision=body.revision + 1),
    )
    db.execute(
        sa.update(model.Face)
        .values(
            person_id=None if body.ignored else body.person_id,
            ignored=body.ignored,
            locked=body.locked,
            revision=model.Face.revision + 1,
        )
        .where(model.Face.id == face_id),
    )


class BatchFaceEditItem(FaceEdit):
    id: int


class BatchFaceEdit(BaseModel):
    faces: list[BatchFaceEditItem] = Field(min_length=1)


class FaceEditFailure(BaseModel):
    id: int
    detail: str
    status: int


class BatchFaceEditResult(BaseModel):
    saved: list[int]
    failures: list[FaceEditFailure]


@app.put("/api/v1/admin/faces", response_model=BatchFaceEditResult)
def faces_edit(body: BatchFaceEdit, _: None = Depends(admin)):
    if len({face.id for face in body.faces}) != len(body.faces):
        fail("人脸不能重复")
    saved = []
    failures = []
    with connect(True) as db:
        for face in body.faces:
            try:
                with db.connection.begin_nested():
                    write_face_edit(db, face.id, face)
            except HTTPException as error:
                failures.append({"id": face.id, "detail": error.detail, "status": error.status_code})
            else:
                saved.append(face.id)
    return {"saved": saved, "failures": failures}


@app.put("/api/v1/admin/faces/{face_id}")
def face_edit(face_id: int, body: FaceEdit, _: None = Depends(admin)):
    with connect(True) as db:
        write_face_edit(db, face_id, body)
    return {"ok": True}


class RestoreFaceInput(BaseModel):
    revision: int


@app.post('/api/v1/admin/faces/{face_id}/restore')
def restore_face(face_id: int, body: RestoreFaceInput, _: None = Depends(admin)):
    with connect(True) as db:
        require_representative_face(db, face_id)
        face = db.execute(sa.select(model.Face.ignored, model.Face.revision).where(model.Face.id == face_id)).fetchone()
        if not face['ignored'] or face['revision'] != body.revision:
            fail('人脸已更新，请刷新后再操作', 409)
        history = db.execute(
            sa.select(model.ReviewHistory.before_json)
            .where(model.ReviewHistory.face_id == face_id, model.ReviewHistory.after_revision == body.revision)
            .order_by(model.ReviewHistory.id.desc())
            .limit(1)
        ).fetchone()
        before = history[0] if history else {}
        write_face_edit(db, face_id, FaceEdit(revision=body.revision, person_id=before.get('person_id'), locked=bool(before.get('locked')) and not before.get('ignored')))
    return {'ok': True}


@app.post("/api/v1/admin/faces/{face_id}/undo")
def undo(face_id: int, _: None = Depends(admin)):
    with connect(True) as db:
        require_representative_face(db, face_id)
        history = db.execute(
            sa.select(model.ReviewHistory).where(model.ReviewHistory.face_id == face_id).order_by(model.ReviewHistory.id.desc()).limit(1),
        ).fetchone()
        current = db.execute(
            sa.select(model.Face.revision).where(model.Face.id == face_id)
        ).fetchone()
        if not history or not current or current[0] != history["after_revision"]:
            fail("此修改已不能撤销", 409)
        old = history["before_json"]
        db.execute(
            sa.update(model.Face)
            .values(
                person_id=old['person_id'], ignored=old['ignored'], locked=old['locked'], revision=model.Face.revision + 1
            )
            .where(model.Face.id == face_id),
        )
        db.execute(sa.delete(model.ReviewHistory).where(model.ReviewHistory.id == history['id']))
    return {"ok": True}


class BoxInput(BaseModel):
    box: list[float] = Field(min_length=4, max_length=4)
    person_id: int | None = None


@app.post("/api/v1/admin/images/{image_id}/faces")
def add_face(image_id: int, body: BoxInput, _: None = Depends(admin)):
    with connect() as db:
        row = db.execute(sa.select(model.Image).where(model.Image.id == image_id)).fetchone()
    if not row:
        fail("图片不存在", 404)
    if not fits(body.box, row['width'], row['height']):
        fail("人脸框超出图片范围")
    with connect(True) as db:
        require_representative(db, image_id)
        if (
            body.person_id is not None
            and not db.execute(
                sa.select(sa.literal(1)).select_from(model.Person).where(model.Person.id == body.person_id)
            ).fetchone()
        ):
            fail("人物不存在")
        db.execute(
            sa.insert(model.Face).values(image_id=image_id, box=body.box, person_id=body.person_id, locked=body.person_id is not None),
        )
        db.execute(
            sa.update(model.Image).values(detection='done', error=None).where(model.Image.id == image_id)
        )
    return {"ok": True}


class ImageSelection(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


class ImageAction(ImageSelection):
    action: Literal["hide", "show", "redetect", "delete", "restore"] = Field(description="delete recycles complete duplicate groups; restore applies only to selected images. Legacy hide/show requests are rejected.")
    scope_token: str | None = Field(default=None, description="Required for delete: token returned by recycle-preview.")
    directory: str | None = Field(default=None, description="Optional mounted import directory to search for exact original files during restore.")


@app.post("/api/v1/admin/images/recycle-preview")
def recycle_preview(body: ImageSelection, _: None = Depends(admin)):
    from .trash import preview
    with connect(snapshot=True) as db:
        return preview(db, body.ids)


@app.post("/api/v1/admin/images/actions")
def image_action(body: ImageAction, _: None = Depends(admin)):
    from .trash import recycle, enqueue_restore
    if body.action in ("hide", "show"):
        fail("隐藏和显示已合并为回收站，请刷新页面后操作", 409)
    if body.action == "delete":
        return recycle(body.ids, body.scope_token)
    if body.action == "restore":
        try:
            return enqueue_restore(body.ids, body.directory)
        except ValueError as error:
            fail(str(error))
    with connect(True) as db:
        ids = set(body.ids)
        for image_id in ids:
            require_representative(db, image_id)
            schedule_detection(db, image_id, 'highres', 'single' if len(ids) == 1 else 'bulk')
    return {"ok": True}


class PostEdit(BaseModel):
    author: str = Field(min_length=1)
    author_name: str | None = None
    published_at: str
    url: str
    post_text: str | None = None


@app.put("/api/v1/admin/posts/{post_id}")
def post_edit(post_id: int, body: PostEdit, _: None = Depends(admin)):
    if not validate_url(body.url):
        fail("请输入受支持的平台链接")
    try:
        date = datetime.fromisoformat(body.published_at.replace("Z", "+00:00"))
        assert date.tzinfo
    except Exception:
        fail("发布时间必须包含时区")
    with connect(True) as db:
        old = db.execute(sa.select(model.Post.author, model.Post.author_name).where(model.Post.id == post_id)).fetchone()
        if not old:
            fail("来源不存在", 404)
        author_name = body.author_name
        if "author_name" not in body.model_fields_set and (old["author"] or "").lower() == body.author.lower():
            author_name = old["author_name"]
        db.execute(
            sa.update(model.Post)
            .values(
                author=body.author,
                author_name=author_name.strip() or None if author_name else None,
                published_at=date.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                url=body.url,
                post_text=body.post_text,
            )
            .where(model.Post.id == post_id),
        )
    return {"ok": True}


@app.get("/api/v1/admin/directories")
def directories(_: None = Depends(admin)):
    if not IMPORT.exists():
        return []
    return ["."] + [
        str(p.relative_to(IMPORT))
        for p in IMPORT.rglob("*")
        if p.is_dir() and p.resolve().is_relative_to(IMPORT)
    ][:1000]


class ImportInput(BaseModel):
    resolutions: dict[str, downloads.Resolution] = Field(default_factory=dict)
    scope: ImportScope = Field(default_factory=ImportScope)
    urls: list[str] = []
    hashtags: Hashtags = Field(default_factory=list)
    directory: str | None = None
    start: str = ""
    end: str = ""


@app.post("/api/v1/admin/import", response_model_exclude_unset=True)
def import_create(body: ImportInput, _: None = Depends(admin)) -> list[downloads.ImportResult]:
    results = []
    if body.scope.reposts and (body.start or body.end):
        fail('包含 Instagram 转发时，不能按日期筛选')
    with connect(True) as db:
        start, end = download_bounds(body.start, body.end)
        if body.directory is not None:
            try:
                safe_directory(body.directory)
            except ValueError as e:
                fail(str(e))
            task = db.execute(
                sa.insert(model.Task).values(kind='import', payload={'directory': body.directory, 'start': start, 'end': end}).returning(model.Task.id),
            ).fetchone()[0]
            results.append(
                {"value": body.directory, "status": "queued", "task_id": task}
            )
        pending = {}
        for url in body.urls:
            url = url.strip()
            if not url:
                continue
            try:
                url = downloads.source_url(url)
            except ValueError:
                results.append({'value': url, 'status': 'invalid'})
                continue
            if url in pending:
                results.append({"value": url, "status": "duplicate"})
                continue
            pending[url] = len(results)
            results.append({'value': url})
        downloads.lock_sources(db, pending)
        for url, index in pending.items():
            results[index].update(downloads.create_download(
                db, url, start, end, body.hashtags, effective_scope(url, body.scope.model_dump()),
                body.resolutions.get(url),
            ))
    return results


@app.get("/api/v1/admin/tasks")
def tasks(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    kind: list[Literal["download", "import", "detect", "rematch", "deduplicate", "duplicate_recheck", "restore", "monitor", "avatar", "credential_test", "recognition"]] = Query(default=[]),
    status: list[Literal["queued", "running", "done", "failed", "cancelled"]] = Query(default=[]),
    subtype: list[Subtype] = Query(default=[]),
    tier: list[Tier] = Query(default=[]),
    has_imported: bool | None = None,
    _: None = Depends(admin),
):
    task = model.Task
    types = []
    if kind:
        types.append(task.kind.in_(kind))
    if subtype:
        types.append(task.subtype.in_(['trash_restore' if value == 'restore' else value for value in subtype]))
    conditions = [sa.or_(*types)] if types else []
    if status:
        conditions.append(task.status.in_(status))
    if tier:
        conditions.append(task.tier.in_(tier))
    if has_imported is not None:
        imported = sa.and_(task.kind.in_(['download', 'monitor', 'import']),
                           sa.func.coalesce(task.result['imported'].as_integer(), 0) > 0)
        conditions.append(imported if has_imported else ~imported)
    with connect(snapshot=True) as db:
        total = db.execute(sa.select(sa.func.count()).select_from(task).where(*conditions)).fetchone()[0]
        page = min(page, max(1, (total + page_size - 1) // page_size))
        now = sa.cast(sa.func.trunc(sa.extract('epoch', sa.func.statement_timestamp())), sa.BigInteger)
        def elapsed(start):
            return sa.func.greatest(0, now - sa.cast(sa.extract('epoch', start), sa.BigInteger))
        running = task.status == 'running'
        runtime = task.runtime_seconds + sa.case((running, elapsed(sa.func.coalesce(task.round_started_at, task.started_at))), else_=0)
        listing = sa.select(task, download_accounts.account_ready(task).label('account_ready'), runtime.label('elapsed_seconds'),
                            sa.case((running, elapsed(task.round_started_at))).label('round_seconds')).where(*conditions)
        items = [dict(row, download_accounts=[]) for row in db.execute(
            listing.order_by(task.id.desc()).limit(page_size).offset((page - 1) * page_size))]
        if items:
            for item in items:
                if not item.pop('account_ready') and item['status'] == 'queued':
                    item['stage'] = '等待可用下载账号'
            by_id = {item['id']: item for item in items}
            binding, account = model.DownloadBinding, model.DownloadAccount
            bindings = db.execute(sa.select(binding.task_id, binding.platform, binding.account_id, account.alias)
                                  .outerjoin(account, account.id == binding.account_id).where(binding.task_id.in_(by_id), ~binding.reassign)
                                  .order_by(binding.task_id, binding.platform))
            for task_id, platform, account_id, alias in bindings:
                by_id[task_id]['download_accounts'].append(dict(platform=platform, id=account_id, alias=alias))
        return {"items": items, "total": total, "page": page, "page_size": page_size}


def record_task_retry(db, row, task_ids):
    previous = row['retry_info'] or {}
    if task_ids and task_ids == previous.get('task_ids'):
        return previous
    info = {'count': previous.get('count', 0) + 1, 'task_ids': task_ids}
    db.execute(sa.update(model.Task).values(retry_info=info).where(model.Task.id == row['id']))
    return info


@app.post("/api/v1/admin/tasks/{task_id}/{action}", response_model_exclude_unset=True)
def task_action(
    task_id: int, action: Literal["cancel", "retry"], body: downloads.RetryInput | None = None,
    _: None = Depends(admin),
) -> downloads.ActionResult:
    with connect(True) as db:
        resolution = body.resolution if body else None
        query = sa.select(model.Task).where(model.Task.id == task_id)
        row = db.execute(query).fetchone()
        if not row:
            fail("任务不存在", 404)
        if action == 'retry' and row['kind'] == 'download':
            downloads.lock_sources(db, [downloads.source_url(row['payload']['url'])])
            row = db.execute(query.with_for_update()).fetchone()
        if action == "cancel":
            downloads.cancel_tasks(db, model.Task.id == task_id)
        elif row["status"] in ("failed", "cancelled"):
            if row['kind'] == 'duplicate_recheck':
                from .duplicate_backfill import current_recheck
                latest = db.execute(current_recheck().with_for_update()).fetchone()
                if not latest or latest['id'] != task_id or latest['status'] not in ('failed', 'cancelled'):
                    fail('只能重试当前算法版本的最新失败或已取消复查任务', 409)
            if row['kind'] == 'recognition':
                fail('图片不保留，请重新上传', 409)
            if row['subtype'] == 'cache_restore':
                batch = row['payload'].get('batch_id')
                if not batch:
                    restore = queue_original_restore(db)
                    task_ids = [source['id'] for source in restore['sources']]
                    info = record_task_retry(db, row, task_ids)
                    return {'ok': True, 'task_id': next(iter(task_ids), None), 'task': {'id': task_id, 'retry_info': info}}
                latest = cache_status.latest_restore(db)
                if latest['id'] != batch and latest['status'] in ('queued', 'running'):
                    fail('另一个全库恢复批次正在进行', 409)
            if (
                row['kind'] == 'avatar'
                and db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.Task)
                    .where(
                        model.Task.kind == 'avatar',
                        model.Task.payload == row['payload'],
                        model.Task.status.in_(['queued', 'running']),
                    )
                ).fetchone()
            ):
                fail('已有头像更新任务', 409)
            if row["kind"] == "monitor":
                from .monitors import enqueue
                tid = enqueue(db, row["payload"]["monitor_id"], retry=row, choice=resolution)
                if isinstance(tid, downloads.TaskConflict):
                    return {'ok': False, 'conflict': tid}
                info = record_task_retry(db, row, [tid])
                return {'ok': True, 'task_id': tid, 'task': {'id': task_id, 'retry_info': info}}
            if row['kind'] == 'download':
                result = downloads.check_download(db, row['payload'], resolution, retry=row)
                if result:
                    if result['status'] == 'duplicate':
                        return {'ok': False, 'duplicate': True, 'task_id': result['task_id']}
                    return {'ok': False, 'conflict': result['conflict']}
            if row["kind"] in ("detect", "rematch", "deduplicate"):
                require_active(db, row["image_id"])
            if (
                row['subtype'] == 'trash_restore'
                and not db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.Image)
                    .where(model.Image.id == row['image_id'], model.Image.hidden.is_(True))
                ).fetchone()
            ):
                fail("图片已恢复，无需重试", 409)
            if (
                row["kind"] in ("rematch", "restore", "deduplicate")
                and db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.Task)
                    .where(
                        model.Task.kind == row['kind'],
                        model.Task.image_id == row['image_id'],
                        model.Task.status.in_(['queued', 'running']),
                    ),
                ).fetchone()
            ):
                fail("该图片已有同类活动任务", 409)
            download_accounts.retry_bindings(db, task_id, task_id)
            task = model.Task
            rank = sa.select(sa.func.coalesce(sa.func.max(task.queue_rank_at), 0) + 1).where(task.status.in_(['queued', 'running'])).scalar_subquery()
            db.execute(sa.update(task).where(task.id == task_id).values(
                status='queued', started_at=None, round_started_at=None, runtime_seconds=None, finished_at=None,
                stage='等待重试', error=None, cancel_requested=False, stalled_rounds=0, download_after=None,
                done=sa.case((sa.or_(task.kind.in_(['download', 'duplicate_recheck']), task.subtype == 'cache_restore'), task.done), else_=0),
                total=task.total if row['kind'] == 'duplicate_recheck' else 0, speed=0, queue_rank_at=rank))
            if row['subtype'] == 'cache_restore':
                from .restore_batches import finish_empty
                finish_empty(db, batch)
            info = record_task_retry(db, row, [])
        else:
            fail("只能重试失败或已取消的任务")
        task = dict(
            db.execute(
                sa.select(
                    model.Task.id,
                    model.Task.status,
                    model.Task.stage,
                    model.Task.cancel_requested,
                    model.Task.done,
                    model.Task.total,
                    model.Task.error,
                    model.Task.rounds,
                    model.Task.started_at,
                    model.Task.finished_at,
                    model.Task.runtime_seconds,
                ).where(model.Task.id == task_id)
            ).fetchone()
        )
        if action == 'retry':
            task['retry_info'] = info
        return {"ok": True, "task": task}


@app.post("/api/v1/admin/cookies/{platform}")
def cookie_upload(
    platform: Literal["instagram", "x"],
    file: UploadFile = File(...),
    _: None = Depends(admin),
):
    content = file.file.read(1024 * 1024 + 1)
    try:
        cookie_bytes(content, platform)
    except ValueError as error:
        fail(str(error))
    with connect(True) as db:
        download_accounts.legacy(db, platform, content)
    return {"ok": True}


@app.delete("/api/v1/admin/cookies/{platform}")
def cookie_delete(platform: Literal["instagram", "x"], _: None = Depends(admin)):
    with connect(True) as db:
        db.execute(sa.delete(model.DownloadAccount).where(model.DownloadAccount.platform == platform, model.DownloadAccount.legacy == 1))
    return {"ok": True}


@app.get('/api/v1/admin/media-cache', response_model=cache_status.CacheStatus)
def get_media_cache(_: None = Depends(admin)):
    return cache_status.status()


def queue_original_restore(db):
    latest = cache_status.latest_restore(db)
    if latest and latest['status'] in ('queued', 'running'):
        return latest
    config = db.execute(sa.select(model.PrivateConfig.value).where(model.PrivateConfig.key == 'media-cache:config')).fetchone()
    low = json.loads(config[0]).get('low_bytes') if config else None
    if low is None:
        fail('未配置缓存低水位，不能批量恢复原图', 409)
    try:
        remaining = media_cache.free_bytes(DATA / 'originals')
    except OSError:
        fail('无法读取原图盘可用空间', 503)
    if remaining <= low:
        fail('原图盘可用空间已达到或低于低水位', 409)
    last_id = db.execute(sa.select(sa.func.coalesce(sa.func.max(model.Image.id), 0))).fetchone()[0]
    from . import restore_batches
    restore_batches.create(db, last_id)
    return cache_status.latest_restore(db)


@app.post('/api/v1/admin/media-cache/restore-originals', response_model=cache_status.OriginalRestore, status_code=202)
def restore_cache_originals(_: None = Depends(admin)):
    with connect(True) as db:
        return queue_original_restore(db)


@app.get("/api/v1/admin/settings")
def get_settings(_: None = Depends(admin)):
    with connect() as db:
        result = settings(db)
        result['cookies'] = {
            platform: bool(
                db.execute(
                    sa.select(sa.literal(1))
                    .select_from(model.DownloadAccount)
                    .where(model.DownloadAccount.platform == platform, model.DownloadAccount.legacy == 1)
                ).fetchone()
            )
            for platform in download_accounts.PLATFORMS
        }
    result["models_ready"] = models_ready()
    return result


class SettingsInput(BaseModel):
    site_title: str = Field(default="Gallery Faces", min_length=1, max_length=100)
    agent_review_rules: str = Field(default='', max_length=4000)
    og_title: str = Field(default="", max_length=100)
    og_description: str = Field(default="", max_length=500)
    og_image: str = Field(default="", max_length=2048)
    og_url: str = Field(default="", max_length=2048)
    og_title_ja: str = Field(default="", max_length=100)
    og_description_ja: str = Field(default="", max_length=500)
    og_image_ja: str = Field(default="", max_length=2048)
    og_url_ja: str = Field(default="", max_length=2048)
    detection_threshold: float = Field(default=0.5, ge=0, le=1)
    face_game_threshold: float = Field(default=0.3, ge=0, le=1)
    threshold: float = Field(ge=0, le=1)
    publisher_threshold: float = Field(default=0.45, ge=0, le=1)
    margin: float = Field(ge=0, le=1)
    publisher_margin: float = Field(default=0.1, ge=0, le=1)
    phash_distance: int = Field(ge=0, le=64)
    aspect_tolerance: float = Field(ge=0, le=1)
    ssim_threshold: float = Field(ge=0, le=1)

    @field_validator("og_title", "og_description", "og_title_ja", "og_description_ja")
    @classmethod
    def trim_open_graph_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("og_image", "og_url", "og_image_ja", "og_url_ja")
    @classmethod
    def validate_open_graph_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        url = TypeAdapter(HttpUrl).validate_python(value)
        if url.username or url.password or any(char.isspace() for char in value):
            raise ValueError("请填写不含用户名、密码或空白字符的完整 HTTP(S) URL")
        return str(url)


@app.post("/api/v1/admin/settings/rematch-below-threshold")
def rematch_below_threshold(_: None = Depends(admin)) -> dict[str, int]:
    with connect(True) as db:
        return {'images': schedule_below_threshold_rematch(db)}


class AppliedMatches(BaseModel):
    faces: int
    image_ids: list[int]
    has_more: bool


@app.post('/api/v1/admin/settings/apply-above-threshold')
def apply_above_threshold(_: None = Depends(admin)) -> AppliedMatches:
    from .db import apply_above_threshold as apply_matches
    with connect(True) as db:
        return AppliedMatches(**apply_matches(db))


@app.put("/api/v1/admin/settings")
def settings_update(body: SettingsInput, _: None = Depends(admin)):
    values = body.model_dump(exclude_unset=True)
    if "site_title" in values:
        values["site_title"] = body.site_title.strip()
    if "site_title" in values and not values["site_title"]:
        fail("站点标题不能为空")
    with connect(True) as db:
        if 'publisher_threshold' not in values or 'publisher_margin' not in values:
            current = settings(db)
            values.setdefault('publisher_threshold', min(float(current['publisher_threshold']), body.threshold))
            values.setdefault('publisher_margin', min(float(current['publisher_margin']), body.margin))
        if values['publisher_threshold'] > body.threshold:
            fail('发布者最低匹配度不能高于普通最低匹配度', 422)
        if values['publisher_margin'] > body.margin:
            fail('发布者领先差值不能高于普通领先差值', 422)
        for key, value in values.items():
            db.execute(sa.update(model.Setting).values(value=str(value)).where(model.Setting.key == key))
    return {"ok": True}


DetectionTag = Literal['whole', 'crop', 'padding', 'rotation', 'flip', 'edge', 'overlay', 'filter', 'blur', 'distinct', 'burst',
                       'no_geometry', 'uncertain', 'legacy_difference', 'no_record']
DuplicateStatus = Literal['pending', 'auto', 'merge', 'separate', 'excluded']


class MissingPerson(BaseModel):
    id: int
    name: str


class DuplicateCandidate(BaseModel):
    a: int
    b: int
    decision: DuplicateStatus
    tags: list[DetectionTag]
    ssim: float | None
    score: float | None
    alignment: AffineMatrix | None = Field(description='SVG matrix mapping pixel edges of image a to image b.')
    overlap_rects: tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None = Field(
        description='Left, top, right, bottom (exclusive) in oriented image pixels, ordered by a then b.')
    images: list[dict]
    merge_representative_id: int = Field(description='Review representative after merging both groups.')
    missing_people: list[MissingPerson] = Field(description='People on active versions absent from the merged review representative.')


class DuplicatePage(BaseModel):
    items: list[DuplicateCandidate]
    total: int
    page: int
    page_size: int
    offset: int = Field(description="Zero-based position of the first returned candidate.")
    index: int = Field(description="Selected index within the returned window.")
    scope_group_id: int | None = Field(default=None, description="Current group of the image used to filter these results.")


@app.get('/api/v1/admin/duplicates/backfill')
def duplicate_backfill_status(_: None = Depends(admin)):
    from .duplicate_backfill import recheck_progress
    from .duplicate_vision import FEATURE_VERSION, VERSION
    with connect(snapshot=True) as db:
        task_count = db.execute(sa.select(sa.func.count()).select_from(model.Task).where(model.Task.kind == 'duplicate_recheck')).fetchone()[0]
        task, feature = model.Task, model.DuplicateFeature
        images = db.execute(
            sa.select(
                sa.func.count().filter(feature.image_id.is_(None)).label('to_index'),
                sa.func.count(feature.image_id).label('to_check'),
                sa.func.count().filter(task.download_after > sa.func.statement_timestamp()).label('deferred'),
            ).select_from(task).outerjoin(feature, sa.and_(
                feature.image_id == task.image_id, feature.version == FEATURE_VERSION,
            )).where(task.kind == 'deduplicate', task.status.in_(['queued', 'running']))
        ).fetchone()
        outcomes = dict(
            db.execute(
                sa.select(model.DuplicateCheck.outcome, sa.func.count())
                .where(model.DuplicateCheck.version == VERSION)
                .group_by(model.DuplicateCheck.outcome)
            )
        )
        rechecks = recheck_progress(db)
    return dict(images, tasks=task_count, version=VERSION, pairs=outcomes, rechecks=rechecks)


@app.get("/api/v1/admin/duplicates", response_model=list[DuplicateCandidate] | DuplicatePage)
def duplicates(
    decision: DuplicateStatus | None = None,
    detection: list[DetectionTag] = Query(default=[], description="Match all selected detection tags."),
    image_id: int | None = Query(None, ge=1, description="Limit results to the active image's current group."),
    pair: list[int] = Query(default=[], max_length=2, description="Anchor image IDs (a, b). Without a direction, locate the pair or fall back to the requested page."),
    direction: Literal['next', 'previous', 'advance', 'restore'] | None = Query(None, description=(
        "Navigate from the anchor, advance after a saved decision, or restore the anchor itself."
    )),
    anchor_score: float | None = Query(None, allow_inf_nan=False, description="Review score at the saved position. Omit for an unscored pair."),
    page: int | None = Query(None, ge=1), page_size: int = Query(50, ge=1, le=100),
    _: None = Depends(admin),
):
    if direction and (page is None or len(pair) != 2):
        fail("按位置加载需要页码和图片对", 422)
    with connect(snapshot=True) as db:
        group = require_active(db, image_id)['group_id'] if image_id is not None else None
        matching = duplicate_review.matching(group, decision, detection)
        if page is not None:
            total, offset, index, result = duplicate_review.review_page(db, matching, page, page_size, pair, direction, anchor_score)
        else:
            items = sa.select(matching).order_by(*duplicate_review.review_order(matching.c)).limit(500)
            result = [dict(row) for row in db.execute(items)]
        if result:
            alignment = model.DuplicateAlignment
            matrices = {(r['a'], r['b']): r['matrix'] for r in db.execute(sa.select(alignment.a, alignment.b, alignment.matrix)
                        .where(sa.tuple_(alignment.a, alignment.b).in_([(p['a'], p['b']) for p in result])))}
            evidence = {
                (row['a'], row['b']): row
                for row in db.execute(
                    sa.select(
                        model.DuplicateCheck.a, model.DuplicateCheck.b, model.DuplicateCheck.tags,
                        model.DuplicateCheck.ssim, model.DuplicateCheck.rects
                    ).where(
                        sa.tuple_(model.DuplicateCheck.a, model.DuplicateCheck.b).in_(
                            [(pair['a'], pair['b']) for pair in result]
                        )
                    )
                )
            }
            for pair in result:
                record = evidence.get((pair['a'], pair['b']))
                pair['tags'] = record['tags'] if record else ['no_record']
                pair['ssim'] = record['ssim'] if record else None
                pair['alignment'] = matrices.get((pair['a'], pair['b']))
                pair['overlap_rects'] = record['rects'] if record else None
        ids = sorted({pair[key] for pair in result for key in ('a', 'b')})
        if ids:
            labels = gallery_labels(db, ids, include_name_ja=True)
            images = {row['id']: dict(row, people=labels[row['id']], sources=[])
                      for row in db.execute(sa.select(model.Image).where(model.Image.id.in_(ids)))}
            for row in db.execute(
                sa.select(model.Source.image_id, model.Post)
                .join(model.Post, model.Post.id == model.Source.post_id)
                .where(model.Source.image_id.in_(ids))
                .order_by(model.Source.image_id, model.Source.id)
            ):
                post = dict(row)
                post['key'] = social.post_key(post)
                del post['embed_id']
                images[post.pop('image_id')]['sources'].append(post)
            for pair in result:
                pair['images'] = [images[pair['a']], images[pair['b']]]
            duplicate_review.add_merge_previews(db, result)
        if page is None:
            return result
        return DuplicatePage(items=result, total=total, page=offset // page_size + 1, page_size=page_size, offset=offset, index=index, scope_group_id=group)


class DuplicateInput(BaseModel):
    a: int
    b: int
    action: Literal["merge", "separate", "delete_a", "delete_b", "delete_both"]


@app.post("/api/v1/admin/duplicates")
def duplicate_action(body: DuplicateInput, _: None = Depends(admin)):
    if body.a == body.b:
        fail("请选择两张不同图片")
    if body.action in ('delete_a', 'delete_b', 'delete_both'):
        from .trash import recycle_pair
        return recycle_pair(body.a, body.b, body.action)
    with connect(True) as db:
        db.execute(sa.select(model.Image.id).where(model.Image.id.in_([body.a, body.b])).order_by(model.Image.id).with_for_update()).fetchall()
        require_active(db, body.a)
        require_active(db, body.b)
        a = db.execute(sa.select(model.Image.group_id).where(model.Image.id == body.a)).fetchone()
        b = db.execute(sa.select(model.Image.group_id).where(model.Image.id == body.b)).fetchone()
        if not a or not b:
            fail("图片不存在", 404)
        if body.action == "merge":
            db.execute(sa.update(model.Image).values(group_id=a[0]).where(model.Image.group_id == b[0]))
            duplicate_alignment.queue_group(db, a[0])
        elif a[0] == b[0]:
            # Remember every separated pair, so future import cannot undo this split.
            for other in db.execute(
                sa.select(model.Image.id).where(model.Image.group_id == b[0], model.Image.id != body.b)
            ).fetchall():
                db.execute(
                    replace_on_conflict(
                        model.DuplicateDecision,
                        dict(a=min(other[0], body.b), b=max(other[0], body.b), decision='separate'),
                        key=['a', 'b'],
                        replace=['decision'],
                    ),
                )
            group = db.execute(sa.insert(model.DuplicateGroup).returning(model.DuplicateGroup.id)).fetchone()[0]
            db.execute(sa.update(model.Image).values(group_id=group).where(model.Image.id == body.b))
        db.execute(pg_insert(model.DuplicateAlignment).values(a=min(body.a, body.b), b=max(body.a, body.b))
                   .on_conflict_do_nothing())
        db.execute(
            replace_on_conflict(model.DuplicateDecision, dict(a=min(body.a, body.b), b=max(body.a, body.b), decision=body.action), key=['a', 'b'], replace=['decision']),
        )
    return {"ok": True, "affected_groups": sorted({a[0], b[0]})}


@app.get("/api/v1/site")
def site():
    with connect() as db:
        config = settings(db)
        return {"site_title": config["site_title"]}


class ManifestResponse(JSONResponse):
    media_type = "application/manifest+json"


PWA_PAGES = {
    "daily": "每日一图", "random": "随机图片", "heatmap": "热力图", "relationships": "人物关系图",
    "face-game": "认脸挑战", "history-quiz": "史官测验",
}


@app.get("/api/v1/site/manifest.webmanifest", response_class=ManifestResponse)
def site_manifest(entry: Literal["gallery", "daily", "random", "heatmap", "relationships", "face-game", "history-quiz", "posts"] = "gallery"):
    with connect() as db:
        title = settings(db)["site_title"]
    page = PWA_PAGES.get(entry)
    path = f"/{entry}" if page else "/"
    return {
        "id": path, "start_url": path, "scope": path, "display": "standalone",
        "name": f"{title} · {page}" if page else title, "short_name": page or title,
        **({"shortcuts": [{"name": name, "url": f"/{slug}"} for slug, name in PWA_PAGES.items()]} if entry == "gallery" else {}),
        "theme_color": "#f6f7f9", "background_color": "#f6f7f9",
        "icons": [{
            "src": "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='512' height='512' viewBox='0 0 32 32'%3E"
                   "%3Crect width='32' height='32' rx='6' fill='%23245ec7'/%3E"
                   "%3Cpath d='M7 23V9h18v14H7m0-3 6-6 5 5 3-3 4 4' fill='none' stroke='white' stroke-width='2'/%3E%3C/svg%3E",
            "sizes": "any", "type": "image/svg+xml",
        }],
    }


@app.get("/api/v1/health")
def health():
    return {"status": "ok"}


@app.get("/api/v1/site/open-graph", response_class=HTMLResponse)
def site_open_graph(locale: Literal["zh", "ja"] = "zh"):
    with connect() as db:
        return HTMLResponse(render_open_graph(settings(db), locale))


from .monitors import install as install_monitors
install_monitors(app, admin)
from .review_results import install as install_review_results
review_packages.install(app, admin)
publishers.install(app, admin)
install_review_results(app, admin)

static = Path(os.environ.get("FRONTEND_DIR", "../frontend/dist"))


def spa(request: Request, path: str):
    if path.startswith("api/"):
        fail("接口不存在", 404)
    with connect() as db:
        metadata = render_open_graph(settings(db))
    html = (static / "index.html").read_text(encoding="utf-8")
    html = html.replace("<!--open-graph-->", metadata)
    if not path:
        from html import escape
        suffix = social.query(request.query_params) if 'query_string' in request.scope else ''
        html = html.replace('</head>', f'<link id="gallery-rss" rel="alternate" type="application/rss+xml" title="订阅图库 RSS" href="{social.RSS_PATH}{escape(suffix)}"></head>')
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "Cloudflare-CDN-Cache-Control": "no-store"})


if static.is_dir():
    app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")
    app.add_api_route("/{path:path}", spa, methods=["GET", "HEAD"], include_in_schema=False)


def require_embedding(embedding, version):
    try:
        validate_embedding(embedding, version)
    except ValueError as error:
        fail(str(error))
