from postgres_fixture import fixture_sql
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from io import BytesIO

from fastapi import HTTPException
import pytest
from PIL import Image

from app import db, main, photo_draw
from test_workflows import client, image


DAILY = '/api/v1/gallery/daily'
RANDOM = '/api/v1/gallery/random'


def photo(conn, **kwargs):
    identifier = image(conn, **kwargs)
    name = f'{identifier:064x}.jpg'
    Image.new('RGB', (100, 100), (identifier, 60, 90)).save(db.DATA / 'images' / name)
    return identifier


def relations(content):
    output = subprocess.check_output(['exiftool', '-json', '-struct', '-XMP-dc:Relation', '-'], input=content)
    return json.loads(output)[0]['Relation']


def detail_url(group):
    return f'http://testserver/?photo={group}'


@pytest.mark.parametrize('extension,mime', [('jpg', 'jpeg'), ('png', 'png'), ('webp', 'webp'), ('avif', 'avif')])
def test_direct_links_preserve_existing_relations(client, extension, mime):
    with db.connect(True) as conn:
        fixture_sql(conn, 'INSERT INTO duplicate_groups DEFAULT VALUES')
        identifier = photo(conn)
        group, = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (identifier,)).fetchone()
        filename = f'{identifier:064x}.{extension}'
        fixture_sql(conn, "UPDATE images SET display_mode='original', original_extension=%s WHERE id=%s", ('.' + extension, identifier))
    assert group != identifier
    path = db.DATA / 'originals' / filename
    Image.new('RGB', (100, 100), 'blue').save(path)
    url = detail_url(group)
    subprocess.run(['exiftool', '-overwrite_original', '-XMP-dc:Relation=https://example.org/source',
                    f'-XMP-dc:Relation+={url}', str(path)], check=True)
    original = path.read_bytes()
    for endpoint in (DAILY, RANDOM):
        for query in ('', '?width=50'):
            response = client.get(endpoint + '/image' + query)
            assert response.status_code == 200
            assert response.headers['content-type'] == 'image/' + ('jpeg' if query else mime)
            assert sorted(relations(response.content)) == sorted(['https://example.org/source', url])
            with Image.open(BytesIO(response.content)) as result:
                result.load()
                assert result.size == ((50, 50) if query else (100, 100))
    assert path.read_bytes() == original


def test_sized_draws_crop_selected_visible_faces_and_keep_daily_identity(client):
    with db.connect(True) as conn:
        identifier = photo(conn)
        filename = f'{identifier:064x}.png'
        fixture_sql(conn, "UPDATE images SET width=100, height=40, display_mode='original', original_extension='.png'")
        fixture_sql(conn, "INSERT INTO people(name) VALUES ('Alice'), ('Bob')")
        fixture_sql(conn, 'UPDATE faces SET person_id=1, box=ARRAY[75,10,10,10]')
        fixture_sql(conn, 'INSERT INTO faces(image_id,person_id,box,ignored) VALUES (%s,2,ARRAY[5,10,20,20],false), (%s,1,ARRAY[5,5,30,30],true)', (identifier, identifier))
    source = Image.new('RGBA', (100, 40), (200, 0, 0, 255))
    source.paste((0, 100, 200, 128), (50, 0, 100, 40))
    path = db.DATA / 'originals' / filename
    source.save(path)
    for endpoint in (DAILY, RANDOM):
        link = endpoint + '/image'
        for person, expected in [('1', (0, 100, 200, 128)), ('2', (200, 0, 0, 255))]:
            response = client.get(link, params=dict(people=person, width=10000, height=10000))
            assert response.headers['cache-control'] == 'no-store'
            assert response.headers['content-type'] == 'image/png'
            with Image.open(BytesIO(response.content)) as cropped:
                assert cropped.size == (40, 40) and cropped.getpixel((20, 20)) == expected
        for query, size in [({'width': 50}, (50, 20)), ({'height': 1}, (3, 1)), ({'width': 12, 'height': 8}, (12, 8))]:
            response = client.get(link, params={'people': '1', **query})
            assert Image.open(BytesIO(response.content)).size == size
        unchanged_size = client.get(link, params=dict(people='1', width=10000))
        assert relations(unchanged_size.content) == [detail_url(identifier)]
        assert Image.open(BytesIO(unchanged_size.content)).size == source.size
        assert client.get(endpoint, params=dict(people='1', width=1, height=1)).json()['group_id'] == identifier
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM daily_picks').fetchone()[0] == 2


def test_invalid_image_dimensions_rejected_before_drawing(client):
    for endpoint in (DAILY, RANDOM):
        for key in ('width', 'height'):
            for value in ('0', '10001', '1.5', 'invalid'):
                assert client.get(endpoint + '/image', params={key: value}).status_code == 422


def test_sized_draw_uses_available_thumbnail_and_scales_face_coordinates(client):
    with db.connect(True) as conn:
        identifier = photo(conn)
        fixture_sql(conn, 'UPDATE images SET width=1000, height=400, original_lost=true')
        fixture_sql(conn, 'UPDATE faces SET box=ARRAY[820,120,50,50]')
    name = f'{identifier:064x}.jpg'
    (db.DATA / 'images' / name).unlink()
    thumbnail = Image.new('RGB', (100, 40), 'red')
    thumbnail.paste('blue', (55, 0, 100, 40))
    thumbnail.save(db.DATA / 'thumbs' / name)
    response = client.get(DAILY + '/image?width=100&height=100')
    assert response.status_code == 200
    assert relations(response.content) == [detail_url(identifier)]
    with Image.open(BytesIO(response.content)) as cropped:
        assert cropped.size == (40, 40) and cropped.getpixel((20, 20))[2] > 240


