import json as std_json
import os
from datetime import date, datetime
from functools import cache

from psycopg import ClientCursor
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url


SCHEMA_LOCK = 1231868458


@cache
def engine():
    if url := os.environ.get('DATABASE_URL'):
        url = make_url(url)
        if url.get_backend_name() != 'postgresql':
            raise ValueError('DATABASE_URL must point to PostgreSQL')
        url = url.set(drivername='postgresql+psycopg')
    else:
        url = URL.create('postgresql+psycopg', username=os.environ.get('PGUSER', 'gallery'),
                         password=os.environ.get('PGPASSWORD'), host=os.environ.get('PGHOST', 'localhost'),
                         port=int(os.environ.get('PGPORT', '5432')), database=os.environ.get('PGDATABASE', 'gallery'))
    return create_engine(url, pool_pre_ping=True, pool_size=16, max_overflow=16, pool_timeout=2, json_serializer=json_dumps,
                         connect_args={'cursor_factory': ClientCursor})


def lock_unavailable(error):
    return getattr(error.orig, 'sqlstate', None) in ('55P03', '57014')


def json_dumps(value):
    def serialize(item):
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        raise TypeError(f'Object of type {type(item).__name__} is not JSON serializable')

    return std_json.dumps(value, default=serialize)


class Row:
    def __init__(self, row):
        self.row = row

    def keys(self):
        return self.row._mapping.keys()

    def __getitem__(self, key):
        return self.row._mapping[key] if isinstance(key, str) else self.row[key]

    def __iter__(self):
        return iter(self.row)

    def __len__(self):
        return len(self.row)

    def __eq__(self, other):
        return tuple(self) == tuple(other)


class Result:
    def __init__(self, result):
        self.result = result

    @property
    def rowcount(self):
        return self.result.rowcount

    def __iter__(self):
        return (Row(row) for row in self.result)

    def fetchone(self):
        row = self.result.fetchone()
        return Row(row) if row is not None else None

    def fetchall(self):
        return list(self)

    def fetchmany(self, size):
        return [Row(row) for row in self.result.fetchmany(size)]


class Database:
    def __init__(self, session):
        self.session = session
        self.connection = session.connection()

    def execute(self, statement, params=None):
        return Result(self.connection.execute(statement, params))

    def executemany(self, statement, params):
        rows = list(params)
        if rows:
            self.connection.execute(statement, rows)
