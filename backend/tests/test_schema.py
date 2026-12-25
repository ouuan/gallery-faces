import sqlite3
import zlib
from contextlib import closing

from alembic import command
from sqlalchemy import select

from app import duplicate_vision
from app.database import engine
from app.migrate import GROUP_INDEXES, import_sqlite, unpack_words
from app.migration_config import config
from app.schema import Base, DownloadAccount, GameBoard, PublisherRule
from postgres_fixture import postgres_schema


def test_upgraded_schema_matches_models():
    with postgres_schema(), engine().begin() as connection:
        command.check(config(connection))


def test_monitor_replacement_index():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0019')
        sql = connection.exec_driver_sql
        sql("""INSERT INTO tasks(kind, status, payload) VALUES
               ('monitor', 'running', '{"monitor_id":1, "mode":"backfill"}')""")
        command.upgrade(cfg, 'head')
        assert sql("SELECT subtype,status FROM tasks").one() == ('monitor_backfill', 'running')
        submit = """INSERT INTO tasks(kind, payload) VALUES ('monitor','{"monitor_id":1}')
                    ON CONFLICT DO NOTHING RETURNING id"""
        assert sql(submit).first() is None
        sql("UPDATE tasks SET cancel_requested=true WHERE status='running'")
        assert sql(submit).first() is not None
        assert sql(submit).first() is None
        command.downgrade(cfg, '0019')
        assert sql("SELECT subtype,status FROM tasks ORDER BY id").all() == [
            ('monitor_backfill', 'cancelled'), ('monitor', 'queued')]


def test_people_order_upgrade_and_deletion():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0017')
        sql = connection.exec_driver_sql
        sql("INSERT INTO groups(id,name) VALUES (7,'B'), (2,'A')")
        sql("INSERT INTO people(id,name) VALUES (5,'Y'), (1,'X')")
        sql("INSERT INTO person_groups(person_id,group_id) VALUES (5,2),(1,2),(5,7)")
        command.upgrade(cfg, 'head')
        assert sql('SELECT id FROM groups ORDER BY display_order').scalars().all() == [2,7]
        members = 'SELECT group_id,person_id FROM person_groups ORDER BY group_id,display_order'
        assert sql(members).all() == [(2,1),(2,5),(7,5)]
        sql('DELETE FROM people WHERE id=1')
        assert sql(members).all() == [(2,5),(7,5)]
        sql('DELETE FROM groups WHERE id=2')
        sql("INSERT INTO groups(name) VALUES ('C')")
        assert sql('SELECT name FROM groups ORDER BY display_order').scalars().all() == ['B','C']


