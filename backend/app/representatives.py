"""Select an image without moving its detection or human review records."""
from fastapi import HTTPException
import sqlalchemy as sa
from sqlalchemy.orm import aliased
from .schema import Image, Post, Source
from .trash import require_active, require_active_face


def complete_source(image):
    return (sa.select(Source.id).join(Post, Post.id == Source.post_id).where(Source.image_id == image.id,
            Post.author.is_not(None), Post.published_at.is_not(None), Post.url.is_not(None)).correlate(image).exists())


def public_image(image):
    return sa.and_(~image.hidden, image.detection == 'done', complete_source(image))


def representative_id(group, *, public=False):
    image = aliased(Image)
    return (sa.select(image.id).where(image.group_id == group, public_image(image) if public else ~image.hidden)
            .order_by(image.file_size.desc(), image.id).limit(1).scalar_subquery())


def require_representative(db, image_id):
    row = require_active(db, image_id)
    representative = db.connection.scalar(sa.select(representative_id(row['group_id'])))
    if representative != image_id:
        raise HTTPException(409, "代表图已变化，请刷新后审核当前代表图")
    return row


def require_representative_face(db, face_id):
    image = require_active_face(db, face_id)
    return require_representative(db, image["id"])
