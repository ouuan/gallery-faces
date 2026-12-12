"""Recheck unaligned pairs using symmetric feature matches."""

from alembic import op


revision = '0008'
down_revision = '0007'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=4 WHERE version=3')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,4 FROM duplicate_checks c
        JOIN images l ON l.id=c.a JOIN images r ON r.id=c.b
        LEFT JOIN duplicate_decisions d USING (a,b)
        WHERE c.version < 4 AND c.kind='no_geometry' AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=3 WHERE version=4')