def test_compact_image_upgrade_and_downgrade():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0014')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,group_id,width,height,sha256,filename,original_filename,
                   display_mode,image_sha256,thumbnail_sha256)
               SELECT id,1,10,10,digest,digest||'.jpg',digest||ext,mode,display,repeat('f',64)
               FROM (VALUES (1,repeat('a',64),'.jpeg','original',repeat('a',64)),
                            (2,repeat('b',64),'.webp','frame',repeat('c',64)),
                            (3,repeat('d',64),NULL,'legacy',NULL)) v(id,digest,ext,mode,display)""")
        sql('UPDATE images SET hidden=true WHERE id=3')
        sql("""INSERT INTO pending_file_deletions(path,sha256,filename)
               SELECT 'images/'||filename,sha256,filename FROM images WHERE id=3""")
        projection = 'SELECT sha256,filename,original_filename,image_sha256,thumbnail_sha256,hidden FROM images ORDER BY id'
        before = sql(projection).all()
        command.upgrade(cfg, 'head')
        assert sql("""SELECT octet_length(sha256),original_extension,display_sha256,hidden,
                             trashed_at IS NOT NULL FROM images ORDER BY id""").all() == [
            (32, '.jpeg', None, False, False), (32, '.webp', bytes.fromhex('c' * 64), False, False),
            (32, None, None, True, True)]
        assert sql('SELECT image_id FROM pending_restore_checks').all() == [(3,)]
        assert sql("SELECT filename,original_filename FROM images ORDER BY id").all() == [row[1:3] for row in before]
        assert sql("SELECT encode(image_sha256,'hex') FROM images ORDER BY id").scalars().all() == [row[3] for row in before]
        command.downgrade(cfg, '0014')
        assert sql(projection).all() == before
        assert sql('SELECT filename FROM pending_file_deletions').scalar_one() == before[2].filename


def test_sparse_check_upgrade_preserves_reviews_and_recheck_progress():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0004')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) SELECT i FROM generate_series(1,10) i')
        sql("""INSERT INTO images(id,sha256,filename,width,height,group_id,phash)
               SELECT i,lpad(i::text,64,'0'),lpad(i::text,64,'0') || '.jpg',100,100,i,hash FROM unnest(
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
        assert sql('SELECT b,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [
            (2,False),(3,False),(4,True),(6,False),(8,True),(9,True),(10,True)]


def test_visual_words_upgrade_and_downgrade():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0005')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,sha256,filename,width,height,group_id)
               VALUES (1,repeat('a',64),repeat('a',64)||'.jpg',1,1,1),(2,repeat('b',64),repeat('b',64)||'.jpg',1,1,1)""")
        sql("""INSERT INTO duplicate_word_lists(image_id,words,packed)
               VALUES (1,ARRAY[0,3145727],'unused'),(2,'{}','unused')""")
        command.upgrade(cfg, 'head')
        assert sql("SELECT image_id FROM duplicate_word_lists WHERE words @> ARRAY[3145727]").scalar_one() == 1
        command.downgrade(cfg, '0005')
        assert [unpack_words(row.packed) for row in sql('SELECT packed FROM duplicate_word_lists ORDER BY image_id')] == [[0,3145727], []]


def test_document_frequency_migration_and_updates():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0023')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,sha256,width,height,group_id)
               SELECT i,sha256(convert_to(i::text,'UTF8')),10,10,1 FROM generate_series(1,3) i""")
        sql("INSERT INTO duplicate_word_lists VALUES (1,'{0,0,2}'),(2,'{0,3}'),(3,'{}')")
        command.upgrade(cfg, 'head')
        def frequencies():
            return sql("SELECT word,frequency FROM duplicate_word_frequencies ORDER BY word").all()
        assert frequencies() == [(0, 2), (2, 1), (3, 1)]
        sql("INSERT INTO duplicate_word_lists VALUES (1,'{0,3,3}') ON CONFLICT (image_id) DO UPDATE SET words=excluded.words")
        assert frequencies() == [(0, 2), (3, 2)]
        with connection.begin_nested() as savepoint:
            sql("UPDATE duplicate_word_lists SET words='{4}'")
            assert frequencies() == [(4, 3)]
            savepoint.rollback()
        assert frequencies() == [(0, 2), (3, 2)]
        sql("DELETE FROM images WHERE id=1")
        assert frequencies() == [(0, 1), (3, 1)]
        sql("TRUNCATE duplicate_word_lists")
        assert frequencies() == []


