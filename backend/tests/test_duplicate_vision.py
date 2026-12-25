from sqlalchemy import select
from app.schema import Image as ImageRecord
from postgres_fixture import fixture_sql
from importlib import import_module
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from PIL import Image, ImageCms
from skimage import data

from app import db, duplicate_backfill, duplicate_index, duplicate_vision, importer, worker
from test_workflows import client, run_deduplication, image


def store(tmp_path, number, pixels):
    path = tmp_path / f'photo-{number}.png'
    Image.fromarray(pixels).save(path)
    identifier = importer.import_file(path, {'category': 'twitter', 'tweet_id': str(number), 'num': 1,
                                          'user': {'name': 'alice'}})
    run_deduplication(identifier)
    return identifier


@pytest.mark.parametrize('variant,decision,kind', [('crop', 'pending', 'crop'), ('pattern', 'pending', 'crop'),
                                                   ('padding', 'auto', 'padding')])
def test_import_finds_transformed_versions(client, tmp_path, variant, decision, kind):
    photo = data.astronaut()
    if variant == 'crop':
        other = cv2.resize(photo[100:409, 57:381], (216, 206), interpolation=cv2.INTER_AREA)
    else:
        other = np.pad(photo, ((34, 12), (20, 76), (0, 0)), constant_values=236)
        if variant == 'pattern':
            other[:, -64:] = cv2.blur(np.resize(photo, other[:, -64:].shape), (21, 21))
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, other)
    result, = client.get('/api/v1/admin/duplicates').json()
    assert (result['a'], result['b'], result['decision']) == (first, second, decision)
    assert kind in result['tags']
    assert result['score'] > .94 and len(result['overlap_rects']) == 2
    if variant == 'crop':
        with db.connect() as connection:
            hashes = [int(row[0], 16) for row in fixture_sql(connection, 'SELECT phash FROM images')]
            assert (hashes[0] ^ hashes[1]).bit_count() > 10


def test_read_uncompressed_features():
    points = np.array([[3, 5]], dtype=np.float32)
    descriptors = np.arange(128, dtype=np.uint8).reshape(1, 128)
    saved = dict(rect=[0, 0, 10, 10], trimmed_hash=None, compressed=False,
                 points=points.tobytes(), descriptors=descriptors.tobytes())
    features = duplicate_index.load_features(saved)
    np.testing.assert_array_equal(features.points, points)
    np.testing.assert_array_equal(features.descriptors, descriptors)


def test_alignment_backfill_preserves_review_and_retries(client, monkeypatch):
    seed = import_module('app.migrations.versions.0013_duplicate_alignments').seed_alignments
    with db.connect(True) as conn:
        a = image(conn)
        group = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (a,)).fetchone()[0]
        b, c = image(conn, group=group), image(conn)
        fixture_sql(conn, """INSERT INTO duplicate_checks (a,b,version,outcome,tags,rects)
                    VALUES (%s,%s,8,'auto',ARRAY['crop'],'[[20,10,80,90],[0,0,30,40]]')""", (a, b))
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES (%s,%s,'separate',0.75)", (a, c))
        seed(conn.connection)
    assert duplicate_backfill.alignment_step()
    assert client.get(f'/api/v1/gallery/{group}').json()['alignments'] == [
        dict(a=a, b=b, matrix=[.5, 0, 0, .5, -10, -5])]
    def unavailable(*args, **kwargs):
        raise FileNotFoundError()
    monkeypatch.setattr(importer, 'pair_match', unavailable)
    assert duplicate_backfill.alignment_step()
    assert not duplicate_backfill.alignment_step()
    with db.connect() as conn:
        fixture_sql(conn, 'UPDATE duplicate_alignments SET retry_at=now() WHERE a=%s AND b=%s', (a, c))
    monkeypatch.setattr(importer, 'pair_match', lambda *args, **kwargs: duplicate_vision.Match(['no_geometry']))
    assert duplicate_backfill.alignment_step()
    with db.connect() as conn:
        seed(conn.connection)
    assert not duplicate_backfill.alignment_step()
    item, = client.get('/api/v1/admin/duplicates?decision=separate').json()
    assert (item['score'], item['tags'], item['alignment']) == (.75, ['no_record'], None)
    url = '/api/v1/admin/duplicates?decision=separate&detection=no_record'
    assert client.get(url).json() == [item]
    assert client.get(url + '&detection=crop').json() == []


def test_unexplained_local_change_retains_legacy_review(client, tmp_path):
    photo = data.astronaut()
    changed = photo.copy()
    changed[99:106, 195:207] = photo[109:116, 195:207]
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, changed)
    store(tmp_path, 3, changed[60:420, 70:430])
    with db.connect(True) as connection:
        assert fixture_sql(connection, 'SELECT tags FROM duplicate_checks WHERE a=%s AND b=%s', (first, second)).fetchone()[0] == ['uncertain']
        assert fixture_sql(connection, 'SELECT decision FROM duplicate_decisions WHERE a=%s AND b=%s', (first, second)).fetchone()[0] == 'pending'
        fixture_sql(connection, 'DELETE FROM duplicate_checks WHERE a=%s AND b=%s', (first, second))
        fixture_sql(connection, 'UPDATE duplicate_decisions SET score=.99 WHERE a=%s AND b=%s', (first, second))
        fixture_sql(connection, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)',
                    (first, second, duplicate_vision.VERSION))
    db.init()
    worker.execute(worker.claim(('duplicate_recheck',)))
    with db.connect() as connection:
        assert fixture_sql(connection, 'SELECT outcome FROM duplicate_checks WHERE a=%s AND b=%s', (first, second)).fetchone()[0] == 'updated'
    rows = client.get('/api/v1/admin/duplicates?decision=pending&detection=uncertain').json()
    row = next(row for row in rows if (row['a'], row['b']) == (first, second))
    assert row['score'] == row['ssim'] and 'uncertain' in row['tags']


