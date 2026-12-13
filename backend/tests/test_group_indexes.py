from postgres_fixture import fixture_sql
import pytest

from app import db, group_index, list_queries
from test_workflows import client, image


def contents(conn):
    return {table: [tuple(row) for row in fixture_sql(conn, f'SELECT * FROM {table} ORDER BY 1,2')]
            for scope in group_index.SCOPES for table in
            (f'{scope}_groups', f'{scope}_group_people', f'{scope}_group_posts')}


def assert_matches_rebuild():
    with db.connect(True) as conn:
        before = contents(conn)
        fixture_sql(conn, 'INSERT INTO dirty_groups SELECT id FROM duplicate_groups')
        group_index.refresh(conn)
        assert contents(conn) == before
        assert not fixture_sql(conn, 'SELECT 1 FROM dirty_groups').fetchone()


def test_incremental_indexes_follow_members_sources_faces_and_feedback(client):
    with db.connect(True) as conn:
        first = image(conn)
        second = image(conn)
        third = image(conn, group=first)
        fixture_sql(conn, "INSERT INTO people VALUES(1,'one',NULL)")
        fixture_sql(conn, 'UPDATE faces SET person_id=1,locked=true')
        fixture_sql(conn, 'UPDATE images SET file_size=100 WHERE id=%s', (third,))
        fixture_sql(conn, 'UPDATE posts SET url=NULL WHERE id=%s', (third,))
        fixture_sql(conn, "INSERT INTO feedback(image_id,content) VALUES(%s,'check')", (first,))
    assert_matches_rebuild()
    with db.connect() as conn:
        assert tuple(fixture_sql(conn, 'SELECT representative,first_post FROM public_groups WHERE group_id=%s', (first,)).fetchone()) == (first, first)
        assert tuple(fixture_sql(conn, 'SELECT representative,incomplete,feedback FROM review_groups WHERE group_id=%s', (first,)).fetchone()) == (third, 1, 1)
    for sql, args in (
        ('UPDATE images SET group_id=%s WHERE id=%s', (second, third)),
        ('UPDATE sources SET image_id=%s WHERE post_id=%s', (third, first)),
        ('UPDATE faces SET image_id=%s,ignored=true WHERE image_id=%s', (first, third)),
        ("UPDATE feedback SET image_id=%s,status='resolved'", (second,)),
        ("UPDATE posts SET url='https://x.com/a/status/1',published_at='2000-01-01' WHERE id=%s", (third,)),
        ('DELETE FROM people WHERE id=1', ()),
        ('UPDATE images SET group_id=%s WHERE id=%s', (first, third)),
        ('UPDATE images SET trashed_at=now()', ()),
        ('UPDATE images SET trashed_at=NULL', ()),
        ('DELETE FROM sources WHERE image_id=%s', (third,)),
    ):
        with db.connect(True) as conn:
            fixture_sql(conn, sql, args)
        assert_matches_rebuild()


