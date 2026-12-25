"""Queue visual duplicate work as regular tasks."""
from alembic import op
import sqlalchemy as sa

revision = '0026'
down_revision = '0025'

EXPRESSION = """CASE kind
    WHEN 'download' THEN CASE
        WHEN payload->>'url' LIKE '%/i/lists/%' THEN 'list'
        WHEN payload->>'url' LIKE ANY (ARRAY['%x.com/%/status/%', '%twitter.com/%/status/%',
            '%instagram.com/p/%', '%instagram.com/reel/%', '%instagram.com/tv/%']) THEN 'post' ELSE 'account' END
    WHEN 'monitor' THEN CASE WHEN payload->>'mode'='backfill' THEN 'monitor_backfill'
        ELSE coalesce(payload->>'trigger','monitor') END
    WHEN 'detect' THEN CASE WHEN payload->>'mode'='highres' THEN 'highres' ELSE 'auto' END
    WHEN 'rematch' THEN CASE WHEN (payload->>'refresh_all')::boolean THEN 'all_faces' ELSE 'unknown' END
    WHEN 'deduplicate' THEN 'deduplicate'
    WHEN 'duplicate_recheck' THEN 'duplicate_recheck'
    WHEN 'restore' THEN CASE WHEN payload->>'mode'='cache_restore' THEN 'cache_restore' ELSE 'trash_restore' END
    ELSE kind END"""


def upgrade():
    op.execute('DROP TRIGGER IF EXISTS duplicate_visibility ON images')
    op.execute('DROP TABLE IF EXISTS duplicate_backfill')
    op.execute('DROP TABLE IF EXISTS pending_deduplications')
    op.execute('DROP TABLE IF EXISTS duplicate_recheck_progress')
    op.drop_index('task_single_redetect', table_name='tasks')
    op.drop_index('task_compute_queue', table_name='tasks')
    op.drop_index('task_io_queue', table_name='tasks')
    op.execute('ALTER TABLE tasks DROP COLUMN subtype')
    op.execute(f"ALTER TABLE tasks ADD COLUMN subtype text GENERATED ALWAYS AS ({EXPRESSION}) VIRTUAL NOT NULL")
    op.create_index('task_compute_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), sa.literal_column("(kind='rematch') DESC"), 'id'], postgresql_where=sa.text("status='queued' AND kind IN ('deduplicate','detect','rematch','duplicate_recheck')"))
    op.create_index('task_single_redetect', 'tasks', ['image_id', 'id'], postgresql_where="status='queued' AND kind='detect' AND tier='single' AND subtype='highres'")
    op.create_index('task_io_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), 'queue_rank_at', 'id'], postgresql_where=sa.text("status='queued' AND NOT (kind IN ('deduplicate','detect','rematch','duplicate_recheck'))"))
    op.create_index('one_active_deduplicate', 'tasks', ['image_id'], unique=True, postgresql_where="kind='deduplicate' AND status IN ('queued','running')")


def downgrade():
    op.drop_index('one_active_deduplicate', table_name='tasks')
    op.drop_index('task_single_redetect', table_name='tasks')
    op.drop_index('task_compute_queue', table_name='tasks')
    op.drop_index('task_io_queue', table_name='tasks')
    op.drop_column('tasks', 'subtype')
    old = EXPRESSION.replace("    WHEN 'deduplicate' THEN 'deduplicate'\n", '').replace("    WHEN 'duplicate_recheck' THEN 'duplicate_recheck'\n", '')
    op.execute(f"ALTER TABLE tasks ADD COLUMN subtype text GENERATED ALWAYS AS ({old}) VIRTUAL NOT NULL")
    op.create_index('task_compute_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), sa.literal_column("(kind='rematch') DESC"), 'id'], postgresql_where=sa.text("status='queued' AND kind IN ('detect','rematch')"))
    op.create_index('task_single_redetect', 'tasks', ['image_id', 'id'], postgresql_where="status='queued' AND kind='detect' AND tier='single' AND subtype='highres'")
    op.create_index('task_io_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), 'queue_rank_at', 'id'], postgresql_where=sa.text("status='queued' AND NOT (kind IN ('detect','rematch'))"))
