import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from .schema import DuplicateAlignment, Image


def save(db, a, b, matrix):
    statement = insert(DuplicateAlignment).values(a=a, b=b, matrix=matrix, retry_at=None)
    db.execute(statement.on_conflict_do_update(index_elements=['a', 'b'],
               set_=dict(matrix=statement.excluded.matrix, retry_at=None)))


def queue_group(db, group_id):
    left, right = Image.__table__.alias(), Image.__table__.alias()
    pairs = sa.select(left.c.id, right.c.id).where(
        left.c.group_id == group_id, right.c.group_id == group_id, left.c.id < right.c.id)
    db.execute(insert(DuplicateAlignment).from_select(['a', 'b'], pairs).on_conflict_do_nothing())
