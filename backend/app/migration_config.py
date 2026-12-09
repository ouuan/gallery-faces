from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory


def config(connection):
    settings = Config()
    settings.set_main_option('script_location', str(Path(__file__).with_name('migrations')))
    settings.attributes['connection'] = connection
    return settings


def check_schema(connection):
    current = set(MigrationContext.configure(connection).get_current_heads())
    expected = set(ScriptDirectory.from_config(config(connection)).get_heads())
    if current != expected:
        raise RuntimeError('PostgreSQL schema is not up to date. Run python -m app.migrate upgrade before starting the application.')
