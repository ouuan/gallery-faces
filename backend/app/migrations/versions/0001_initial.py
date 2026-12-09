from alembic import op

from app.migrations.v1_schema import metadata, settings
from app.schema import DEFAULT_SETTINGS
from app.triggers import install


revision = '0001'
down_revision = None


def upgrade():
    connection = op.get_bind()
    metadata.create_all(connection)
    install(connection)
    connection.execute(settings.insert(), [{'key': key, 'value': value} for key, value in DEFAULT_SETTINGS.items()])


def downgrade():
    raise RuntimeError('Restore the previous backup to downgrade the database')
