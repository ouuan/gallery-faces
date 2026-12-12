"""Store pair evidence and schedule affected candidates for verifier v2."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY


revision = '0004'
down_revision = '0003'


RECHECK_CANDIDATES = """SELECT a,b,2 FROM duplicate_decisions d FULL JOIN duplicate_checks c USING (a,b)
    JOIN images l ON l.id = coalesce(d.a,c.a)
    JOIN images r ON r.id = coalesce(d.b,c.b)
    WHERE NOT l.hidden AND NOT r.hidden AND coalesce(c.version,0) < 2 AND (
        d.decision = 'pending' OR (d.decision IS NULL AND c.outcome IN ('excluded','withdrawn')
            AND c.kind IN ('different','no_geometry','uncertain')))"""

SEED_RECHECKS = f'INSERT INTO duplicate_rechecks (a,b,version) {RECHECK_CANDIDATES} ON CONFLICT DO NOTHING'


def upgrade():
    op.add_column('duplicate_checks', sa.Column('tags', ARRAY(sa.Text())))
    op.add_column('duplicate_checks', sa.Column('ssim', sa.Double()))
    op.execute("""UPDATE duplicate_checks SET tags = ARRAY[
        CASE WHEN kind = 'different' THEN 'legacy_difference' ELSE kind END]""")
    op.alter_column('duplicate_checks', 'tags', nullable=False)
    op.create_table('duplicate_rechecks',
                    sa.Column('a', sa.BigInteger(), sa.ForeignKey('images.id', ondelete='CASCADE'), primary_key=True),
                    sa.Column('b', sa.BigInteger(), sa.ForeignKey('images.id', ondelete='CASCADE'), primary_key=True),
                    sa.Column('version', sa.BigInteger(), primary_key=True),
                    sa.Column('done', sa.Boolean(), nullable=False, server_default=sa.false()),
                    sa.Column('retry_at', sa.DateTime(timezone=True)))
    op.create_index('duplicate_recheck_ready', 'duplicate_rechecks', ['version', 'retry_at', 'a', 'b'],
                    postgresql_where=sa.text('NOT done'))
    op.execute(SEED_RECHECKS)


def downgrade():
    op.drop_table('duplicate_rechecks')
    op.drop_column('duplicate_checks', 'ssim')
    op.drop_column('duplicate_checks', 'tags')
