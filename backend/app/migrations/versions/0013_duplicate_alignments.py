"""Save pair geometry independently of duplicate review decisions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY


revision = '0013'
down_revision = '0012'


def seed_alignments(connection):
    connection.exec_driver_sql("""INSERT INTO duplicate_alignments (a,b)
        SELECT a,b FROM duplicate_checks
        UNION SELECT a,b FROM duplicate_decisions
        UNION SELECT l.id,r.id FROM images l JOIN images r
          ON l.group_id=r.group_id AND l.id<r.id
        ON CONFLICT DO NOTHING""")


def upgrade():
    op.create_table('duplicate_alignments',
        sa.Column('a', sa.BigInteger(), sa.ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
        sa.Column('b', sa.BigInteger(), sa.ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
        sa.Column('matrix', ARRAY(sa.Double())),
        sa.Column('retry_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()')))
    op.create_index('duplicate_alignment_ready', 'duplicate_alignments', ['retry_at', 'a', 'b'],
                    postgresql_where=sa.text('retry_at IS NOT NULL'))
    seed_alignments(op.get_bind())


def downgrade():
    op.drop_table('duplicate_alignments')
