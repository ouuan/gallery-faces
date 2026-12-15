"""Allow a replacement while the worker winds down a cancelled monitor."""
from alembic import op

revision = '0020'
down_revision = '0019'


def install_index(predicate):
    op.drop_index('one_active_monitor', table_name='tasks')
    op.execute(f"""CREATE UNIQUE INDEX one_active_monitor ON tasks (((payload->>'monitor_id')::bigint))
                   WHERE kind='monitor' AND status IN ('queued','running') {predicate}""")


def upgrade():
    install_index('AND NOT cancel_requested')


def downgrade():
    op.execute("""UPDATE tasks SET status='cancelled', stage='已取消', finished_at=statement_timestamp()
                  WHERE kind='monitor' AND status IN ('queued','running') AND cancel_requested""")
    install_index('')