@pytest.mark.parametrize('action', ['merge', 'separate'])
def test_recheck_withdraws_and_manual_decision_keeps_evidence(client, tmp_path, action):
    a = store(tmp_path, 1, data.astronaut())
    b = store(tmp_path, 2, data.coffee())
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET phash='0' WHERE id IN (%s,%s)", (a,b))
        fixture_sql(conn, 'DELETE FROM duplicate_checks')
        fixture_sql(conn, 'DELETE FROM duplicate_decisions')
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.99)", (a, b))
        fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)', (a, b, duplicate_vision.VERSION))
    assert duplicate_backfill.recheck_step()
    url = '/api/v1/admin/duplicates'
    for query in ('', '?decision=excluded', '?decision=excluded&detection=distinct'):
        item, = client.get(url + query).json()
        assert item['decision'] == 'excluded' and item['tags'] == ['distinct']
    assert client.get(url + '?decision=excluded&detection=burst').json() == []
    assert client.post(url, json=dict(a=a, b=b, action=action)).is_success
    with db.connect(True) as conn:
        assert not fixture_sql(conn, 'SELECT 1 FROM duplicate_rechecks').fetchone()
        fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)', (a,b,duplicate_vision.VERSION))
    assert duplicate_backfill.recheck_step()
    assert client.get(url + '?decision=excluded').json() == []
    item, = client.get(url + '?decision=' + action + '&detection=distinct').json()
    assert item['tags'] == ['distinct'] and item['ssim'] is not None


def test_filter_before_group_ranking_and_paging(client):
    with db.connect(True) as conn:
        a, b, c = [image(conn) for _ in range(3)]
        a2 = image(conn, group=fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (a,)).fetchone()[0])
        for left, right, score, tags in [(a, b, .94, ['whole']), (b, a2, .95, ['crop','edge']), (a, c, .97, ['crop','edge','rotation'])]:
            fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.99)", (left, right))
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,outcome,tags,ssim)
                                VALUES(%s,%s,2,'pending',%s,%s)""", (left, right, tags, score))
    for tags in ([], ['crop'], ['edge'], ['edge','crop']):
        page = client.get('/api/v1/admin/duplicates', params=dict(image_id=a, decision='pending', detection=tags,
                                                                  page=2, page_size=1)).json()
        assert page['total'] == 2
        item, = page['items']
        assert (item['a'], item['b'], item['tags']) == (b, a2, ['crop','edge'])
    whole, = client.get('/api/v1/admin/duplicates', params=dict(decision='pending', detection='whole')).json()
    assert (whole['a'], whole['b']) == (a, b)
    rotated, = client.get('/api/v1/admin/duplicates', params=dict(
        decision='pending', detection=['crop', 'rotation'])).json()
    assert (rotated['a'], rotated['b']) == (a, c)


def test_excluded_pages_keep_group_representative_and_position(client):
    with db.connect(True) as conn:
        a, b, c, d = [image(conn) for _ in range(4)]
        group = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (a,)).fetchone()[0]
        a2 = image(conn, group=group)
        fixture_sql(conn, "UPDATE images SET phash='0'")
        fixture_sql(conn, "UPDATE images SET phash='3ff' WHERE id=%s", (d,))  # 10 bits
        for left, right, tag, score in [(a,b,'burst',.1), (a,c,'burst',None), (a,d,'distinct',.7), (b,a2,'distinct',.9)]:
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome,ssim)
                        VALUES(%s,%s,2,%s,'excluded',%s)""", (left,right,[tag],score))

    def fetch(page, pair=(), tags=()):
        return client.get('/api/v1/admin/duplicates', params=dict(
            decision='excluded', page=page, page_size=2, pair=pair, detection=tags)).json()

    for result in (fetch(1, [a,c]), fetch(100, [a,b])):
        assert (result['total'], result['page']) == (3, 2)
        assert [(r['a'], r['b']) for r in result['items']] == [(a,c)]
    for result in (fetch(2, [b,a2]), fetch(1, tags=['distinct'])):
        assert [(r['a'], r['b']) for r in result['items']] == [(b,a2), (a,d)]
    filtered = fetch(1, tags=['burst'])
    assert [(r['a'], r['b']) for r in filtered['items']] == [(a,b), (a,c)]
    assert fetch(1, tags=['burst', 'distinct'])['total'] == 0
    empty = fetch(100, tags=['crop'])
    assert (empty['items'], empty['page'], empty['total']) == ([], 1, 0)

@pytest.mark.parametrize('phash,stored', [('3ff', True), ('7ff', False), (None, False)])
@pytest.mark.parametrize('pending', [False, True])
def test_negative_evidence_retention(client, monkeypatch, phash, stored, pending):
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        fixture_sql(conn, "UPDATE images SET phash='0' WHERE id=%s", (a,))
        fixture_sql(conn, 'UPDATE images SET phash=%s WHERE id=%s', (phash,b))
        if pending:
            fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.99)", (a,b))
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome)
                        VALUES(%s,%s,1,ARRAY['whole'],'pending')""", (a,b))
        fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)', (a,b,duplicate_vision.VERSION))
    monkeypatch.setattr(importer, 'pair_match', lambda *args: duplicate_vision.Match(['distinct']))
    worker.execute(worker.claim(('duplicate_recheck',)))
    with db.connect() as conn:
        assert not fixture_sql(conn, 'SELECT 1 FROM duplicate_decisions').fetchone()
        assert bool(fixture_sql(conn, 'SELECT 1 FROM duplicate_checks').fetchone()) == stored
        assert not fixture_sql(conn, 'SELECT 1 FROM duplicate_rechecks').fetchone()
        assert duplicate_backfill.recheck_progress(conn) == dict(total=1, completed=1, pending=0, deferred=0)
    assert bool(client.get('/api/v1/admin/duplicates?decision=excluded').json()) == stored


@pytest.mark.parametrize('pending', [False, True])
def test_unaligned_scored_result_enters_review(client, monkeypatch, pending):
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        fixture_sql(conn, "UPDATE images SET phash=CASE WHEN id=%s THEN '0' ELSE 'fff' END", (a,))
        fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome)
                    VALUES(%s,%s,1,ARRAY['no_geometry'],'excluded')""", (a,b))
        if pending:
            fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.99)", (a,b))
        config = db.settings(conn)
    monkeypatch.setattr(duplicate_index, 'features', lambda *args, **kwargs: SimpleNamespace(trimmed_hash=None))
    monkeypatch.setattr(duplicate_index, 'pixels', lambda *args: np.zeros((32, 32, 3), np.uint8))
    monkeypatch.setattr(duplicate_vision, 'verify', lambda *args: duplicate_vision.Match(['no_geometry'], .41))
    importer.consider_pair(a, b, config)
    with db.connect() as conn:
        decision, = fixture_sql(conn, 'SELECT decision FROM duplicate_decisions WHERE a=%s AND b=%s', (min(a,b),max(a,b))).fetchone()
        assert decision == 'pending'
        tags, ssim, outcome = fixture_sql(conn, 'SELECT tags,ssim,outcome FROM duplicate_checks WHERE a=%s AND b=%s',
                                          (min(a,b),max(a,b))).fetchone()
        assert (tags, ssim, outcome) == (['no_geometry'], .41, 'updated' if pending else 'pending')


