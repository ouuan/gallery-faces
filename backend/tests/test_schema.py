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


def test_sparse_check_upgrade_preserves_reviews_and_recheck_progress():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0004')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) SELECT i FROM generate_series(1,10) i')
        sql("""INSERT INTO images(id,sha256,filename,width,height,group_id,phash)
               SELECT i,i::text,'file',100,100,i,hash FROM unnest(
                   ARRAY['0','3ff','7ff',NULL,'ffff','ffff','7ff','7ff','3ff',NULL]) WITH ORDINALITY AS h(hash,i)""")
        sql("""INSERT INTO duplicate_checks(a,b,version,kind,tags,outcome)
               SELECT 1,i,2,'distinct',ARRAY['distinct'],outcome FROM
               (VALUES (2,'excluded'),(3,'withdrawn'),(4,'excluded'),(5,'excluded'),(6,'pending')) v(i,outcome)""")
        sql("INSERT INTO duplicate_decisions(a,b,decision) VALUES(1,5,'separate')")
        sql("""INSERT INTO duplicate_rechecks(a,b,version,done,retry_at)
               VALUES(1,2,2,true,NULL),(1,3,2,false,NULL),(1,4,2,false,'2030-01-01 UTC')""")
        sql("""INSERT INTO duplicate_checks(a,b,version,kind,tags,outcome)
               SELECT 1,i,1,'no_geometry',ARRAY['no_geometry'],'excluded' FROM generate_series(7,10) i""")
        sql("INSERT INTO duplicate_decisions(a,b,decision) VALUES (1,8,'pending')")
        sql("""INSERT INTO duplicate_rechecks(a,b,version,done,retry_at)
               SELECT 1,i,2,false,'2030-01-01 UTC' FROM generate_series(7,10) i""")
        command.upgrade(cfg, 'head')
        assert sql('SELECT b FROM duplicate_checks ORDER BY b').scalars().all() == [2,5,6,8,9]
        assert sql('SELECT version,completed FROM duplicate_recheck_progress').all() == [(2,1)]
        assert sql('SELECT b,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [(3,False),(4,True),(8,True),(9,True),(10,True)]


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
