"""Benchmark complete list responses using synthetic metadata, without touching an existing library."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from postgres_fixture import fixture_sql, postgres_schema, trace


def seed(size):
    with db.connect(True) as conn:
        fixture_sql(conn, 'CREATE TEMP TABLE samples(id BIGINT PRIMARY KEY) ON COMMIT DROP')
        fixture_sql(conn, 'INSERT INTO samples SELECT generate_series(1,%s)', (size,))
        fixture_sql(conn, 'INSERT INTO duplicate_groups SELECT id FROM samples WHERE id%%5<>0')
        fixture_sql(conn, """INSERT INTO images(id,sha256,width,height,group_id,detection,trashed_at,file_size)
            SELECT id,decode(lpad(to_hex(id),64,'0'),'hex'),1200,800,id-(id%%5=0)::int,'done',
                   CASE WHEN id%%20=1 THEN now() END,id FROM samples""")
        fixture_sql(conn, """INSERT INTO posts(id,platform,post_key,author,url,published_at)
            SELECT id,'x',id::text,'u'||(id%%400),'https://x.com/u/status/'||id,
            timestamptz '2024-01-01 00:00+00' + (id%%800)*interval '1 day' FROM samples""")
        fixture_sql(conn, "INSERT INTO sources(image_id,post_id,media_key) SELECT id,id,'1' FROM samples")
        people = max(1, size // 100)
        fixture_sql(conn, "INSERT INTO people(id,name) SELECT id,'person'||id FROM samples WHERE id<=%s", (people,))
        fixture_sql(conn, "INSERT INTO faces(image_id,person_id,box) SELECT id,1+id%%%s,ARRAY[1,2,3,4] FROM samples", (people,))
        if people >= 2:
            fixture_sql(conn, "INSERT INTO faces(image_id,person_id,box) SELECT id,1+id%%2,ARRAY[4,3,2,1] FROM samples")
            fixture_sql(conn, "INSERT INTO faces(image_id,person_id,box) SELECT id,2-id%%2,ARRAY[4,3,2,1] FROM samples WHERE id%%997=0")
        fixture_sql(conn, "INSERT INTO reference_images(person_id,image_id,embedding,model_version) SELECT 1+id%%%s,id,decode('01','hex'),'v' FROM samples WHERE id<=%s", (people, 2 * people))
        fixture_sql(conn, "INSERT INTO duplicate_decisions(a,b,decision,score) SELECT id-1,id,'auto',.99 FROM samples WHERE id%%5=0")


def read_count(client, endpoint, params, *, allow_busy=False):
    statements = []

    @contextmanager
    def traced(**options):
        with db.connect(**options) as conn:
            trace(conn, statements)
            yield conn

    with patch.object(main, 'connect', traced):
        response = client.get('/api/v1/' + endpoint, params=params)
        if not (allow_busy and response.status_code == 503):
            response.raise_for_status()
    return sum(sql.lstrip().upper().startswith(('SELECT', 'WITH')) and 'FROM sessions ' not in sql for sql in statements)


def measure(client, name, endpoint, repeats, **params):
    times = []
    for _ in range(repeats):
        start = perf_counter()
        response = client.get('/api/v1/' + endpoint, params=params)
        times.append((perf_counter() - start) * 1000)
        response.raise_for_status()
    reads = read_count(client, endpoint, params)
    print(f'{name:24} {median(times):9.2f} {reads:6} {len(response.content):10}', flush=True)
    return response.json()


def seed_heatmap(size):
    # Populate just the public indexes and posts, spanning ten years and 150 people.
    with db.connect() as conn:
        fixture_sql(conn, """INSERT INTO posts(id,platform,post_key,author,url,published_at,post_text)
            SELECT id,'x',id::text,'u'||(id%%400),'https://x.com/u/status/'||id,
                   timestamptz '2016-01-01 00:00+00' + (id*7919%%5259600)*interval '1 minute',repeat('a',180)
            FROM generate_series(1::bigint,%s) id""", (size,))
        fixture_sql(conn, """INSERT INTO public_groups(group_id,representative,has_face,first_post,stamp)
            SELECT id,id,id%%10<>0,id,published_at FROM posts""")
        fixture_sql(conn, "INSERT INTO public_group_posts(group_id,post_id) SELECT id,id FROM posts")
        fixture_sql(conn, """INSERT INTO public_group_people(group_id,person_id)
            SELECT DISTINCT group_id,CASE WHEN k=1 AND group_id%%3=0 THEN 1
                ELSE 2+abs(hashint8(group_id*10+k)::bigint)%%149 END
            FROM public_groups CROSS JOIN generate_series(1,4) k WHERE has_face AND k<=1+group_id%%4""")
        for table in ('posts', 'public_groups', 'public_group_posts', 'public_group_people'):
            fixture_sql(conn, f'ANALYZE {table}')


def benchmark_heatmap(client, size, repeats):
    seed_heatmap(size)
    endpoint = 'gallery/heatmap'

    def request(params):
        before = perf_counter()
        response = client.get('/api/v1/' + endpoint, params=params)
        if response.status_code != 503:
            response.raise_for_status()
        return (perf_counter() - before) * 1000, response.status_code

    start = '2016-02-01T00:00:00Z'
    cases = [('default', {}), ('wide date', dict(start=start)), ('publisher', dict(publishers='x:u314')),
             ('popular person', dict(people='1')), ('wide subset', dict(people='1-150', match='subset', start=start))]
    print(f'\n{size} public groups\n{"heatmap":20} {"median ms":>10} {"max ms":>10} {"reads":>6} {"503s":>8}')
    for name, filters in cases:
        params = dict(timezone='Asia/Shanghai', **filters)
        reads = read_count(client, endpoint, params, allow_busy=True)
        for concurrency in ([1, 4] if not filters else [1]):
            results = []
            with ThreadPoolExecutor(concurrency) as pool:
                for _ in range(repeats):
                    batch = [pool.submit(request, params) for _ in range(concurrency)]
                    results.extend(task.result() for task in batch)
            times, statuses = zip(*results)
            label = f'{name} x{concurrency}'
            print(f'{label:20} {median(times):10.2f} {max(times):10.2f} {reads:6} {statuses.count(503):4}/{len(times)}', flush=True)


def benchmark(size, repeats, heatmap_only=False):
    with postgres_schema(), TemporaryDirectory(prefix='gallery-query-benchmark-') as directory, patch.object(db, 'DATA', Path(directory)), \
            patch.object(main, 'DATA', Path(directory)), patch.dict(os.environ, {'ADMIN_PASSWORD': 'benchmark', 'COOKIE_SECURE': 'false'}), \
            TestClient(main.app) as client:
        if heatmap_only:
            return benchmark_heatmap(client, size, repeats)
        client.post('/api/v1/login', json={'password': 'benchmark'}).raise_for_status()
        seed(size)
        print(f'\n{size} images\n{"endpoint":24} {"median ms":>9} {"reads":>6} {"bytes":>10}')
        gallery = measure(client, 'gallery', 'gallery', repeats)
        measure(client, 'gallery cursor', 'gallery', repeats, cursor=gallery['next_cursor'], include_total=False)
        posts = measure(client, 'posts', 'posts', repeats)
        measure(client, 'posts cursor', 'posts', repeats, cursor=posts['next_cursor'])
        measure(client, 'posts sparse publisher', 'posts', repeats, publishers='x:u314')
        sparse = measure(client, 'gallery sparse', 'gallery', repeats, limit=10, publishers='x:u314')
        if sparse['next_cursor']:
            measure(client, 'gallery sparse cursor', 'gallery', repeats, cursor=sparse['next_cursor'], limit=10, include_total=False, publishers='x:u314')
        for endpoint in ('gallery', 'posts', 'admin/images'):
            page = {'page': 1} if endpoint == 'admin/images' else {}
            for match in ('any', 'all', 'exact', 'subset'):
                measure(client, f'{endpoint} pair {match}', endpoint, repeats, people='1,2', match=match, **page)
            measure(client, f'{endpoint} pair + source', endpoint, repeats, people='1,2', match='all', publishers='x:u314', **page)
        for endpoint in ('admin/images', 'admin/trash', 'admin/duplicates'):
            measure(client, endpoint, endpoint, repeats, page=1)
        measure(client, 'people', 'people', repeats)
        with db.connect(True) as conn:
            fixture_sql(conn, "UPDATE posts SET published_at='2025-01-01T00:00:00Z'")
        tied = measure(client, 'gallery tied dates', 'gallery', repeats)
        measure(client, 'gallery tied cursor', 'gallery', repeats, cursor=tied['next_cursor'], include_total=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', type=int, nargs='+', default=[10_000, 50_000])
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--heatmap-only', action='store_true', help='benchmark heatmap filters and four concurrent default reads')
    args = parser.parse_args()
    if args.repeats < 1 or any(size < 100 for size in args.sizes):
        parser.error('use at least one repeat and at least 100 images')
    for size in args.sizes:
        benchmark(size, args.repeats, args.heatmap_only)
