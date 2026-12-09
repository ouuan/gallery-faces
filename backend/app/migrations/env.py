from alembic import context

from app.database import engine
from app.schema import Base


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if (connection := context.config.attributes.get('connection')) is None:
    with engine().begin() as connection:
        migrate(connection)
else:
    migrate(connection)