def seed_verifier_rechecks(connection):
    for migration in ('0011_local_edit_rechecks', '0012_blur_precision_rechecks', '0014_uncertain_rechecks',
                      '0017_unregistered_rechecks', '0021_distinct_rechecks', '0022_registration_rechecks',
                      '0023_distinct_threshold_rechecks'):
        import_module(f'app.migrations.versions.{migration}').seed_rechecks(connection)


def test_uncertain_rechecks_include_pairs_without_crop(client):
    seed = import_module('app.migrations.versions.0014_uncertain_rechecks').seed_rechecks
    with db.connect(True) as conn:
        a, *others = [image(conn) for _ in range(5)]
        for b, tags in zip(others, (['uncertain'], ['uncertain', 'crop'], ['crop'], ['uncertain'])):
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome)
                        VALUES(%s,%s,8,%s,'pending')""", (a, b, tags))
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'separate',.9)", (a, others[-1]))
        seed(conn.connection)
        seed(conn.connection)
        assert [row[0] for row in fixture_sql(conn, 'SELECT b FROM duplicate_rechecks ORDER BY b')] == others[:2]


def test_unregistered_rechecks_only_unresolved_pairs(client):
    seed = import_module('app.migrations.versions.0017_unregistered_rechecks').seed_rechecks
    with db.connect(True) as conn:
        a, *others = [image(conn) for _ in range(6)]
        for b, decision in zip(others, (None, 'pending', 'separate', 'merge', 'auto')):
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome)
                        VALUES(%s,%s,9,ARRAY['no_geometry'],'pending')""", (a, b))
            if decision:
                fixture_sql(conn, 'INSERT INTO duplicate_decisions VALUES(%s,%s,%s,.9)', (a, b, decision))
        seed(conn.connection)
        assert [row[0] for row in fixture_sql(conn, 'SELECT b FROM duplicate_rechecks ORDER BY b')] == others[:2]


def test_distinct_rechecks(client):
    seed = import_module('app.migrations.versions.0021_distinct_rechecks').seed_rechecks
    with db.connect(True) as conn:
        a, *others = [image(conn) for _ in range(8)]
        cases = [(['distinct'], .5, None), (['no_geometry'], .49, 'pending'),
                 (['distinct', 'crop'], .6, None), (['no_geometry'], .5, 'pending'),
                 (['distinct'], .8, 'separate'), (['burst'], .1, None), (['distinct'], .57, None)]
        for b, (tags, score, decision) in zip(others, cases):
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,ssim,outcome)
                        VALUES(%s,%s,10,%s,%s,%s)""", (a, b, tags, score, decision or 'excluded'))
            if decision:
                fixture_sql(conn, 'INSERT INTO duplicate_decisions VALUES(%s,%s,%s,%s)', (a, b, decision, score))
        fixture_sql(conn, 'INSERT INTO duplicate_alignments(a,b,matrix) VALUES(%s,%s,ARRAY[1,0,0,1,0,0])',
                    (a, others[-1]))
        seed(conn.connection)
        rows = fixture_sql(conn, 'SELECT b FROM duplicate_rechecks WHERE version=11 ORDER BY b')
        assert [row[0] for row in rows] == others[:2]


def test_targeted_seed_and_worker_retry_progress(client, monkeypatch):
    with db.connect(True) as conn:
        a, *others = [image(conn) for _ in range(10)]
        states = [('pending', 0, None), (None, 5, 'distinct'), (None, 1, 'no_geometry'),
                  (None, 1, 'uncertain'), ('merge', 1, 'distinct'), ('separate', 1, 'distinct'),
                  ('auto', 1, 'whole'), ('pending', duplicate_vision.VERSION, 'uncertain'), ('pending', 1, 'distinct')]
        for b, (decision, version, tag) in zip(others, states):
            if decision:
                fixture_sql(conn, 'INSERT INTO duplicate_decisions VALUES(%s,%s,%s,.9)', (a,b,decision))
            if version:
                fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,tags,outcome)
                    VALUES(%s,%s,%s,%s,'excluded')""", (a,b,version,[tag]))
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (others[-1],))
        seed_verifier_rechecks(conn.connection)
        assert [row[0] for row in fixture_sql(conn, 'SELECT b FROM duplicate_rechecks ORDER BY b')] == others[:4]
    unavailable = True
    def verify(first, second, *args, **kwargs):
        if second == others[1] and unavailable:
            raise FileNotFoundError(second)
    monkeypatch.setattr(importer, 'consider_pair', verify)
    kinds = ('duplicate_recheck',)
    task = worker.claim(kinds)
    assert (task['tier'], task['total']) == ('maintenance', 4)
    worker.execute(task)
    assert worker.claim(kinds) is None
    with db.connect(True) as conn:
        assert duplicate_backfill.recheck_progress(conn) == dict(total=4, completed=3, pending=0, deferred=1)
        fixture_sql(conn, 'UPDATE duplicate_rechecks SET retry_at=NULL')
        fixture_sql(conn, 'UPDATE tasks SET download_after=NULL WHERE id=%s', (task['id'],))
    unavailable = False
    retry = worker.claim(kinds)
    assert retry['id'] == task['id']
    with db.connect() as conn:
        assert duplicate_backfill.recheck_progress(conn) == dict(total=4, completed=3, pending=1, deferred=0)
    worker.execute(retry)
    with db.connect() as conn:
        assert duplicate_backfill.recheck_progress(conn) == dict(total=4, completed=4, pending=0, deferred=0)
        assert fixture_sql(conn, 'SELECT status FROM tasks WHERE id=%s', (task['id'],)).fetchone()[0] == 'done'