def test_filter_upgrade_rechecks_old_evidence():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0006')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,sha256,filename,width,height,group_id,hidden)
               SELECT i,i::text,'file',100,100,1,i=8 FROM generate_series(1,8) i""")
        sql("""INSERT INTO duplicate_checks(a,b,version,kind,tags,outcome)
               SELECT 1,i,2,'uncertain',ARRAY['uncertain','edge','overlay'],'excluded'
               FROM generate_series(2,8) i""")
        sql("""INSERT INTO duplicate_decisions(a,b,decision)
               VALUES (1,3,'pending'),(1,4,'separate'),(1,5,'merge'),(1,6,'auto')""")
        sql("INSERT INTO duplicate_rechecks(a,b,version,retry_at) VALUES (1,7,2,'2030-01-01 UTC')")
        command.upgrade(cfg, '0007')
        assert sql('SELECT b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [
            (2, 3, False), (3, 3, False), (7, 3, True)]

        sql("UPDATE duplicate_checks SET kind='no_geometry' WHERE b IN (2,4,5,6,8)")
        sql("DELETE FROM duplicate_rechecks WHERE b=2")
        command.upgrade(cfg, '0008')
        assert sql('SELECT b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [
            (2, 4, False), (3, 4, False), (7, 4, True)]
        sql("UPDATE duplicate_checks SET kind='different' WHERE b=2")
        command.upgrade(cfg, '0009')
        assert sql('SELECT b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [
            (2, 5, False), (3, 5, False), (7, 5, True)]

        sql("DELETE FROM duplicate_rechecks WHERE b=2")
        sql("UPDATE duplicate_checks SET kind='burst' WHERE b IN (2,4,5,6,8)")
        command.upgrade(cfg, '0010')
        assert sql('SELECT b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY b').all() == [
            (2, 6, False), (3, 6, False), (7, 6, True)]


def test_registration_recheck_upgrade():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0021')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,sha256,width,height,group_id)
               SELECT i,sha256(convert_to(i::text,'UTF8')),100,100,1 FROM generate_series(1,13) i""")
        sql('UPDATE images SET trashed_at=now() WHERE id=11')
        sql("""INSERT INTO duplicate_checks(a,b,version,tags,ssim,outcome) VALUES
               (1,2,11,'{no_geometry}',.8,'pending'), (1,3,11,'{distinct}',.1,'excluded'),
               (1,4,10,'{distinct}',NULL,'withdrawn'), (1,5,11,'{no_geometry}',.2,'pending'),
               (1,6,11,'{distinct}',.3,'excluded'), (1,7,11,'{no_geometry}',.7,'pending'),
               (1,8,11,'{distinct}',.2,'excluded'), (1,9,11,'{distinct}',.2,'excluded'),
               (1,10,11,'{no_geometry}',.4,'pending'), (1,11,11,'{distinct}',.2,'excluded'),
               (1,12,12,'{distinct}',.2,'excluded'), (1,13,11,'{burst}',.3,'excluded')""")
        sql("""INSERT INTO duplicate_decisions(a,b,decision) VALUES
               (1,2,'pending'), (1,8,'merge'), (1,9,'auto'), (1,10,'separate')""")
        sql("""INSERT INTO duplicate_alignments(a,b,matrix) VALUES
               (1,3,NULL), (1,6,ARRAY[1,0,0,1,0,0]), (1,7,ARRAY[1,0,0,1,0,0])""")
        sql("INSERT INTO duplicate_rechecks(a,b,version,retry_at) VALUES (1,5,11,'2030-01-01 UTC'), (2,3,11,NULL)")
        command.upgrade(cfg, '0022')
        assert sql('SELECT a,b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY a,b').all() == [
            (1,2,12,False), (1,3,12,False), (1,4,12,False), (1,5,12,True), (2,3,12,False)]


