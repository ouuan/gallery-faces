"""Store visual words once as 32-bit integers."""

import zlib

from alembic import op
import numpy as np
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'


def upgrade():
    # PostgreSQL 18's parallel GIN build can leave a substantially larger
    # visual-word index. Use the compact serial build for this rewrite.
    op.execute("SET LOCAL max_parallel_maintenance_workers = 0")
    op.execute("""ALTER TABLE duplicate_word_lists DROP COLUMN packed,
               ALTER COLUMN words TYPE integer[] USING words::integer[]""")


def downgrade():
    op.execute("""ALTER TABLE duplicate_word_lists ADD COLUMN packed bytea,
               ALTER COLUMN words TYPE bigint[] USING words::bigint[]""")
    connection = op.get_bind()
    words = sa.table('duplicate_word_lists', sa.column('image_id', sa.BigInteger),
                     sa.column('words', sa.ARRAY(sa.BigInteger)), sa.column('packed', sa.LargeBinary))
    query = sa.select(words.c.image_id, words.c.words).order_by(words.c.image_id).limit(512)
    batch = connection.execute(query).all()
    while batch:
        updates = []
        for identifier, values in batch:
            deltas = np.diff(np.asarray(values, dtype='<u4'), prepend=np.uint32(0)).astype('<u4', copy=False)
            packed = zlib.compress(deltas.view(np.uint8).reshape(-1, 4).T.tobytes(), 1)
            updates.append(dict(identifier=identifier, packed=packed))
        connection.execute(words.update().where(words.c.image_id == sa.bindparam('identifier'))
                           .values(packed=sa.bindparam('packed')), updates)
        batch = connection.execute(query.where(words.c.image_id > batch[-1].image_id)).all()
    op.alter_column('duplicate_word_lists', 'packed', nullable=False)