def test_deferred_pair_does_not_delay_ready_recheck_batch(client, monkeypatch):
    with db.connect(True) as conn:
        first, *others = [image(conn) for _ in range(10)]
        for second in others:
            fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)',
                        (first, second, duplicate_vision.VERSION))

    def verify(a, b, *args, **kwargs):
        if b == others[0]:
            raise FileNotFoundError(b)

    monkeypatch.setattr(importer, 'consider_pair', verify)
    kinds = ('duplicate_recheck',)
    task = worker.claim(kinds)
    worker.execute(task)
    progress = client.get('/api/v1/admin/duplicates/backfill').json()
    assert progress['rechecks'] == dict(total=9, completed=7, pending=1, deferred=1)
    next_batch = worker.claim(kinds)
    assert next_batch['id'] == task['id']
    worker.execute(next_batch)
    assert worker.claim(kinds) is None
    with db.connect() as conn:
        assert duplicate_backfill.recheck_progress(conn) == dict(total=9, completed=8, pending=0, deferred=1)


def test_registration_recovers_flipped_crop_without_changing_valid_fit():
    photo = data.coffee()
    first = duplicate_vision.extract(photo)
    flipped = cv2.flip(cv2.resize(photo[50:350, 75:525], (144, 96), interpolation=cv2.INTER_AREA), 1)
    # Many source descriptors match a single target, collapsing the first fit.
    match = duplicate_vision.verify(photo, flipped, first, duplicate_vision.extract(flipped))
    assert {'crop', 'flip'} <= set(match.tags)
    assert match.matrix is not None and match.score > .95

    # Deduplicating before the first fit disrupts this crop's correct alignment.
    crop = cv2.resize(photo[80:320, 120:480], (192, 128), interpolation=cv2.INTER_AREA)
    match = duplicate_vision.verify(photo, crop, first, duplicate_vision.extract(crop))
    assert match.tags == ['crop'] and match.score > .99


@pytest.mark.parametrize('collinear', ['source', 'target'])
def test_registration_rejects_degenerate_retry(monkeypatch, collinear):
    points = np.float32([(i, i % 2) for i in range(9)])
    line = np.float32([(i, 0) for i in range(9)])
    first = SimpleNamespace(points=line if collinear == 'source' else points)
    second = SimpleNamespace(points=line if collinear == 'target' else points)
    matches = [cv2.DMatch(i, i, 1.) for i in range(8)] + [cv2.DMatch(8, 0, .5)]
    monkeypatch.setattr(duplicate_vision, 'descriptor_matches', lambda *_: matches)
    attempts = []

    def estimate(source, target, **kwargs):
        attempts.append(source)
        return np.eye(2, 3), np.ones((len(source), 1), np.uint8)

    monkeypatch.setattr(cv2, 'estimateAffinePartial2D', estimate)
    assert duplicate_vision.registration(first, second, ((32, 32), (32, 32))) is None
    assert [len(source) for source in attempts] == [9, 8]
    assert set(attempts[1][:, 0]) == set(range(1, 9))


def test_unaligned_photos_with_a_flat_background():
    left, right = [cv2.resize(photo, (480, 480)) for photo in (data.astronaut(), data.coffee())]
    for photo in (left, right):
        photo[:, :170] = 220
    first, second = map(duplicate_vision.extract, (left, right))
    assert duplicate_vision.verify(left, right, first, second).tags == ['distinct']
    assert duplicate_vision.verify(right, left, second, first).tags == ['distinct']

    sparse = duplicate_vision.Features(first.rect, first.trimmed_hash, first.points[:1], first.descriptors[:1])
    assert duplicate_vision.verify(left, right, sparse, second).tags == ['no_geometry']


@pytest.mark.parametrize('score,fewer,direct,mirrored,tag', [
    (None, 64, 0, 0, 'no_geometry'), (.7, 64, 0, 0, 'no_geometry'),
    (.499, 0, 0, 0, 'no_geometry'), (.499, 1, 0, 0, 'no_geometry'),
    (.499, 63, 0, 0, 'no_geometry'), (.699, 64, 4, 4, 'distinct'),
    (.699, 64, 5, 0, 'no_geometry'), (.699, 64, 0, 5, 'no_geometry'),
])
def test_distinct_thresholds(score, fewer, direct, mirrored, tag):
    descriptors = np.eye(80, 128, dtype=np.uint8)
    first = duplicate_vision.Features((0, 0, 32, 32), None, np.zeros((80, 2)), descriptors)
    other = np.zeros_like(descriptors[:fewer])
    other[:direct] = descriptors[:direct]
    other[direct:direct + mirrored] = first.mirrored_descriptors()[:mirrored]
    second = duplicate_vision.Features(first.rect, None, first.points[:fewer], other)
    assert duplicate_vision.unregistered_match(first, second, score).tags == [tag]
    assert duplicate_vision.unregistered_match(second, first, score).tags == [tag]


