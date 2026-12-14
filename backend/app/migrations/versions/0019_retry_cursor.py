"""Keep page checkpoints for failed account imports and monitor tasks."""

from alembic import op

revision = '0019'
down_revision = '0018'


def install_cleanup(keep_cursor):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION task_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.kind IN ('download','monitor') OR NEW.subtype='cache_restore') AND NEW.status IN ('done','cancelled','failed') THEN
                DELETE FROM download_ready WHERE task_id=NEW.id;
                DELETE FROM download_parts WHERE task_id=NEW.id;
                DELETE FROM download_cursors WHERE task_id=NEW.id AND NOT ({keep_cursor});
                DELETE FROM download_item_errors WHERE task_id=NEW.id;
                DELETE FROM download_items WHERE task_id=NEW.id AND (NEW.status='done' OR NEW.kind='monitor');
            END IF;
            IF NEW.kind='import' AND NEW.status='done' THEN DELETE FROM directory_items WHERE task_id=NEW.id; END IF;
            RETURN NULL;
        END $$""")


def upgrade():
    # An earlier page may contain a failed image that needs to be revisited.
    install_cleanup("""
        NEW.status='failed' AND (NEW.kind='monitor' OR NEW.subtype='account')
        AND NOT EXISTS (SELECT 1 FROM download_item_errors WHERE task_id=NEW.id)
    """)


def downgrade():
    install_cleanup('FALSE')
    op.execute("""DELETE FROM download_cursors c USING tasks t
                  WHERE c.task_id=t.id AND t.status='failed'""")
