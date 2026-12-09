import pytest

from sqlalchemy import select

from app.database import engine
from app.schema import Base, Setting
from postgres_fixture import postgres_schema


@pytest.fixture(scope='session')
def database_schema():
    with postgres_schema():
        quote = engine().dialect.identifier_preparer.quote
        tables = ', '.join(quote(table.name) for table in Base.metadata.sorted_tables)
        with engine().connect() as connection:
            settings = [dict(row) for row in connection.execute(select(Setting.__table__)).mappings()]
        yield f'TRUNCATE TABLE {tables} RESTART IDENTITY', settings


@pytest.fixture
def database(database_schema):
    truncate, settings = database_schema
    with engine().begin() as connection:
        connection.exec_driver_sql(truncate)
        connection.execute(Setting.__table__.insert(), settings)


@pytest.fixture
def ready_accounts(client):
    for platform, cookies in [('x', 'auth_token=test'), ('instagram', 'sessionid=test')]:
        response = client.post('/api/v1/admin/accounts', data={
            'platform': platform, 'alias': platform, 'text': cookies, 'round_pause_minutes': 0,
        })
        assert response.status_code == 200
