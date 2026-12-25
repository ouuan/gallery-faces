"""Upgrade the Gallery Faces PostgreSQL schema."""

import argparse

from alembic import command
from sqlalchemy import func, select

from .database import SCHEMA_LOCK, engine
from .migration_config import config


def upgrade():
    with engine().begin() as connection:
        connection.execute(select(func.pg_advisory_xact_lock(SCHEMA_LOCK)))
        command.upgrade(config(connection), 'head')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['upgrade'], help='Apply PostgreSQL schema revisions')
    parser.parse_args()
    upgrade()


if __name__ == '__main__':
    main()
