"""Recheck reviewable pairs affected by the color and overlay verifier."""

from alembic import op


revision = '0007'
down_revision = '0006'


def seed_rechecks(connection):
    # Carry forward unfinished work, including its local-file retry time.
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=3 WHERE version=2')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT a,b,3 FROM duplicate_decisions d FULL JOIN duplicate_checks c USING (a,b)
        JOIN images l ON l.id=coalesce(d.a,c.a)
        JOIN images r ON r.id=coalesce(d.b,c.b)
        WHERE NOT l.hidden AND NOT r.hidden AND coalesce(c.version,0) < 3
          AND (d.decision='pending' OR (d.decision IS NULL AND c.version=2 AND
               (c.kind='uncertain' OR c.tags && ARRAY['overlay','filter','edge'])))
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=2 WHERE version=3')