def test_caption_filter_crop_and_shared_sticker_with_motion():
    photo = data.astronaut()
    edited = np.uint8(photo[30:480, 60:490] * .72 + 28)
    cv2.putText(edited, 'PHOTO', (50, 115), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (255,255,255), 4)
    match = duplicate_vision.verify(photo, edited, duplicate_vision.extract(photo), duplicate_vision.extract(edited))
    assert set(match.tags) == {'crop', 'filter', 'overlay'} and match.score > .9
    moved = photo.copy()
    moved[175:245, 175:265] = photo[180:250, 185:275]
    for frame in (photo, moved):
        cv2.rectangle(frame, (10, 15), (95, 70), (240, 155, 80), -1)
    motion = duplicate_vision.verify(photo, moved, duplicate_vision.extract(photo), duplicate_vision.extract(moved))
    assert 'burst' in motion.tags and motion.score is not None


@pytest.mark.parametrize('variant', ['saturation_crop', 'mild_cast', 'jpeg'])
def test_color_edits_and_recompression(variant):
    source = data.astronaut()
    if variant == 'saturation_crop':
        region = source[20:470, 50:490]
        gray = cv2.cvtColor(cv2.cvtColor(region, cv2.COLOR_RGB2GRAY), cv2.COLOR_GRAY2RGB)
        edited = cv2.resize(cv2.addWeighted(region, 1.5, gray, -.5, 0), (330, 338), interpolation=cv2.INTER_AREA)
        expected = ['crop', 'filter']
    elif variant == 'mild_cast':
        edited = cv2.add(source, (8, 2, 6, 0))
        expected = ['whole', 'filter']
    else:
        edited = source
        expected = ['whole']
    encoded = cv2.imencode('.jpg', cv2.cvtColor(edited, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 85])[1]
    other = cv2.cvtColor(cv2.imdecode(encoded, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
    first, second = map(duplicate_vision.extract, (source, other))
    assert duplicate_vision.verify(source, other, first, second).tags == expected
    assert duplicate_vision.verify(other, source, second, first).tags == expected


def test_backfill_defers_and_resumes_using_local_original(client, tmp_path, monkeypatch):
    photo = data.astronaut()
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, photo[24:312, 48:384])
    with db.connect(True) as connection:
        fixture_sql(connection, 'DELETE FROM duplicate_decisions')
        fixture_sql(connection, 'DELETE FROM duplicate_checks')
        fixture_sql(connection, 'DELETE FROM duplicate_features')
        fixture_sql(connection, 'DELETE FROM duplicate_word_lists')
        fixture_sql(connection, "UPDATE tasks SET status='done' WHERE kind='detect'")
        for identifier in (first, second):
            db.schedule_deduplication(connection, identifier, tier='maintenance')
        row = connection.execute(select(ImageRecord).where(ImageRecord.id == second)).fetchone()
    monkeypatch.setattr(duplicate_index.media_cache, 'start_recovery', lambda *_: pytest.fail('background network fetch'))
    assert not (db.DATA / 'images' / row['filename']).exists()
    original = db.DATA / 'originals' / row['original_filename']
    original.rename(tmp_path / 'cold.png')
    run_deduplication(first)
    deferred = run_deduplication(second, 'queued')
    assert deferred['download_after'] is not None
    assert worker.claim(('deduplicate',)) is None
    with db.connect(True) as connection:
        fixture_sql(connection, 'UPDATE tasks SET download_after=NULL WHERE id=%s', (deferred['id'],))
    (tmp_path / 'cold.png').rename(original)
    assert run_deduplication(second)['id'] == deferred['id']
    result, = client.get('/api/v1/admin/duplicates?decision=pending').json()
    assert [result['a'], result['b']] == [first, second]


def test_manual_judgment_during_verification_wins(client, tmp_path, monkeypatch):
    first = store(tmp_path, 1, data.astronaut())
    second = store(tmp_path, 2, data.astronaut()[12:460, 70:430])
    with db.connect(True) as connection:
        fixture_sql(connection, 'DELETE FROM duplicate_checks')
        config = db.settings(connection)
    def edit(*args):
        assert client.post('/api/v1/admin/duplicates', json={'a': first, 'b': second, 'action': 'separate'}).is_success
        return duplicate_vision.Match(['uncertain'], .41)
    monkeypatch.setattr(importer, 'pair_match', edit)
    importer.consider_pair(first, second, config, local=True)
    result, = client.get('/api/v1/admin/duplicates').json()
    assert result['decision'] == 'separate'


def test_automatic_merge_checks_members_added_during_verification(client, monkeypatch):
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        group = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (a,)).fetchone()[0]
        member = image(conn, group=group)
        config = db.settings(conn)
    added = []
    compared = []
    def compare(left, right, *args):
        pair = (left['id'], right['id'])
        compared.append(pair)
        if pair == (member, b) and not added:
            with db.connect(True) as conn:
                added.append(image(conn, group=group))
        if added and added[0] in pair:
            return duplicate_vision.Match(['distinct'])
        return duplicate_vision.Match(['padding'], 1)
    monkeypatch.setattr(importer, 'pair_match', compare)
    importer.consider_pair(a, b, config)
    assert (added[0], b) in compared
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT decision FROM duplicate_decisions').fetchone()[0] == 'pending'
        assert fixture_sql(conn, 'SELECT count(DISTINCT group_id) FROM images').fetchone()[0] == 2


def test_segment_lookup_preserves_radius_and_uses_indexes(client, tmp_path):
    first = store(tmp_path, 1, np.zeros((30, 30, 3), np.uint8))
    with db.connect(True) as connection:
        fixture_sql(connection, "UPDATE images SET phash='0007000700030003' WHERE id=%s", (first,))
        assert duplicate_index.hash_candidates(connection, ['0']) == {first}
        fixture_sql(connection, "UPDATE images SET phash='0007000700070003' WHERE id=%s", (first,))
        assert not duplicate_index.hash_candidates(connection, ['0'])


