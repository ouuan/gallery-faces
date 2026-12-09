import sqlite3
from contextlib import closing

from alembic import command
from sqlalchemy import select

from app.database import engine
from app.migrate import GROUP_INDEXES, import_sqlite
from app.migration_config import config
from app.schema import Base, DownloadAccount, GameBoard, PublisherRule
from postgres_fixture import postgres_schema


def test_upgraded_schema_matches_models():
    with postgres_schema(), engine().begin() as connection:
        command.check(config(connection))


def test_sqlite_import_preserves_json_values():
    with closing(sqlite3.connect(':memory:')) as source, postgres_schema(), engine().begin() as destination:
        source.executescript('''
            CREATE TABLE schema_version(version);
            INSERT INTO schema_version VALUES (26);
            CREATE TABLE private_config(key, value);
            CREATE TABLE download_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, platform, alias, cookies, test_result);
            INSERT INTO download_accounts(platform, alias, cookies, test_result) VALUES ('x', 'test', X'01', NULL);
            CREATE TABLE publisher_rules(platform, username, label, blocked);
            INSERT INTO publisher_rules VALUES ('x', 'example', 'test', '["posts"]');
            CREATE TABLE game_boards(id, game, settings, filters);
            INSERT INTO game_boards VALUES ('one', 'face-game', '{"rounds": 5}', '{}');
        ''')
        populated = {'private_config', 'download_accounts', 'publisher_rules', 'game_boards'}
        for table in Base.metadata.sorted_tables:
            if table.name not in GROUP_INDEXES | populated:
                source.execute(f'CREATE TABLE "{table.name}" ("{table.columns[0].name}")')
        import_sqlite(source, destination)
        assert destination.scalar(select(PublisherRule.blocked)) == ['posts']
        assert destination.scalar(select(GameBoard.settings)) == {'rounds': 5}
        assert destination.scalar(select(DownloadAccount.test_result.is_(None)))
