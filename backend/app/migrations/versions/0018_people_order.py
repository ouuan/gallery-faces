"""Persist group order and independent member order within each group."""

from alembic import op
import sqlalchemy as sa

revision = '0018'
down_revision = '0017'


def upgrade():
    op.add_column('groups', sa.Column('display_order', sa.BigInteger(), sa.Identity()))
    op.add_column('person_groups', sa.Column('display_order', sa.BigInteger(), sa.Identity()))
    # Identity allocation follows physical row order. Preserve the previous ID order.
    op.execute("""
        UPDATE groups g SET display_order = r.position
        FROM (SELECT id, row_number() OVER (ORDER BY id) AS position FROM groups) r
        WHERE g.id = r.id
    """)
    op.execute("""
        UPDATE person_groups p SET display_order = r.position
        FROM (SELECT group_id, person_id, row_number() OVER (ORDER BY group_id, person_id) AS position
              FROM person_groups) r
        WHERE p.group_id = r.group_id AND p.person_id = r.person_id
    """)


def downgrade():
    op.drop_column('person_groups', 'display_order')
    op.drop_column('groups', 'display_order')