def test_word_frequency_cutoff_includes_hidden_documents(client):
    with db.connect(True) as connection:
        group = fixture_sql(connection, 'INSERT INTO duplicate_groups DEFAULT VALUES RETURNING id').fetchone()[0]
        for identifier in range(1, 258):
            fixture_sql(connection, 'INSERT INTO images(id,sha256,width,height,group_id,trashed_at) VALUES(%s,%s,1,1,%s,CASE WHEN %s THEN now() END)',
                               (identifier, identifier.to_bytes(32), group, identifier > 2))
            duplicate_index.save_words(connection, identifier, [0, 10, 16] if identifier <= 2 else [0])
        row = connection.execute(select(ImageRecord).where(ImageRecord.id == 1)).fetchone()
        descriptor = SimpleNamespace(trimmed_hash=None, words=lambda *, mirrored: [] if mirrored else [0, 10, 16])
        assert duplicate_index.candidates(connection, row, descriptor) == []
        fixture_sql(connection, 'DELETE FROM images WHERE id=257')
        assert duplicate_index.candidates(connection, row, descriptor) == [2]


def test_feature_screen_preserves_fallback_and_mirror():
    photo = data.astronaut()
    first, second = map(duplicate_vision.extract, (photo, data.coffee()))
    far = 'ffffffffffffffff'
    reject = duplicate_vision.reject_candidate
    assert reject(first, second, '0', far)
    assert not reject(first, second, None, far)
    assert not reject(first, second, '0', 'fffff')
    assert not reject(first, duplicate_vision.extract(photo[:, ::-1]), '0', far)
    assert not reject(first, duplicate_vision.extract(photo[100:409, 57:381]), '0', far)
    sparse = duplicate_vision.Features(second.rect, None, second.points[:63], second.descriptors[:63])
    assert not reject(first, sparse, '0', far)
    second.trimmed_hash = '1'
    assert not reject(first, second, '0', far)


def test_import_and_backfill_skip_pixels_only_for_new_unrelated_pairs(client, tmp_path, monkeypatch):
    a = store(tmp_path, 1, data.astronaut())
    b = store(tmp_path, 2, data.coffee())
    with db.connect(True) as conn:
        fixture_sql(conn, 'DELETE FROM duplicate_checks')
        fixture_sql(conn, 'DELETE FROM duplicate_decisions')
    read = duplicate_index.pixels
    reads = []
    def tracked(row, local):
        reads.append(row['id'])
        return read(row, local)
    monkeypatch.setattr(duplicate_index, 'pixels', tracked)
    monkeypatch.setattr(duplicate_index, 'candidates', lambda conn, row, f: [a if row['id'] == b else b])
    assert importer.deduplicate(b)
    assert importer.deduplicate(a, local=True)
    assert reads == [b, a]
    with db.connect(True) as conn:
        assert not fixture_sql(conn, 'SELECT 1 FROM duplicate_checks').fetchone()
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.8)", (a,b))
    reads.clear()
    assert importer.deduplicate(b, local=True)
    assert reads == [b, a]


@pytest.mark.parametrize('variant,tags', [
    ('tilt', ['crop', 'rotation']), ('expand', ['rotation']),
    ('quarter', ['rotation']), ('half', ['rotation']), ('three_quarters', ['rotation']),
    ('horizontal', ['flip']), ('vertical', ['flip']), ('crop_border', ['crop', 'padding']),
    ('composite', ['crop', 'padding', 'rotation', 'flip']),
])
@pytest.mark.parametrize('reverse', [False, True])
def test_import_transform_combinations(client, tmp_path, variant, tags, reverse):
    photo = data.astronaut()[:, 40:440]
    if variant == 'tilt':
        matrix = cv2.getRotationMatrix2D((200, 256), .6, 1)
        transformed = cv2.warpAffine(photo, matrix, (400, 512))
    elif variant == 'expand':
        transformed = np.array(Image.fromarray(photo).rotate(18, expand=True, resample=Image.Resampling.BICUBIC))
    elif variant in ('horizontal', 'vertical'):
        transformed = np.flip(photo, axis=int(variant == 'horizontal'))
    elif variant in ('quarter', 'half', 'three_quarters'):
        transformed = np.rot90(photo, ('quarter', 'half', 'three_quarters').index(variant) + 1)
    else:
        transformed = photo[30:-55, 50:-30]
        if variant == 'composite':
            transformed = np.rot90(transformed[:, ::-1])
        transformed = np.pad(transformed, ((15, 20), (40, 30), (0, 0)), constant_values=220)
        encoded = cv2.imencode('.jpg', transformed, [cv2.IMWRITE_JPEG_QUALITY, 90])[1]
        transformed = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    for n, frame in enumerate((transformed, photo) if reverse else (photo, transformed)):
        store(tmp_path, n + 1, frame)
    item, = client.get('/api/v1/admin/duplicates', params={'detection': tags}).json()
    assert (item['tags'], item['decision']) == (tags, 'pending')
    assert item['ssim'] > .9
    transform = np.array(item['alignment']).reshape(3, 2).T
    assert np.linalg.det(transform[:, :2]) < 0 if 'flip' in tags else np.linalg.det(transform[:, :2]) > 0
    if variant == 'quarter':
        point, target = (120, 200), (200, 280)
        if reverse:
            point, target = target, point
        np.testing.assert_allclose(transform @ [*point, 1], target, atol=1)


def test_uncertain_match_keeps_transforms_used_for_comparison():
    photo = data.astronaut()
    changed = photo.copy()
    changed[99:106, 195:207] = photo[109:116, 195:207]
    first = duplicate_vision.extract(photo)
    cropped = changed[30:-40]
    for other, transforms in (
        (changed, []),
        (cropped, ['crop']),
        (np.rot90(changed), ['rotation']),
        (changed[:, ::-1], ['flip']),
        (np.pad(cropped, ((15, 20), (20, 30), (0, 0)), constant_values=220), ['crop', 'padding']),
        (np.rot90(cropped[:, ::-1]), ['crop', 'rotation', 'flip']),
    ):
        match = duplicate_vision.verify(photo, other, first, duplicate_vision.extract(other))
        assert match.tags == ['uncertain', *transforms]


