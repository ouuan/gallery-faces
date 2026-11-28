from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints

from .db import connect


class AnnouncementInput(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Announcement(AnnouncementInput):
    id: int
    published_at: str


class AdminAnnouncement(Announcement):
    archived_at: str | None


def publish(db, body):
    return dict(db.execute('INSERT INTO announcements(title,content) VALUES(?,?) RETURNING *',
                           (body.title, body.content)).fetchone())


def archive(db, announcement_id):
    row = db.execute("UPDATE announcements SET archived_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                     'WHERE id=? AND archived_at IS NULL RETURNING *', (announcement_id,)).fetchone()
    if row:
        return dict(row)
    if db.execute('SELECT 1 FROM announcements WHERE id=?', (announcement_id,)).fetchone():
        raise HTTPException(409, '通知已归档')
    raise HTTPException(404, '通知不存在')


def router(admin):
    routes = APIRouter(prefix='/api/v1')
    manage = APIRouter(prefix='/admin/announcements', dependencies=[Depends(admin)])

    @routes.get('/announcements', response_model=list[Announcement])
    def active_announcements():
        with connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM announcements WHERE archived_at IS NULL '
                                                    'ORDER BY published_at, id')]

    @manage.get('', response_model=list[AdminAnnouncement])
    def admin_announcements():
        with connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM announcements ORDER BY published_at DESC, id DESC')]

    @manage.post('', response_model=AdminAnnouncement, status_code=201)
    def publish_announcement(body: AnnouncementInput):
        with connect(True) as db:
            return publish(db, body)

    @manage.post('/{announcement_id}/replace', response_model=AdminAnnouncement, status_code=201)
    def replace_announcement(announcement_id: int, body: AnnouncementInput):
        with connect(True) as db:
            archive(db, announcement_id)
            return publish(db, body)

    @manage.post('/{announcement_id}/archive', response_model=AdminAnnouncement)
    def archive_announcement(announcement_id: int):
        with connect(True) as db:
            return archive(db, announcement_id)

    routes.include_router(manage)
    return routes
