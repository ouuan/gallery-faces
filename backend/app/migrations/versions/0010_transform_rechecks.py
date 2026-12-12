"""Recheck pending and excluded pairs with orientation-aware registration."""

from alembic import op
import sqlalchemy as sa


revision = '0010'
down_revision = '0009'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=6 WHERE version=5')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT coalesce(c.a,d.a),coalesce(c.b,d.b),6
        FROM duplicate_decisions d FULL JOIN duplicate_checks c USING (a,b)
        JOIN images l ON l.id=coalesce(c.a,d.a)
        JOIN images r ON r.id=coalesce(c.b,d.b)
        WHERE coalesce(c.version,0) < 6
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision='pending' OR (d.decision IS NULL AND c.tags && ARRAY['burst','distinct','no_geometry','uncertain']))
        ON CONFLICT DO NOTHING""")


def upgrade():
    op.drop_column('duplicate_checks', 'kind')
    seed_rechecks(op.get_bind())


def downgrade():
    op.add_column('duplicate_checks', sa.Column('kind', sa.Text()))
    op.execute("""UPDATE duplicate_checks SET kind =
        CASE WHEN tags[1]='legacy_difference' THEN 'different' ELSE tags[1] END""")
    op.alter_column('duplicate_checks', 'kind', nullable=False)
    op.execute('UPDATE duplicate_rechecks SET version=5 WHERE version=6')