def test_transformed_burst_and_historical_recheck(client, tmp_path):
    photo = data.astronaut()
    moved = photo.copy()
    moved[175:245, 175:265] = photo[180:250, 185:275]
    other = np.rot90(moved[:, ::-1])
    match = duplicate_vision.verify(photo, other, duplicate_vision.extract(photo), duplicate_vision.extract(other))
    assert {'burst', 'rotation', 'flip'} <= set(match.tags)

    a = store(tmp_path, 1, photo)
    b = store(tmp_path, 2, np.rot90(photo))
    with db.connect(True) as conn:
        fixture_sql(conn, 'DELETE FROM duplicate_decisions')
        fixture_sql(conn, "UPDATE duplicate_checks SET version=5, tags=ARRAY['burst'], outcome='excluded'")
        seed_verifier_rechecks(conn.connection)
    assert duplicate_backfill.recheck_step()
    item, = client.get('/api/v1/admin/duplicates?decision=pending&detection=rotation').json()
    assert (item['a'], item['b'], item['tags']) == (a, b, ['rotation'])


def test_mirror_words_find_singleton_postings(client):
    # Each query word occurs in only the reflected target. Shared ordinary
    # words and pHash hits are deliberately absent from this index fixture.
    source = data.astronaut()[:, 40:440]
    direct, mirror = map(duplicate_vision.extract, (source, source[:, ::-1]))
    unique = set(mirror.words()) - set(direct.words())
    assert len(unique.intersection(direct.words(mirrored=True))) >= 3
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        fixture_sql(conn, 'UPDATE images SET phash=NULL')
        duplicate_index.save_words(conn, a, direct.words())
        duplicate_index.save_words(conn, b, unique)
        row = conn.execute(select(ImageRecord).where(ImageRecord.id == a)).fetchone()
        assert duplicate_index.candidates(conn, row, direct) == [b]


def local_edit(photo, variant):
    edited = photo.copy()
    region = np.s_[33:153, 41:185]
    if variant == 'large':
        return cv2.GaussianBlur(photo, (0, 0), 6)
    if variant in ('blur', 'motion', 'combined'):
        edited[region] = cv2.GaussianBlur(photo, (0, 0), 6)[region]
    if variant in ('mosaic', 'combined'):
        region = np.s_[261:381, 83:227]
        blocks = cv2.resize(photo[region], (12, 10), interpolation=cv2.INTER_AREA)
        edited[region] = cv2.resize(blocks, (144, 120), interpolation=cv2.INTER_NEAREST)
    if variant == 'motion':
        edited[175:245, 175:265] = photo[180:250, 185:275]
    return edited


@pytest.mark.parametrize('variant', ['blur', 'mosaic', 'combined', 'tilted', 'caption', 'motion', 'edge_motion', 'large'])
def test_local_edits_and_motion(variant):
    photo = data.astronaut()
    edited = local_edit(photo, variant)
    if variant == 'combined':
        edited = np.rot90(edited[12:-30, 5:-28, :][:, ::-1])
    if variant == 'tilted':
        matrix = cv2.getRotationMatrix2D((256, 256), 12, 1)
        edited = local_edit(cv2.warpAffine(photo, matrix, (512, 512)), 'mosaic')
    if variant == 'edge_motion':
        edited = local_edit(photo, 'blur')
        edited[380:480, :32] = photo[383:483, 6:38]
    if variant == 'caption':
        edited = np.uint8(local_edit(photo, 'blur')[12:490, 20:470] * .72 + 28)
        cv2.putText(edited, 'STAMP', (240, 355), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 3)
        edited = cv2.imdecode(cv2.imencode('.jpg', edited)[1], cv2.IMREAD_COLOR)
    for left, right in ((photo, edited), (edited, photo)):
        match = duplicate_vision.verify(left, right, duplicate_vision.extract(left), duplicate_vision.extract(right))
        assert match.tags.count('blur') == 1
        assert ('burst' in match.tags) == (variant in ('motion', 'edge_motion'))
        assert ('uncertain' in match.tags) == (variant == 'large')
        if variant == 'caption':
            assert {'crop', 'filter', 'overlay'} <= set(match.tags)
        if variant == 'tilted':
            assert {'crop', 'rotation'} <= set(match.tags)
        if variant == 'combined':
            assert {'rotation', 'flip', 'crop'} <= set(match.tags)


def test_review_local_edit_recheck(client, tmp_path):
    photo = data.astronaut()
    for i, frame in enumerate((photo, local_edit(photo, 'blur'))):
        store(tmp_path, i, frame)
    def review():
        item, = client.get('/api/v1/admin/duplicates?detection=blur').json()
        assert item['decision'] == 'pending' and item['tags'] == ['whole', 'blur']
    review()
    with db.connect(True) as conn:
        fixture_sql(conn, 'DELETE FROM duplicate_decisions')
        fixture_sql(conn, "UPDATE duplicate_checks SET version=6, tags=ARRAY['burst'], outcome='excluded'")
        seed_verifier_rechecks(conn.connection)
    assert duplicate_backfill.recheck_step()
    review()


def test_shared_soft_background_survives_jpeg_without_edit_tag():
    photo = local_edit(data.astronaut(), 'blur')
    jpeg = cv2.imdecode(cv2.imencode('.jpg', photo, [cv2.IMWRITE_JPEG_QUALITY, 87])[1], cv2.IMREAD_COLOR)
    first, second = map(duplicate_vision.extract, (photo, jpeg))
    assert duplicate_vision.verify(photo, jpeg, first, second).tags == ['whole']
    assert duplicate_vision.verify(jpeg, photo, second, first).tags == ['whole']


