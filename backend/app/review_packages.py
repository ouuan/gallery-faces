import json
import logging
import secrets
import shutil
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from anyio import CancelScope, to_thread
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from PIL import Image

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from . import db as storage, media_cache, thumbnails, trash
from .group_index import REVIEW_FLAGS
from .importer import SUFFIXES
from .representatives import complete_source
from .review_format import Identifier, Result

PREFIX = '/api/v1/admin/review-packages'
logger = logging.getLogger(__name__)
lock = threading.Lock()
transfers = set()
executor = None


def directory():
    return storage.DATA / 'review-exports'


def cleanup(startup=False):
    with lock, storage.connect(True) as db:
        if startup:
            db.execute(sa.update(model.ReviewBatch).values(status='failed', error='生成中断，请重新导出').where(model.ReviewBatch.status == 'building'))
            for path in directory().glob('*.part'):
                path.unlink(missing_ok=True)
            for path in directory().glob('*.zip'):
                if not db.execute(
                    sa.select(sa.literal(1)).select_from(model.ReviewBatch).where(model.ReviewBatch.id == path.stem, model.ReviewBatch.status == 'ready')
                ).fetchone():
                    path.unlink(missing_ok=True)
            for row in db.execute(sa.select(model.ReviewBatch.id).where(model.ReviewBatch.status == 'ready')):
                if not (directory() / (row['id'] + '.zip')).is_file():
                    db.execute(sa.update(model.ReviewBatch).values(status='expired').where(model.ReviewBatch.id == row['id']))
        for row in db.execute(sa.select(model.ReviewBatch.id).where(model.ReviewBatch.status == 'ready', model.ReviewBatch.expires <= sa.func.statement_timestamp())):
            if row['id'] not in transfers:
                (directory() / (row['id'] + '.zip')).unlink(missing_ok=True)
                db.execute(sa.update(model.ReviewBatch).values(status='expired').where(model.ReviewBatch.id == row['id']))


