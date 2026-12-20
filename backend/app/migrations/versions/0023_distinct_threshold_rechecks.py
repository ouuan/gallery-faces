"""Recheck unaligned pairs affected by the new distinct thresholds."""

from alembic import op


revision = '0023'
down_revision = '0022'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=13 WHERE version=12')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,13 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        LEFT JOIN duplicate_alignments alignment USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 13 AND alignment.matrix IS NULL
          AND (c.tags @> ARRAY['distinct']
               OR (c.tags @> ARRAY['no_geometry']
                   AND (c.ssim IS NULL OR (c.ssim >= 0.5 AND c.ssim < 0.7))))
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=12 WHERE version=13')
