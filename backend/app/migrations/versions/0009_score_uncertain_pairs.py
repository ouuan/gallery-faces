"""Recheck legacy negative results under the scored verifier."""

from alembic import op


revision = '0009'
down_revision = '0008'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=5 WHERE version=4')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT coalesce(c.a,d.a),coalesce(c.b,d.b),5
        FROM duplicate_decisions d FULL JOIN duplicate_checks c USING (a,b)
        JOIN images l ON l.id=coalesce(c.a,d.a)
        JOIN images r ON r.id=coalesce(c.b,d.b)
        WHERE coalesce(c.version,0) < 5
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision='pending' OR (d.decision IS NULL AND c.a IS NOT NULL))
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=4 WHERE version=5')
