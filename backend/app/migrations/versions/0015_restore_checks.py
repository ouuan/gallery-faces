"""Only restore workers register file recovery checks."""

from alembic import op

revision = '0015'
down_revision = '0014'


def upgrade():
    op.execute('DROP TRIGGER hidden_restore_check ON images')
    op.execute('DROP FUNCTION hidden_restore_check()')


def downgrade():
    op.execute("""
        CREATE FUNCTION hidden_restore_check() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT OLD.hidden AND NEW.hidden THEN
                INSERT INTO pending_restore_checks(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END $$""")
    op.execute('CREATE TRIGGER hidden_restore_check AFTER UPDATE OF hidden ON images '
               'FOR EACH ROW EXECUTE FUNCTION hidden_restore_check()')
