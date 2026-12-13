"""Recheck uncertain pairs with color-managed pixels and local resampling checks."""

from alembic import op


revision = '0014'
down_revision = '0013'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=9 WHERE version=8')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,9 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 9 AND c.tags @> ARRAY['uncertain']
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=8 WHERE version=9')
