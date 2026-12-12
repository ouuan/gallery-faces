"""Recheck historical blur evidence with stricter model validation."""

from alembic import op


revision = '0012'
down_revision = '0011'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=8 WHERE version=7')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,8 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 8 AND c.tags @> ARRAY['blur']
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=7 WHERE version=8')
