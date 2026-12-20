"""Retry unaligned pairs after fixing degenerate registration."""

from alembic import op


revision = '0022'
down_revision = '0021'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=12 WHERE version=11')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,12 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        LEFT JOIN duplicate_alignments alignment USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 12 AND alignment.matrix IS NULL
          AND c.tags && ARRAY['no_geometry','distinct']
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=11 WHERE version=12')
