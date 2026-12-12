"""Recheck pending and excluded pairs with local edit verification."""

from alembic import op


revision = '0011'
down_revision = '0010'


def seed_rechecks(connection):
    connection.exec_driver_sql('UPDATE duplicate_rechecks SET version=7 WHERE version=6')
    connection.exec_driver_sql("""INSERT INTO duplicate_rechecks(a,b,version)
        SELECT coalesce(c.a,d.a),coalesce(c.b,d.b),7
        FROM duplicate_decisions d FULL JOIN duplicate_checks c USING (a,b)
        JOIN images l ON l.id=coalesce(c.a,d.a)
        JOIN images r ON r.id=coalesce(c.b,d.b)
        WHERE coalesce(c.version,0) < 7
          AND NOT l.hidden AND NOT r.hidden
          AND (d.decision='pending' OR (d.decision IS NULL AND c.tags && ARRAY['burst','distinct','no_geometry','uncertain']))
        ON CONFLICT DO NOTHING""")


def upgrade():
    seed_rechecks(op.get_bind())


def downgrade():
    op.execute('UPDATE duplicate_rechecks SET version=6 WHERE version=7')