@contextmanager
def service():
    global executor
    directory().mkdir(exist_ok=True)
    with storage.startup_phase('review package cleanup'):
        cleanup(startup=True)
    stop = threading.Event()

    def sweep():
        while not stop.wait(30):
            try:
                cleanup()
            except Exception:
                logger.exception('Review package cleanup failed')

    with ThreadPoolExecutor(max_workers=1) as pool:
        executor = pool
        from .review_results import run_import
        with storage.connect() as db:
            for row in db.execute(sa.select(model.ReviewImport.id).where(model.ReviewImport.status.in_(['queued', 'running'])).order_by(model.ReviewImport.insertion_order)):
                pool.submit(run_import, row['id'])
        thread = threading.Thread(target=sweep, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
            executor = None


class ExportInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    state: str = 'review'
    image_id: Identifier | None = None
    ids: list[Identifier] = Field(default_factory=list, max_length=500)
    people: str = ''
    publishers: str = ''
    match: Literal['any', 'all', 'exact', 'subset'] = 'any'
    start: str = ''
    end: str = ''


class Job(BaseModel):
    id: str
    status: Literal['building', 'ready', 'downloaded', 'expired', 'failed']
    total: int
    done: int = 0
    expires: datetime | None = None
    error: str | None = None


def snapshot(db, image_id):
    image = db.execute(
        sa.select(
            model.Image.id,
            model.Image.group_id,
            model.Image.width,
            model.Image.height,
            model.Image.sha256,
            model.Image.detection,
            model.Image.error,
        ).where(model.Image.id == image_id)
    ).fetchone()
    faces = []
    db.execute(pg_insert(model.ReviewFaceIdentity).from_select(['face_id'], sa.select(model.Face.id).where(model.Face.image_id == image_id)).on_conflict_do_nothing())
    for row in db.execute(
        sa.select(
            model.Face.id,
            model.ReviewFaceIdentity.token,
            model.Face.box,
            model.Face.revision,
            model.Face.person_id,
            model.Face.locked,
            model.Face.ignored,
            model.Face.candidates,
            (sa.func.length(model.Face.embedding) > 0).label('has_feature'),
        )
        .select_from(model.Face)
        .join(model.ReviewFaceIdentity, model.ReviewFaceIdentity.face_id == model.Face.id)
        .where(model.Face.image_id == image_id)
        .order_by(model.Face.id),
    ):
        faces.append(dict(row, box=row['box'], candidates=row['candidates']))
    rows, token = trash.scope(db, [image_id])
    members = [dict(id=row['id'], filename=row['filename'], already_trashed=bool(row['hidden'])) for row in rows]
    group = (image['group_id'],)
    flags = db.execute(sa.select(model.ReviewGroup).where(model.ReviewGroup.group_id == group[0])).fetchone()
    reasons = [flag for flag in REVIEW_FLAGS if flag not in ('review', 'repeated_person') and flags[flag]]
    if any(not face['ignored'] and not face['locked'] and face['person_id'] is not None for face in faces):
        reasons.append('unconfirmed_match')
    incomplete = [
        row[0]
        for row in db.execute(
            sa.select(model.Image.id)
            .where(model.Image.group_id == group[0], ~model.Image.hidden, ~complete_source(model.Image))
            .order_by(model.Image.id)
        )
    ]
    feedback = [
        dict(row)
        for row in db.execute(
            sa.select(
                model.Feedback.id,
                model.Feedback.image_id,
                model.Feedback.content,
                model.Feedback.created_at,
                model.Feedback.face_id,
                model.Feedback.face_revision,
                model.Feedback.original_name,
                model.Feedback.suggested_person_id,
                model.Feedback.suggested_name,
                model.Feedback.not_face,
            )
            .select_from(model.Image)
            .join(model.Feedback, model.Feedback.image_id == model.Image.id)
            .where(model.Image.group_id == group[0], model.Image.hidden.is_(False), model.Feedback.status == 'pending')
            .order_by(model.Feedback.id)
        )
    ]
    sources = [
        dict(row, coauthors=row['coauthors'] or [])
        for row in db.execute(
            sa.select(
                model.Source.image_id,
                model.Post.id,
                model.Post.post_key,
                model.Post.author,
                model.Post.author_name,
                model.Post.platform,
                model.Post.coauthors,
                model.Post.post_text,
                model.Post.url,
                model.Post.published_at,
            )
            .select_from(model.Image)
            .join(model.Source, model.Source.image_id == model.Image.id)
            .join(model.Post, model.Post.id == model.Source.post_id)
            .where(model.Image.group_id == group[0], model.Image.hidden.is_(False))
            .order_by(model.Image.id, model.Post.id)
        )
    ]
    return dict(image, faces=faces, member_ids=[row['id'] for row in members], members=members, scope_token=token,
                review_reasons=reasons, incomplete_image_ids=incomplete, pending_feedback=feedback, sources=sources)


def start(body):
    from .main import review_selection

    grouped, selection = review_selection(
        body.state, body.image_id, body.start, body.end, body.people, body.match, body.publishers
    )
    if not grouped:
        raise HTTPException(400, '回收站图片不能导出')
    if body.ids:
        selection = selection.where(model.ReviewGroup.representative.in_(body.ids))
    batch = secrets.token_hex(16)
    with storage.connect(True) as db:
        ids = db.connection.scalars(selection.with_only_columns(model.ReviewGroup.representative).order_by(model.ReviewGroup.group_id)).all()
        if not ids or (body.ids and set(ids) != set(body.ids)):
            raise HTTPException(409, '导出范围已变化或为空，请刷新后重试')
        instructions = storage.settings(db)['agent_review_rules']
        db.execute(
            sa.insert(model.ReviewBatch).values(id=batch, status='building', instructions=instructions, total=len(ids)),
        )
        db.executemany(
            sa.insert(model.ReviewSnapshot),
            (dict(batch=batch, image_id=identifier, snapshot=snapshot(db, identifier)) for identifier in ids),
        )
        db.execute(sa.insert(model.ReviewRoster).from_select(['batch', 'exported_id', 'person_id'], sa.select(sa.literal(batch), model.Person.id, model.Person.id)))
        db.execute(
            sa.insert(model.ReviewGroupRoster).from_select(
                ['batch', 'exported_id', 'group_id', 'name', 'name_ja'],
                sa.select(sa.literal(batch), model.Group.id, model.Group.id, model.Group.name, model.Group.name_ja),
            )
        )
    executor.submit(build, batch, instructions, body.state)
    return Job(id=batch, status='building', total=len(ids))


def write_json(archive, name, value):
    archive.writestr(name, json.dumps(value, ensure_ascii=False, indent=2), compress_type=zipfile.ZIP_DEFLATED)


def snapshot_rows(db, batch):
    after = 0
    while rows := db.execute(
        sa.select(model.ReviewSnapshot.image_id, model.ReviewSnapshot.snapshot, model.Image)
        .select_from(model.ReviewSnapshot)
        .outerjoin(model.Image, sa.and_(model.Image.id == model.ReviewSnapshot.image_id, model.Image.hidden.is_(False)))
        .where(model.ReviewSnapshot.batch == batch, model.ReviewSnapshot.image_id > after)
        .order_by(model.ReviewSnapshot.image_id)
        .limit(media_cache.RECOVERY_WORKERS)
    ).fetchall():
        recoveries = [media_cache.prefetch(row, 'image') if row['id'] else None for row in rows]
        for row, recovery in zip(rows, recoveries):
            yield row['image_id'], row['snapshot'], recovery
        after = rows[-1]['image_id']


def build(batch, instructions, selected_state):
    from .main import MediaRead, people, reference_crop, cropped_image

    partial = directory() / (batch + '.part')
    try:
        with zipfile.ZipFile(partial, 'w') as archive, storage.connect() as db:
            roster = []
            allowed = {row[0] for row in db.execute(sa.select(model.ReviewRoster.person_id).where(model.ReviewRoster.batch == batch))}
            for person in people():
                if person['id'] not in allowed:
                    continue
                refs = []
                for row in db.execute(
                    sa.select(model.ReferenceImage.id).where(model.ReferenceImage.person_id == person['id'], storage.active_reference).order_by(model.ReferenceImage.id),
                ).fetchall():
                    try:
                        with MediaRead(background=True) as reads:
                            data = reference_crop(row['id'], reads).body
                    except (HTTPException, OSError, ValueError):
                        continue
                    name = f"references/{person['id']}/{row['id']}.jpg"
                    archive.writestr(name, data)
                    refs.append(name)
                    if len(refs) == 3:
                        break
                roster.append(dict(person, references=refs, missing_references=not refs))
            write_json(archive, 'people.json', roster)
            groups = db.execute(
                sa.select(
                    model.ReviewGroupRoster.exported_id.label('id'),
                    model.ReviewGroupRoster.name,
                    model.ReviewGroupRoster.name_ja,
                )
                .where(model.ReviewGroupRoster.batch == batch)
                .order_by(model.ReviewGroupRoster.exported_id)
            )
            write_json(archive, 'groups.json', [dict(row) for row in groups])
            images = []
            for identifier, item, recovery in snapshot_rows(db, batch):
                item.pop('scope_token')
                item.pop('sha256')
                with MediaRead(background=True) as reads:
                    path = reads.pin({'id': identifier}, 'image', recovery=recovery)
                    with Image.open(path) as image:
                        suffix = SUFFIXES[image.format]
                    item['display'] = f'images/{identifier}/display{suffix}'
                    with path.open('rb') as source, archive.open(item['display'], 'w', force_zip64=True) as target:
                        shutil.copyfileobj(source, target)
                    for face in item['faces']:
                        face.pop('token')
                        face['crop'] = f"images/{identifier}/face-{face['id']}.jpg"
                        archive.writestr(face['crop'], cropped_image(path, face['box']).body)
                for source in item['sources']:
                    source.pop('post_key')
                for member in item['members']:
                    member.pop('filename')
                    if member['id'] == identifier:
                        member['preview'] = item['display']
                    else:
                        try:
                            with storage.connect() as reader:
                                row = reader.execute(
                                    sa.select(model.Image.id, model.Image.filename, model.Image.thumbnail_format).where(
                                        model.Image.id == member['id']
                                    )
                                ).fetchone()
                            if row is None:
                                raise FileNotFoundError(member['id'])
                            handle, current = thumbnails.open_file(row)
                            with handle:
                                path = thumbnails.filename(f"images/{identifier}/member-{member['id']}", current['thumbnail_format'])
                                with archive.open(path, 'w') as target:
                                    shutil.copyfileobj(handle, target)
                            member['preview'] = path
                        except FileNotFoundError:
                            member['preview'] = None
                name = f'images/{identifier}/metadata.json'
                write_json(archive, name, item)
                images.append(name)
                if len(images) == 1 or len(images) % 10 == 0:
                    with storage.connect(True) as progress:
                        progress.execute(sa.update(model.ReviewBatch).values(done=len(images)).where(model.ReviewBatch.id == batch))
            write_json(
                archive,
                'manifest.json',
                dict(version=1, batch=batch, instructions=instructions, selected_state=selected_state,
                     images=images, people='people.json', groups='groups.json'),
            )
            archive.write(Path(__file__).with_name('review-kit') / 'SKILL.md', 'SKILL.md')
            write_json(archive, 'review-result.schema.json', Result.model_json_schema())
            write_json(archive, 'review-result.example.json', dict(version=1, batch=batch, suggestions=[]))
        partial.replace(partial.with_suffix('.zip'))
        with storage.connect(True) as db:
            db.execute(
                sa.update(model.ReviewBatch)
                .values(
                    done=model.ReviewBatch.total, status='ready', expires=sa.func.statement_timestamp() + timedelta(hours=1)
                )
                .where(model.ReviewBatch.id == batch)
            )
    except Exception:
        logger.exception('Review package generation failed: %s', batch)
        partial.unlink(missing_ok=True)
        with storage.connect(True) as db:
            db.execute(
                sa.update(model.ReviewBatch).values(status='failed', error='生成失败，请检查图片是否可用并重新导出').where(model.ReviewBatch.id == batch),
            )


class Download(FileResponse):
    def finish(self, complete):
        batch = self.path.stem
        with lock:
            transfers.discard(batch)
            if complete:
                self.path.unlink(missing_ok=True)
                with storage.connect(True) as db:
                    db.execute(sa.update(model.ReviewBatch).values(status='downloaded').where(model.ReviewBatch.id == batch))

    async def __call__(self, scope, receive, send):
        complete = False

        async def forward(message):
            nonlocal complete
            await send(message)
            if message['type'] == 'http.response.body' and not message.get('more_body'):
                complete = True

        try:
            await super().__call__(
                {
                    **scope,
                    'extensions': {},
                    'headers': [(key, value) for key, value in scope['headers'] if key != b'range'],
                },
                receive,
                forward,
            )
        finally:
            with CancelScope(shield=True):
                await to_thread.run_sync(self.finish, complete)


def install(app, admin):
    router = APIRouter(prefix=PREFIX, dependencies=[Depends(admin)])

    @router.post('/exports', response_model=Job, status_code=202)
    def export_review(body: ExportInput):
        return start(body)

    @router.get('/exports/{batch}', response_model=Job)
    def export_status(batch: str):
        with storage.connect() as db:
            row = db.execute(sa.select(model.ReviewBatch).where(model.ReviewBatch.id == batch)).fetchone()
            if not row:
                raise HTTPException(404, '导出任务不存在')
            return dict(row)

    @router.get(
        '/exports/{batch}/download', response_class=FileResponse, responses={200: {'content': {'application/zip': {}}}}
    )
    def download_review(batch: str):
        with lock:
            job = export_status(batch)
            if job['status'] != 'ready' or job['expires'] <= datetime.now(timezone.utc):
                raise HTTPException(410, '审核包尚未就绪、已下载或已过期')
            if batch in transfers:
                raise HTTPException(409, '该审核包正在下载')
            transfers.add(batch)
        return Download(directory() / (batch + '.zip'), filename=f'review-{batch}.zip', media_type='application/zip')

    app.include_router(router)
