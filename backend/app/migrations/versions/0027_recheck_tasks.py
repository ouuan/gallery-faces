"""Keep one active algorithm recheck per version."""

from alembic import op

revision = '0027'
down_revision = '0026'


def upgrade():
    # Keep history but retire superseded jobs before enforcing uniqueness.
    op.execute("""UPDATE tasks SET status='cancelled', cancel_requested=true, stage='已取消',
                         finished_at=statement_timestamp()
                  WHERE kind='duplicate_recheck' AND status IN ('queued','running')
                    AND id NOT IN (SELECT max(id) FROM tasks WHERE kind='duplicate_recheck'
                                   GROUP BY payload->>'version')""")
    op.execute("""CREATE UNIQUE INDEX one_active_recheck ON tasks ((payload->>'version'))
                  WHERE kind='duplicate_recheck' AND status IN ('queued','running')""")
    op.execute("""CREATE INDEX recheck_history ON tasks ((payload->>'version'), id)
                  WHERE kind='duplicate_recheck'""")


def downgrade():
    op.drop_index('recheck_history')
    op.drop_index('one_active_recheck')