def test_rotation_persistence_and_bytes(client, monkeypatch):
    day = '2026-11-01'
    monkeypatch.setattr(photo_draw, 'local_day', lambda: date.fromisoformat(day))
    assert client.get(DAILY).status_code == 404
    with db.connect(True) as conn:
        first = photo(conn)
    for day in ('2026-11-01', '2026-11-03'):
        picked = client.get(DAILY).json()
        assert picked['date'] == day and picked['group_id'] == first
    with db.connect(True) as conn:
        other = photo(conn)
    db.init()
    after_restart = client.get(DAILY).json()
    assert (after_restart['date'], after_restart['group_id']) == (day, first)
    for day, expected in [('2026-11-08', other), ('2026-11-09', first)]:
        direct = client.get(DAILY + '/image', follow_redirects=False)
        meta = client.get(DAILY)
        assert direct.status_code == meta.status_code == 200
        assert direct.headers['content-type'] == 'image/jpeg'
        assert direct.headers['cache-control'] == meta.headers['cache-control'] == 'no-store'
        assert relations(direct.content) == [detail_url(expected)]
        assert client.get(meta.json()['image_url']).content == (db.DATA / 'images' / f'{expected:064x}.jpg').read_bytes()
        assert meta.json()['group_id'] == expected


def test_random_draws_again_for_page_and_image_without_changing_daily(client, monkeypatch):
    with db.connect(True) as conn:
        first = photo(conn)
    assert client.get(DAILY).json()['group_id'] == first
    with db.connect(True) as conn:
        second = photo(conn)

    picks = iter([second, first, second])
    monkeypatch.setattr(photo_draw, 'draw', lambda filters, last: [(group, group) for group in [next(picks)]])
    for expected in (second, first):
        response = client.get(RANDOM)
        assert response.json()['group_id'] == expected
        assert response.headers['cache-control'] == 'no-store'
    direct = client.get(RANDOM + '/image')
    assert relations(direct.content) == [detail_url(second)]
    assert direct.headers['cache-control'] == 'no-store'
    assert client.get(DAILY).json()['group_id'] == first


def test_random_redraw_prefers_another_matching_photo(client):
    with db.connect(True) as conn:
        first = photo(conn)
        photo(conn, faces=False)
    params = {'previous': first}
    assert client.get(RANDOM, params=params).json()['group_id'] == first
    with db.connect(True) as conn:
        second = photo(conn)
    assert client.get(RANDOM, params=params).json()['group_id'] == second


def test_filter_identity_and_gallery_eligibility(client):
    with db.connect(True) as conn:
        group = photo(conn)
        photo(conn, group=group, author='Bob')
        photo(conn, faces=False)
        fixture_sql(conn, "INSERT INTO people(name) VALUES('Alice')")
        fixture_sql(conn, 'UPDATE faces SET person_id=1')
    base = dict(people='1', publishers='x:Bob,x:Alice', start='2026-01-01T00:00:00Z')
    equivalent = dict(people='1,1', publishers='x:ALICE,x:bob,x:bob', match='all', include_no_faces='true',
                      sort='oldest', start='2026-01-01T08:00:00+08:00')
    for params in (base, equivalent):
        assert client.get(DAILY, params=params).json()['group_id'] == group
        assert client.get(RANDOM, params=params).json()['group_id'] == group
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM daily_picks').fetchone()[0] == 1
    assert client.get(DAILY, params={'publishers': 'x:bob'}).json()['group_id'] == group
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM daily_picks').fetchone()[0] == 2
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE faces SET person_id=NULL')
    assert client.get(DAILY, params=base).status_code == 404
    assert client.get(RANDOM, params=base).status_code == 404
    assert client.get(DAILY, params={'people': '-1'}).status_code == 400


def test_unavailable_and_missing_media(client, monkeypatch):
    with db.connect(True) as conn:
        first = photo(conn)
    assert client.get(DAILY).json()['group_id'] == first
    with db.connect(True) as conn:
        second = photo(conn)
    def unavailable(*args):
        raise HTTPException(503, 'recovering')
    with monkeypatch.context() as patch:
        patch.setattr(main, 'pin_public', unavailable)
        assert client.get(DAILY + '/image').status_code == 503
    assert client.get(DAILY).json()['group_id'] == first
    (db.DATA / 'images' / f'{first:064x}.jpg').unlink()
    assert client.get(DAILY).json()['group_id'] == second
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (second,))
    assert client.get(DAILY + '/image').status_code == 404


def test_simultaneous_web_and_image_requests(client):
    with db.connect(True) as conn:
        for _ in range(8):
            photo(conn)
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(client.get, [DAILY, DAILY + '/image'] * 3))
    assert all(response.status_code == 200 for response in responses)
    group = responses[0].json()['group_id']
    assert all(response.json()['group_id'] == group for response in responses[::2])
    assert all(relations(response.content) == [detail_url(group)] for response in responses[1::2])


def test_day_uses_local_midnight(monkeypatch):
    class TestDate(date):
        @classmethod
        def today(cls):
            return cls.fromtimestamp(instant.timestamp())

    monkeypatch.setattr(photo_draw, 'date', TestDate)
    try:
        with monkeypatch.context() as patch:
            patch.setenv('TZ', 'Asia/Shanghai')
            time.tzset()
            instant = datetime(2026, 11, 21, 15, 59, 59, tzinfo=timezone.utc)
            assert photo_draw.local_day() == date(2026, 11, 21)
            instant = instant.replace(hour=16, minute=0, second=0)
            assert photo_draw.local_day() == date(2026, 11, 22)
    finally:
        time.tzset()
