"""Retain review evidence and compact completed verifier jobs into counters."""

from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'


# Keep decision evidence even when a manual decision followed an exclusion.
# Whole-image hashes use the historical 64-bit pHash candidate radius.
HASH_DISTANCE = """bit_count(('x'||lpad(nullif(l.phash,''),16,'0'))::bit(64)
                           # ('x'||lpad(nullif(r.phash,''),16,'0'))::bit(64))"""

RETAINED_CHECKS = f"""SELECT c.* FROM duplicate_checks c
    JOIN images l ON l.id=c.a JOIN images r ON r.id=c.b
    WHERE c.outcome NOT IN ('excluded','withdrawn')
       OR EXISTS (SELECT 1 FROM duplicate_decisions d WHERE d.a=c.a AND d.b=c.b)
       OR {HASH_DISTANCE} <= 10"""


# v1 no_geometry means both hash retrieval and geometric verification failed
# for this pair. With the same features, v2's unregistered path only returns
# negative results, which would be discarded outside the whole-hash radius.
SKIPPABLE_PAIRS = f"""SELECT c.a,c.b FROM duplicate_checks c
    JOIN images l ON l.id=c.a JOIN images r ON r.id=c.b
    WHERE c.version=1 AND c.kind='no_geometry' AND c.outcome='excluded'
      AND NOT l.hidden AND NOT r.hidden AND {HASH_DISTANCE} > 10
      AND NOT EXISTS (SELECT 1 FROM duplicate_decisions d WHERE d.a=c.a AND d.b=c.b)"""


def compact_checks(connection):
    # Copy the retained subset so the old heap and indexes release disk on commit.
    connection.exec_driver_sql('LOCK TABLE duplicate_checks IN ACCESS EXCLUSIVE MODE')
    connection.exec_driver_sql('CREATE TEMP TABLE retained_duplicate_checks ON COMMIT DROP AS ' + RETAINED_CHECKS)
    connection.exec_driver_sql('TRUNCATE duplicate_checks')
    connection.exec_driver_sql('INSERT INTO duplicate_checks SELECT * FROM retained_duplicate_checks')
    connection.exec_driver_sql('DROP TABLE pg_temp.retained_duplicate_checks')


def upgrade():
    op.execute('LOCK TABLE duplicate_rechecks, duplicate_checks IN ACCESS EXCLUSIVE MODE')
    op.create_table('duplicate_recheck_progress',
                    sa.Column('version', sa.BigInteger(), primary_key=True, autoincrement=False),
                    sa.Column('completed', sa.BigInteger(), nullable=False))
    op.execute('INSERT INTO duplicate_recheck_progress SELECT version,count(*) FROM duplicate_rechecks WHERE done GROUP BY version')
    op.execute(f"""CREATE TEMP TABLE remaining_rechecks ON COMMIT DROP AS
        SELECT q.a,q.b,q.version,q.retry_at FROM duplicate_rechecks q
        LEFT JOIN ({SKIPPABLE_PAIRS}) s ON q.version=2 AND s.a=q.a AND s.b=q.b
        WHERE NOT q.done AND s.a IS NULL""")
    op.execute('TRUNCATE duplicate_rechecks')
    op.drop_index('duplicate_recheck_ready', table_name='duplicate_rechecks')
    op.drop_column('duplicate_rechecks', 'done')
    op.execute('INSERT INTO duplicate_rechecks(a,b,version,retry_at) SELECT a,b,version,retry_at FROM remaining_rechecks')
    op.execute('DROP TABLE pg_temp.remaining_rechecks')
    op.create_index('duplicate_recheck_ready', 'duplicate_rechecks', ['version', 'retry_at', 'a', 'b'])
    compact_checks(op.get_bind())


def downgrade():
    op.drop_index('duplicate_recheck_ready', table_name='duplicate_rechecks')
    op.add_column('duplicate_rechecks', sa.Column('done', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index('duplicate_recheck_ready', 'duplicate_rechecks', ['version', 'retry_at', 'a', 'b'],
                    postgresql_where=sa.text('NOT done'))
    op.drop_table('duplicate_recheck_progress')
