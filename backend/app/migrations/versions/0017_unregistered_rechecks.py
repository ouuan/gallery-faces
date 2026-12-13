"""Recheck unaligned pairs with the higher mutual match threshold."""

from alembic import op


revision = '0017'
down_revision = '0016'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=10 WHERE version=9')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,10 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 10 AND c.tags @> ARRAY['no_geometry']
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=9 WHERE version=10')