def test_distinct_threshold_recheck_upgrade():
    with postgres_schema(), engine().begin() as connection:
        cfg = config(connection)
        command.downgrade(cfg, '0022')
        sql = connection.exec_driver_sql
        sql('INSERT INTO duplicate_groups(id) VALUES (1)')
        sql("""INSERT INTO images(id,sha256,width,height,group_id)
               SELECT i,sha256(convert_to(i::text,'UTF8')),100,100,1 FROM generate_series(1,14) i""")
        sql('UPDATE images SET trashed_at=now() WHERE id=11')
        sql("""INSERT INTO duplicate_checks(a,b,version,tags,ssim,outcome) VALUES
               (1,2,12,'{no_geometry}',.5,'pending'), (1,3,12,'{no_geometry}',.699,'pending'),
               (1,4,12,'{no_geometry}',NULL,'pending'), (1,5,12,'{distinct}',.1,'excluded'),
               (1,6,12,'{no_geometry}',.499,'pending'), (1,7,12,'{no_geometry}',.7,'pending'),
               (1,8,12,'{distinct}',.1,'excluded'), (1,9,12,'{distinct}',.1,'excluded'),
               (1,10,12,'{no_geometry}',.6,'pending'), (1,11,12,'{distinct}',.1,'excluded'),
               (1,12,13,'{distinct}',.1,'excluded'), (1,13,12,'{burst}',.6,'excluded'),
               (1,14,12,'{distinct,crop}',.1,'excluded')""")
        sql("""INSERT INTO duplicate_decisions(a,b,decision) VALUES
               (1,2,'pending'), (1,8,'merge'), (1,9,'auto'), (1,10,'separate')""")
        sql("""INSERT INTO duplicate_alignments(a,b,matrix) VALUES
               (1,5,NULL), (1,14,ARRAY[1,0,0,1,0,0])""")
        sql("INSERT INTO duplicate_rechecks(a,b,version,retry_at) VALUES (2,3,12,'2030-01-01 UTC')")
        command.upgrade(cfg, '0023')
        command.downgrade(cfg, '0022')
        command.upgrade(cfg, '0023')
        assert sql('SELECT a,b,version,retry_at IS NOT NULL FROM duplicate_rechecks ORDER BY a,b').all() == [
            (1,2,13,False), (1,3,13,False), (1,4,13,False), (1,5,13,False), (2,3,13,True)]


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
        source.executescript("""
            CREATE TABLE duplicate_groups(id);
            INSERT INTO duplicate_groups VALUES (1);
            CREATE TABLE images(id,sha256,filename,width,height,group_id);
            INSERT INTO images VALUES (1,printf('%064x',1),printf('%064x.jpg',1),1,1,1);
            INSERT INTO images VALUES (2,printf('%064x',2),printf('%064x.jpg',2),1,1,1), (3,printf('%064x',3),printf('%064x.jpg',3),1,1,1);
            CREATE TABLE duplicate_checks(a,b,version,kind,outcome);
            INSERT INTO duplicate_checks VALUES (1,2,1,'whole','pending'), (1,3,1,'different','excluded');
            CREATE TABLE duplicate_word_lists(image_id,packed);
            CREATE TABLE groups(id,name);
            INSERT INTO groups VALUES (8,'Second'),(4,'First');
            CREATE TABLE people(id,name);
            INSERT INTO people VALUES (6,'X'),(2,'Y');
            CREATE TABLE person_groups(person_id,group_id);
            INSERT INTO person_groups VALUES (6,4),(2,4),(6,8);
        """)
        source.execute('INSERT INTO duplicate_word_lists VALUES (1,?)', (zlib.compress(bytes([1,2,0,0,0,0,0,0])),))
        populated = {'duplicate_groups', 'images', 'duplicate_checks', 'duplicate_word_lists', 'private_config', 'download_accounts', 'publisher_rules', 'game_boards'}
        for table in Base.metadata.sorted_tables:
            if table.name not in GROUP_INDEXES | populated | {'groups','people','person_groups'}:
                source.execute(f'CREATE TABLE "{table.name}" ("{table.columns[0].name}")')
        import_sqlite(source, destination)
        assert destination.exec_driver_sql('SELECT id FROM groups ORDER BY display_order').scalars().all() == [4,8]
        assert destination.exec_driver_sql('SELECT person_id FROM person_groups ORDER BY group_id,display_order').scalars().all() == [2,6,6]
        assert destination.exec_driver_sql('SELECT words FROM duplicate_word_lists').scalar_one() == [1,3]
        assert destination.exec_driver_sql('SELECT word,frequency FROM duplicate_word_frequencies ORDER BY word').all() == [(1,1),(3,1)]
        assert destination.exec_driver_sql('SELECT b,tags FROM duplicate_checks').all() == [(2, ['whole'])]
        assert destination.exec_driver_sql('SELECT b,version FROM duplicate_rechecks ORDER BY b').all() == [
            (2, duplicate_vision.VERSION), (3, duplicate_vision.VERSION)]
        assert destination.scalar(select(PublisherRule.blocked)) == ['posts']
        assert destination.scalar(select(GameBoard.settings)) == {'rounds': 5}
        assert destination.scalar(select(DownloadAccount.test_result.is_(None)))
