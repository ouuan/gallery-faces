import json as std_json
import os
import re
from datetime import date, datetime
from functools import cache

from psycopg import ClientCursor
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, make_url
from psycopg.types.json import Json
from psycopg.types.json import Jsonb


SCHEMA_LOCK = 1231868458
SQL_TOKENS = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|(?<!:):([a-zA-Z_]\w*)|\?")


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
    return create_engine(url, pool_pre_ping=True, pool_size=16, max_overflow=16, pool_timeout=2,
                         connect_args={'cursor_factory': ClientCursor})


def lock_unavailable(error):
    return getattr(error.orig, 'sqlstate', None) in ('55P03', '57014')


def jsonb(value):
    return Jsonb(value, dumps=json_dumps)


def json(value):
    return Json(value, dumps=json_dumps)


def json_dumps(value):
    def serialize(item):
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        raise TypeError(f'Object of type {type(item).__name__} is not JSON serializable')

    return std_json.dumps(value, default=serialize)


@cache
def driver_sql(sql):
    def placeholder(match):
        if match[1]:
            return f'%({match[1]})s'
        return '%s' if match[0] == '?' else match[0]

    return SQL_TOKENS.sub(placeholder, sql.replace('%', '%%'))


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
    def __init__(self, connection):
        self.connection = connection
        self.trace = None

    @property
    def trace(self):
        return self._trace

    @trace.setter
    def trace(self, callback):
        self._trace = callback
        if callback is not None:
            event.listen(self.connection, 'before_cursor_execute', lambda connection, cursor, statement, parameters, context, many:
                         callback(statement))

    def execute(self, statement, params=None):
        if not isinstance(statement, str):
            return self.connection.execute(statement, params)
        if statement == 'BEGIN':
            return self.connection.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        if params is None or len(params) == 0:
            return Result(self.connection.exec_driver_sql(statement.replace('%', '%%')))
        bound = params if isinstance(params, dict) else tuple(params)
        query = driver_sql(statement)
        return Result(self.connection.exec_driver_sql(query, bound))

    def executemany(self, statement, params):
        rows = list(params)
        if rows:
            self.connection.exec_driver_sql(driver_sql(statement), rows)
