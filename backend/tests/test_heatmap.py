from zoneinfo import ZoneInfo

from postgres_fixture import fixture_sql, trace
from app import db, list_queries
from test_workflows import client, image


def days(client, **filters):
    response = client.get('/api/v1/gallery/heatmap', params={'timezone': 'Asia/Shanghai', **filters})
    assert response.status_code == 200
    result = response.json()
    assert sum(row['new_photos'] for row in result) == client.get('/api/v1/gallery', params=filters).json()['total']
    assert sum(row['posts'] for row in result) == len(client.get('/api/v1/posts', params=filters).json()['items'])
    return [(row['date'], row['new_photos'], row['posts']) for row in result]


def test_heatmap_matches_gallery_and_posts(client):
    with db.connect(True) as conn:
        first = image(conn, date='2025-12-31T15:59:59Z')
        repost = image(conn, group=first, author='bob', date='2026-01-01T16:00:00Z')
        second = image(conn, date='2025-12-31T16:00:00Z')
        fixture_sql(conn, 'INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,%s)', (second, repost, 'extra'))
        alias = image(conn, group=first, date='2025-12-31T15:59:59Z')
        fixture_sql(conn, "UPDATE posts SET url='https://twitter.com/alias/status/1/photo/1' WHERE id=%s", (alias,))
        image(conn, faces=False)
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(1,'A'),(2,'B')")
        fixture_sql(conn, 'UPDATE faces SET person_id=1')
        fixture_sql(conn, 'UPDATE faces SET person_id=2 WHERE image_id=%s', (second,))

    assert days(client) == [('2025-12-31', 1, 1), ('2026-01-01', 1, 1), ('2026-01-02', 0, 1)]
    assert days(client, publishers='x:bob') == [('2026-01-02', 2, 1)]
    assert days(client, people='1', match='exact') == [('2025-12-31', 1, 1), ('2026-01-02', 0, 1)]
    assert days(client, people='1-2', match='all') == []
    assert days(client, include_no_faces=True)[1] == ('2026-01-01', 2, 2)
    assert days(client, start='2025-12-31T16:00:00Z', end='2026-01-01T16:00:00Z') == [('2026-01-01', 1, 1)]
    assert days(client, start='2025-12-31T16:00:00Z') == [('2026-01-01', 1, 1), ('2026-01-02', 1, 1)]


def test_heatmap_deduplicates_eligible_posts_by_id_before_grouping_days(client):
    with db.connect(True) as conn:
        first = image(conn, date='2026-01-02T00:00:00Z')
        alias = image(conn, group=first, author='bob', date='2025-12-31T00:00:00Z')
        fixture_sql(conn, "UPDATE posts SET url='https://twitter.com/bob/status/1/photo/1' WHERE id=%s", (alias,))
        instagram = image(conn)
        fixture_sql(conn, "UPDATE posts SET platform='instagram',url='https://instagram.com/p/1/' WHERE id=%s", (instagram,))
        a, b = image(conn), image(conn)
        fixture_sql(conn, "UPDATE posts SET url='https://x.com/profile' WHERE id IN (%s,%s)", (a, b))
        fixture_sql(conn, "INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,'extra')", (b, a))

    # The earliest photo source and the lowest eligible post ID are on different days.
    assert days(client) == [('2025-12-31', 1, 0), ('2026-01-01', 3, 3), ('2026-01-02', 0, 1)]
    assert days(client, publishers='x:bob', end='2026-01-01T00:00:00Z') == [('2025-12-31', 1, 1)]


def test_heatmap_keeps_case_sensitive_embed_ids_and_photos_from_other_platforms(client):
    with db.connect(True) as conn:
        for code in ('Abc', 'abc'):
            post = image(conn)
            fixture_sql(conn, "UPDATE posts SET platform='instagram',url=%s WHERE id=%s",
                        (f'https://instagram.com/p/{code}/', post))
        fixture_sql(conn, "UPDATE posts SET platform='other' WHERE id=%s", (image(conn),))
    assert days(client) == [('2026-01-01', 3, 2)]


def test_heatmap_people_modes_and_single_query(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(1,'A'),(2,'B'),(3,'C')")
        for members in [(1,), (1, 2), (1, 2, 3), (3,)]:
            photo = image(conn, faces=False)
            for person in members:
                fixture_sql(conn, 'INSERT INTO faces(image_id,person_id,box) VALUES(%s,%s,ARRAY[1,2,3,4])', (photo, person))

    for mode, count in [('any', 3), ('all', 2), ('exact', 1), ('subset', 2)]:
        assert days(client, people='1-2', match=mode) == [('2026-01-01', count, count)]
    with db.connect(snapshot=True) as conn:
        statements = []
        trace(conn, statements)
        source = list_queries.SourceFilter([('x', 'alice')], None, None)
        result = list_queries.heatmap_days(conn, [1, 2], 'subset', source, False, ZoneInfo('UTC'))
        assert result == [dict(date='2026-01-01', new_photos=2, posts=2)]
        assert len(statements) == 1


def test_heatmap_dst_and_validation(client):
    with db.connect(True) as conn:
        for instant in ['2026-03-08T04:59:59Z', '2026-03-08T05:00:00Z', '2026-03-09T03:59:59Z', '2026-03-09T04:00:00Z']:
            image(conn, date=instant)
    path = '/api/v1/gallery/heatmap'
    result = client.get(path, params={'timezone': 'America/New_York'}).json()
    assert [(day['date'], day['posts']) for day in result] == [('2026-03-07', 1), ('2026-03-08', 2), ('2026-03-09', 1)]
    assert client.get(path, params={'timezone': 'not/a-zone'}).status_code == 400
    assert client.get(path, params={'timezone': 'UTC', 'start': '2020-01-01'}).status_code == 400