@pytest.mark.parametrize('factor', [3, 6])
def test_resampled_photo_has_no_blur_tag(factor):
    photo = data.coffee()
    h, w = photo.shape[:2]
    small = cv2.resize(photo, (w // factor, h // factor), interpolation=cv2.INTER_AREA)
    enlarged = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    first, second = map(duplicate_vision.extract, (photo, enlarged))
    assert 'blur' not in duplicate_vision.verify(photo, enlarged, first, second).tags
    assert 'blur' not in duplicate_vision.verify(enlarged, photo, second, first).tags


def test_recheck_clears_historical_resampling_tag(client, tmp_path):
    photo = data.astronaut()
    small = cv2.resize(photo, (128, 128), interpolation=cv2.INTER_AREA)
    for i, frame in enumerate((photo, cv2.resize(small, (512, 512)))):
        store(tmp_path, i, frame)
    url = '/api/v1/admin/duplicates?decision=pending&detection=blur'
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE duplicate_checks SET version=7, tags=ARRAY['uncertain','blur']")
        seed_verifier_rechecks(conn.connection)
    assert len(client.get(url).json()) == 1
    assert duplicate_backfill.recheck_step()
    assert client.get(url).json() == []
    assert len(client.get('/api/v1/admin/duplicates?decision=pending').json()) == 1


def test_profiled_pixels_use_srgb_and_invalid_profiles_fall_back(tmp_path):
    path = tmp_path / 'photo.tif'
    lab = ImageCms.createProfile('LAB', colorTemp=6500)
    srgb = ImageCms.createProfile('sRGB')
    tagged = ImageCms.profileToProfile(Image.fromarray(data.astronaut()), srgb, lab, outputMode='LAB')
    tagged.save(path)
    expected = ImageCms.profileToProfile(tagged, lab, srgb, outputMode='RGB')
    # Serializing the profile rounds its coefficients.
    np.testing.assert_allclose(duplicate_index.decode(path), np.asarray(expected), atol=1, rtol=0)
    plain = data.astronaut()
    Image.fromarray(plain).save(path, icc_profile=b'invalid')
    np.testing.assert_array_equal(duplicate_index.decode(path), plain)


def test_crop_rechecks_sampling_at_each_strict_difference():
    source = data.astronaut()
    photo = cv2.resize(source, (1800, 1800))
    photo[:512, :512] = source
    # One-pixel stripes lose contrast when sampled between pixel centers.
    region = np.s_[150:240, 150:240]
    photo[region] = (25 + 200 * (np.arange(90) % 2))[None, :, None]
    shifted = cv2.warpAffine(photo, np.float32([[1, 0, .4], [0, 1, .4]]), (1800, 1800))
    resampled = photo.copy()
    resampled[region] = shifted[region]
    other = resampled[30:-40, 50:-50]
    rects = ((50, 30, 1750, 1760), duplicate_vision.bounds(other))
    strict, cleared = duplicate_vision.compare(photo, other, rects, ['crop'])
    assert strict.tags == ['uncertain'] and cleared
    first = duplicate_vision.extract(photo)
    assert duplicate_vision.verify(photo, other, first, duplicate_vision.extract(other)).tags == ['crop']
    cv2.putText(other, 'x', (600, 600), cv2.FONT_HERSHEY_SIMPLEX, .4, (255, 255, 255), 2)
    assert duplicate_vision.verify(photo, other, first, duplicate_vision.extract(other)).tags != ['crop']


@pytest.mark.parametrize('kind', ['deduplicate', 'duplicate_recheck'])
@pytest.mark.parametrize('count,unavailable', [(2, False), (1, False), (1, True)])
def test_running_duplicate_task_cancellation(client, tmp_path, monkeypatch, kind, count, unavailable):
    path = tmp_path / 'input.png'
    Image.new('RGB', (32, 24), 'red').save(path)
    first = importer.import_file(path, {'category': 'twitter', 'tweet_id': '1', 'num': 1,
                                        'user': {'name': 'alice'}})
    with db.connect(True) as conn:
        others = [image(conn) for _ in range(count)]
        if kind == 'duplicate_recheck':
            for other in others:
                fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)',
                            (first, other, duplicate_vision.VERSION))
    task = worker.claim((kind,))
    calls = []

    def compare(a, b, *args, **kwargs):
        calls.append((a, b))
        assert client.post(f"/api/v1/admin/tasks/{task['id']}/cancel").is_success
        if unavailable:
            raise FileNotFoundError(b)

    monkeypatch.setattr(duplicate_index, 'candidates', lambda *args: others)
    monkeypatch.setattr(importer, 'consider_pair', compare)
    worker.execute(task)
    assert calls == [(first, others[0])]
    with db.connect() as conn:
        row = fixture_sql(conn, 'SELECT status,finished_at,download_after FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['status'] == 'cancelled' and row['finished_at'] and row['download_after'] is None
    assert worker.claim((kind,)) is None


def test_backfill_status_separates_images_from_pairs(client):
    with db.connect(True) as conn:
        a, b, c, d = [image(conn) for _ in range(4)]
        db.schedule_deduplication(conn, a, tier='maintenance')
        db.schedule_deduplication(conn, b)
        fixture_sql(conn, """UPDATE tasks SET download_after=now()+interval '1 hour' WHERE image_id=%s""", (a,))
        fixture_sql(conn, """INSERT INTO duplicate_features(image_id,version,rect,points,descriptors)
                    VALUES(%s,%s,'{}','',''),(%s,%s,'{}','','')""",
                    (a, duplicate_vision.FEATURE_VERSION - 1, b, duplicate_vision.FEATURE_VERSION))
        fixture_sql(conn, """INSERT INTO tasks(kind,image_id,status)
                    VALUES ('deduplicate',%s,'done'),('deduplicate',%s,'cancelled')""", (c,d))
    assert worker.claim(('deduplicate',))['image_id'] == b
    endpoint = '/api/v1/admin/duplicates/backfill'
    status = client.get(endpoint).json()
    assert (status['to_index'], status['to_check'], status['deferred']) == (1, 1, 1)
    assert status['rechecks'] == dict(total=0, completed=0, pending=0, deferred=0)
    with db.connect() as conn:
        fixture_sql(conn, """INSERT INTO duplicate_rechecks(a,b,version,retry_at)
                    VALUES(%s,%s,%s,NULL),(%s,%s,%s,NULL),(%s,%s,%s,now()+interval '1 hour')""",
                    (a,b,duplicate_vision.VERSION, a,c,duplicate_vision.VERSION, a,d,duplicate_vision.VERSION))
    status = client.get(endpoint).json()
    assert (status['to_index'], status['to_check'], status['deferred']) == (1, 1, 1)
    assert status['rechecks'] == dict(total=3, completed=0, pending=2, deferred=1)
