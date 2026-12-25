"""Queue visual duplicate work as regular tasks."""
from alembic import op

revision = '0026'
down_revision = '0025'


def queue_indexes(kinds):
    priority = """(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2
                  WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"""
    op.drop_index('task_compute_queue', table_name='tasks')
    op.drop_index('task_io_queue', table_name='tasks')
    op.execute(f"""CREATE INDEX task_compute_queue ON tasks ({priority}, (kind='rematch') DESC, id)
                   WHERE status='queued' AND kind IN ({kinds})""")
    op.execute(f"""CREATE INDEX task_io_queue ON tasks ({priority}, queue_rank_at, id)
                   WHERE status='queued' AND NOT (kind IN ({kinds}))""")


def upgrade():
    # The stored subtype expression already falls back to kind for both new jobs.
    queue_indexes("'deduplicate','detect','rematch','duplicate_recheck'")
    op.create_index('one_active_deduplicate', 'tasks', ['image_id'], unique=True,
                    postgresql_where="kind='deduplicate' AND status IN ('queued','running')")
    op.execute('DROP TRIGGER duplicate_visibility ON images')
    op.execute("""INSERT INTO tasks(kind, image_id, tier, download_after)
                  SELECT 'deduplicate', image_id,
                         CASE WHEN p.image_id IS NULL THEN 'maintenance' ELSE 'bulk' END, b.retry_at
                  FROM pending_deduplications p FULL JOIN duplicate_backfill b USING (image_id)""")
    op.execute("""INSERT INTO tasks(kind, payload, tier, done, total, status, finished_at)
                  SELECT 'duplicate_recheck', jsonb_build_object('version', version), 'maintenance',
                         completed, completed + count(r.a),
                         CASE WHEN count(r.a) = 0 THEN 'done' ELSE 'queued' END,
                         CASE WHEN count(r.a) = 0 THEN now() END
                  FROM duplicate_recheck_progress LEFT JOIN duplicate_rechecks r USING (version)
                  GROUP BY version, completed""")
    op.drop_table('duplicate_backfill')
    op.drop_table('pending_deduplications')
    op.drop_table('duplicate_recheck_progress')


def downgrade():
    op.drop_index('one_active_deduplicate', table_name='tasks')
    queue_indexes("'detect','rematch'")
    op.execute("""CREATE TABLE pending_deduplications (
                  image_id bigint PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE)""")
    op.execute("""CREATE TABLE duplicate_backfill (
                  image_id bigint PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE,
                  phase bigint NOT NULL DEFAULT 0, retry_at timestamptz)""")
    op.create_index('duplicate_work_order', 'duplicate_backfill', ['phase', 'retry_at', 'image_id'])
    op.execute('CREATE TABLE duplicate_recheck_progress (version bigint PRIMARY KEY, completed bigint NOT NULL)')
    op.execute("""INSERT INTO pending_deduplications SELECT image_id FROM tasks
                  WHERE kind='deduplicate' AND status IN ('queued','running') AND tier <> 'maintenance'""")
    op.execute("""INSERT INTO duplicate_backfill(image_id, retry_at) SELECT image_id, download_after FROM tasks
                  WHERE kind='deduplicate' AND status IN ('queued','running')
                    AND (tier='maintenance' OR download_after IS NOT NULL)""")
    op.execute("""INSERT INTO duplicate_recheck_progress
                  SELECT DISTINCT ON (payload->>'version') (payload->>'version')::bigint, done
                  FROM tasks WHERE kind='duplicate_recheck' ORDER BY payload->>'version', id DESC""")
    op.execute("DELETE FROM tasks WHERE kind IN ('deduplicate','duplicate_recheck')")
    op.execute("""CREATE TRIGGER duplicate_visibility AFTER INSERT OR UPDATE OF trashed_at
                  ON images FOR EACH ROW EXECUTE FUNCTION duplicate_visibility()""")