def test_people_photo_counts_match_public_gallery_groups(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(1,'one'),(2,'two')")
        first = image(conn)
        image(conn, group=first)
        image(conn)
        image(conn, author=None)
        fixture_sql(conn, 'UPDATE faces SET person_id=1')
        fixture_sql(conn, "INSERT INTO faces(image_id,box,person_id) VALUES(%s,ARRAY[]::double precision[],1)", (first,))
    people = client.get('/api/v1/people').json()
    for person, expected in zip(people, [2, 0], strict=True):
        gallery = client.get('/api/v1/gallery', params={'people': person['id']}).json()
        assert person['photo_group_count'] == gallery['total'] == expected


def test_refresh_is_atomic_for_readers_and_savepoints(client, monkeypatch):
    with db.connect(True) as conn:
        first = image(conn)
        second = image(conn)
    with db.connect(snapshot=True) as reader:
        assert len(contents(reader)['public_groups']) == 2
        with db.connect(True) as writer:
            fixture_sql(writer, 'SAVEPOINT edit')
            fixture_sql(writer, 'UPDATE images SET trashed_at=now() WHERE id=%s', (second,))
            fixture_sql(writer, 'ROLLBACK TO edit')
            fixture_sql(writer, 'UPDATE images SET trashed_at=now() WHERE id=%s', (first,))
            assert [row[0] for row in fixture_sql(writer, 'SELECT * FROM dirty_groups')] == [first]
        assert len(contents(reader)['public_groups']) == 2
    with db.connect() as conn:
        assert [row[0] for row in fixture_sql(conn, 'SELECT group_id FROM public_groups')] == [second]

    def fail_after_refresh(conn):
        refresh(conn)
        raise RuntimeError('failure before commit')

    refresh = group_index.refresh
    with monkeypatch.context() as patch:
        patch.setattr(group_index, 'refresh', fail_after_refresh)
        with pytest.raises(RuntimeError, match='before commit'), db.connect(True) as conn:
            fixture_sql(conn, 'UPDATE images SET trashed_at=NULL WHERE id=%s', (first,))
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT hidden FROM images WHERE id=%s', (first,)).fetchone()[0] == 1
    assert_matches_rebuild()


def test_repeated_person_filter_uses_current_review_index(client):
    with db.connect(True) as conn:
        first = image(conn)
        pending = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('one') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s', (person,))
        fixture_sql(conn, "INSERT INTO faces(image_id,box,person_id) VALUES(%s,ARRAY[]::double precision[],%s)", (first, person))
        fixture_sql(conn, 'UPDATE faces SET locked=true')
        fixture_sql(conn, "INSERT INTO faces(image_id,box,person_id) VALUES(%s,ARRAY[]::double precision[],%s)", (pending, person))
    assert [row['id'] for row in client.get('/api/v1/admin/images?state=repeated_person').json()] == [pending]
    assert [row['id'] for row in client.get('/api/v1/admin/images').json()] == [pending]


def test_game_ineligible_filter_uses_current_review_index(client):
    with db.connect(True) as conn:
        target = image(conn)
        fixture_sql(conn, "INSERT INTO people(name) VALUES('one')")
        fixture_sql(conn, 'UPDATE faces SET person_id=1,locked=true')
    assert [row['id'] for row in client.get('/api/v1/admin/images?state=game_ineligible').json()] == [target]
    assert client.get('/api/v1/admin/images').json() == []


def test_post_candidate_boundary_with_aliases_and_cursors(client, monkeypatch):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(name) VALUES('one')")
        for _ in range(512):
            image(conn)
        fixture_sql(conn, 'UPDATE faces SET person_id=1')
        fixture_sql(conn, "UPDATE posts SET url=(SELECT url FROM posts WHERE id=1) WHERE id=512")
    for size in (512, 513):
        if size == 513:
            with db.connect(True) as conn:
                last = image(conn)
                fixture_sql(conn, 'UPDATE faces SET person_id=1 WHERE image_id=%s', (last,))
        for filters in ({'people': '1', 'match': 'exact'}, {'publishers': 'x:ALICE'}):
            params = dict(**filters, limit=40, sort='newest')
            for _ in range(2):
                actual = client.get('/api/v1/posts', params=params).json()
                with monkeypatch.context() as patch:
                    patch.setattr(list_queries, 'SPARSE_LIMIT', 0 if size == 512 else 513)
                    assert client.get('/api/v1/posts', params=params).json() == actual
                assert 512 not in [item['id'] for item in actual['items']]
                params['cursor'] = actual['next_cursor']


def test_bulk_rematch_preserves_running_and_queued_work(client):
    with db.connect(True) as conn:
        first = image(conn)
        second = image(conn, group=first)
        finished = image(conn)
        hidden = image(conn)
        locked = image(conn)
        ignored = image(conn)
        empty = image(conn)
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (hidden,))
        fixture_sql(conn, 'UPDATE faces SET locked=true WHERE image_id=%s', (locked,))
        fixture_sql(conn, 'UPDATE faces SET ignored=true WHERE image_id=%s', (ignored,))
        fixture_sql(conn, "UPDATE faces SET embedding=decode('','hex') WHERE image_id=%s", (empty,))
        fixture_sql(conn, "INSERT INTO faces(image_id,box,embedding) VALUES(%s,ARRAY[]::double precision[],decode('01','hex'))", (first,))
        for target, status in [(first, 'running'), (second, 'queued'), (finished, 'done')]:
            fixture_sql(conn, "INSERT INTO tasks(kind,image_id,status,queue_rank_at,done,processed_version) VALUES('rematch',%s,%s,42,3,10)", (target, status))
        columns = 'id,image_id,status,queue_rank_at,done,processed_version'
        existing = [tuple(row) for row in fixture_sql(conn, f'SELECT {columns} FROM tasks ORDER BY id')]
        db.schedule_rematch(conn)
        db.schedule_rematch(conn)
        assert [tuple(row) for row in fixture_sql(conn, f'SELECT {columns} FROM tasks ORDER BY id LIMIT 3')] == existing
        active = list(fixture_sql(conn, "SELECT image_id,target_version FROM tasks WHERE status IN ('running','queued') ORDER BY image_id"))
        assert [tuple(row) for row in active] == [(first, 2), (second, 2), (finished, 2)]
