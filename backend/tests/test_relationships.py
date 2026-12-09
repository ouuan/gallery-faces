from postgres_fixture import fixture_sql
from math import comb

import pytest

import sqlalchemy as sa
from app import schema as model

from app import db
from test_workflows import client, image


def test_relationships_and_gallery_intersections(client):
    with db.connect(True) as conn:
        conn.executemany(sa.insert(model.Person), [{'id': idx, 'name': str(idx)} for idx in range(1, 11)])

        def photo(members, *, post=None, group=None, author='alice'):
            item = image(conn, faces=False, group=group, author=author)
            if post is not None:
                fixture_sql(conn, 'UPDATE sources SET post_id=%s,media_key=%s WHERE image_id=%s', (post, str(item), item))
            for member in members:
                fixture_sql(conn, 'INSERT INTO faces(image_id,box,person_id) VALUES(%s,%s,%s)', (item, [0, 0, 5, 5], member))
            return item

        first = photo([1, 2, 2])
        photo([1, 2], post=first)
        photo([1, 2, 3], post=first)
        photo([4], post=first)
        photo([1, 2], group=first, author='bob')
        photo(range(1, 11))
        photo([])

    path = '/api/v1/gallery/relationships'
    graph = client.get(path).json()
    counts = {node['id']: node['photos'] for node in graph['nodes']}
    edges = {(edge['first'], edge['second']): edge for edge in graph['edges']}
    assert counts == {1: 4, 2: 4, 3: 2, 4: 2, **dict.fromkeys(range(5, 11), 1)}
    assert len(edges) == comb(10, 2)
    assert edges[1, 2] == dict(first=1, second=2, photos=4, duos=2, posts=2, score=pytest.approx(1 + 1 / 45))
    assert edges[1, 3]['score'] == pytest.approx(1 / 3 + 1 / 45)
    assert edges[1, 4]['posts'] == 1
    assert client.get(path, params={'publishers': 'x:bob'}).json()['edges'][0]['photos'] == 1
    assert client.get(path, params={'people': '100'}).json() == {'nodes': [], 'edges': []}
    single = client.get(path, params={'people': '1'}).json()
    assert single['nodes'] == [dict(id=1, name='1', photos=4)]
    assert single['edges'] == []
    for mode in ['any', 'all', 'subset', 'exact']:
        filters = {'people': '1,3', 'match': mode}
        filtered = client.get(path, params=filters).json()
        assert {node['id'] for node in filtered['nodes']} <= {1, 3}
        assert filtered['edges'] == ([edges[1, 3]] if mode in ('any', 'all') else [])
        for exact, field in [(False, 'photos'), (True, 'duos')]:
            params = {**filters, 'required': '1,3', 'required_exact': exact}
            assert client.get('/api/v1/gallery', params=params).json()['total'] == sum(edge[field] for edge in filtered['edges'])
