"""Recheck exclusions and low-SSIM unaligned pairs under the new distinct rule."""

from alembic import op


revision = '0021'
down_revision = '0020'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=11 WHERE version=10')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT c.a,c.b,11 FROM duplicate_checks c
        LEFT JOIN duplicate_decisions d USING (a,b)
        LEFT JOIN duplicate_alignments alignment USING (a,b)
        JOIN images l ON l.id=c.a
        JOIN images r ON r.id=c.b
        WHERE c.version < 11 AND alignment.matrix IS NULL
          AND ((c.tags = ARRAY['distinct'] AND (c.ssim IS NULL OR c.ssim >= 0.5))
               OR (c.tags @> ARRAY['no_geometry'] AND (c.ssim IS NULL OR c.ssim < 0.5)))
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision IS NULL OR d.decision='pending')
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=10 WHERE version=11')
