from typing import Annotated
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .db import connect
from .schema import Announcement as AnnouncementRow, NOW


class AnnouncementInput(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Announcement(AnnouncementInput):
    id: int
    published_at: datetime


class AdminAnnouncement(Announcement):
    archived_at: datetime | None


def publish(db, body):
    with Session(bind=db.connection) as session:
        row = AnnouncementRow(title=body.title, content=body.content)
        session.add(row)
        session.flush()
        return AdminAnnouncement.model_validate(row, from_attributes=True)


def archive(db, announcement_id):
    with Session(bind=db.connection) as session:
        statement = (update(AnnouncementRow)
                     .where(AnnouncementRow.id == announcement_id, AnnouncementRow.archived_at.is_(None))
                     .values(archived_at=text(NOW)).returning(AnnouncementRow))
        if row := session.scalar(statement):
            return AdminAnnouncement.model_validate(row, from_attributes=True)
        if session.get(AnnouncementRow, announcement_id) is not None:
            raise HTTPException(409, '通知已归档')
    raise HTTPException(404, '通知不存在')


def router(admin):
    routes = APIRouter(prefix='/api/v1')
    manage = APIRouter(prefix='/admin/announcements', dependencies=[Depends(admin)])

    @routes.get('/announcements', response_model=list[Announcement])
    def active_announcements():
        with connect() as db, Session(bind=db.connection) as session:
            statement = (select(AnnouncementRow).where(AnnouncementRow.archived_at.is_(None))
                         .order_by(AnnouncementRow.published_at, AnnouncementRow.id))
            return [Announcement.model_validate(row, from_attributes=True) for row in session.scalars(statement)]

    @manage.get('', response_model=list[AdminAnnouncement])
    def admin_announcements():
        with connect() as db, Session(bind=db.connection) as session:
            statement = select(AnnouncementRow).order_by(AnnouncementRow.published_at.desc(), AnnouncementRow.id.desc())
            return [AdminAnnouncement.model_validate(row, from_attributes=True) for row in session.scalars(statement)]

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
