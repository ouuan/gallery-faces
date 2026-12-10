"""Initialize the publisher threshold from each installation's saved threshold."""

from alembic import op


revision = '0003'
down_revision = '0002'


def upgrade():
    op.execute("INSERT INTO settings (key, value) SELECT 'publisher_threshold', greatest(0, value::numeric - 0.05)::text "
               "FROM settings WHERE key = 'threshold'")


def downgrade():
    op.execute("DELETE FROM settings WHERE key = 'publisher_threshold'")
