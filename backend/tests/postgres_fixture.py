import os
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.database import engine
from app.migration_config import config


@contextmanager
def postgres_schema():
    url = make_url(os.environ['TEST_DATABASE_URL']).set(drivername='postgresql+psycopg')
    schema = f'gallery_test_{uuid4().hex}'
    administrator = create_engine(url)
    with administrator.begin() as connection:
        connection.execute(CreateSchema(schema))
    isolated_url = url.update_query_dict({'options': f'-csearch_path={schema}'})
    with patch.dict(os.environ, {'DATABASE_URL': isolated_url.render_as_string(hide_password=False)}):
        engine.cache_clear()
        try:
            with engine().begin() as connection:
                command.upgrade(config(connection), 'head')
            yield
        finally:
            engine().dispose()
            engine.cache_clear()
            with administrator.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            administrator.dispose()
