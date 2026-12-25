import io
import os
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

import pytest
import numpy as np
import sqlalchemy as sa
from fastapi import HTTPException
from PIL import Image

from app import db, duplicate_stats, recognition, worker
from app.schema import Person, RecognitionClaim, ReferenceImage, Task
from test_workflows import client, run_deduplication


def picture():
    stream = io.BytesIO()
    Image.new('RGB', (40, 20)).save(stream, 'PNG')
    return stream.getvalue()


def test_submit_poll_cleanup(client, monkeypatch, tmp_path):
    path = '/api/v1/face-recognition'
    rejected = client.post(path, content=b'invalid')
    assert rejected.status_code == 422
    response = client.post(path, content=picture())
    assert response.status_code == 202, response.text
    headers = {'Authorization': 'Bearer ' + response.json()['token']}
    poll = lambda: client.get(path + '/status', headers=headers)
    assert poll().json() == {'status': 'queued'}
    assert client.get(path + '/status').status_code == 404
    assert client.post(path, content=picture()).status_code == 429
    with db.connect() as conn:
        conn.execute(sa.insert(Task).values(kind='import', tier='avatar'))
        conn.execute(sa.update(Task).where(Task.kind == 'recognition').values(created_at=datetime.now(timezone.utc)-timedelta(minutes=2)))
    task = worker.claim()
    assert task['kind'] == 'recognition' and poll().json() == {'status': 'running'}
    class Detector:
        def detect(self, *args, **kwargs):
            kwargs['on_features']()
            return [([2, 4, 4, 6], None)]
    monkeypatch.setattr(recognition, 'Vision', Detector)
    monkeypatch.setattr(recognition, 'candidates', lambda *args, **kwargs: [])
    worker.execute(task)
    assert poll().json() == {'status': 'done', 'duplicates': [], 'duplicates_incomplete': False, 'faces': [{'box':[.05, .2, .1, .3], 'candidates':[]}]}
    assert not list((tmp_path/'recognition-tmp').glob('*/input'))
    assert 'no-store' in poll().headers['cache-control']
    with db.connect() as conn:
        conn.execute(sa.update(Task).where(Task.id == task['id']).values(finished_at=datetime.now(timezone.utc)-timedelta(minutes=6)))
    assert poll().status_code == 410
    recognition.sweep()
    assert not list((tmp_path/'recognition-tmp').iterdir())
    history = client.get('/api/v1/admin/tasks?kind=recognition').json()['items'][0]
    stats = history['result']['duplicate_stats']
    assert stats['counts'] == dict(phash=0, visual_words=0, candidates=0, prefiltered=0, verified=0, missing_features=0)
    assert set(stats['timings_ms']) == {'phash', 'visual_words'}
    timings = history['result']['timings_ms']
    assert set(timings) == {'references', 'image_info', 'models', 'face_detection', 'face_features',
                            'face_matching', 'exact_match', 'image_features', 'candidate_search', 'result_write'}
    assert all(value >= 0 for value in timings.values())


def test_step_timings_accumulate_before_rounding(monkeypatch):
    ticks = iter([0, 750_000, 2_000_000, 2_400_000, 5_000_000])
    monkeypatch.setattr(recognition.time, 'monotonic_ns', lambda: next(ticks))
    timings = recognition.StepTimings()
    for step in ['candidate_load', 'candidate_verify'] * 2:
        timings.step(step)
    assert timings.finish() == {'candidate_load': 1.15, 'candidate_verify': 3.85}


def test_candidate_read_time_excluded_from_decode(monkeypatch):
    ticks = iter([0, 1, 3, 4, 7, 12])
    monkeypatch.setattr(duplicate_stats.time, 'monotonic_ns', lambda: next(ticks) * 1_000_000)
    stats = duplicate_stats.DuplicateStats()
    with stats.collect():
        assert duplicate_stats.decode_candidate(io.BytesIO(b'abc'), lambda f: f.read(1) + f.read()) == b'abc'
    assert stats.result()['timings_ms'] == {'file_read': 5, 'image_decode': 7}


@pytest.mark.parametrize('error,status', [(ValueError, 'failed'), (recognition.DetectionCancelled, 'cancelled')])
def test_interrupted_timings(client, monkeypatch, error, status):
    class Detector:
        def detect(self, *args, **kwargs):
            raise error()

    monkeypatch.setattr(recognition, 'Vision', Detector)
    client.post('/api/v1/face-recognition', content=picture())
    worker.execute(worker.claim())
    history = client.get('/api/v1/admin/tasks?kind=recognition').json()['items'][0]
    assert history['status'] == status
    assert 'duplicate_stats' not in history['result']
    assert set(history['result']['timings_ms']) == {'references', 'image_info', 'models', 'face_detection'}


def test_stale_queue(client, tmp_path):
    token = client.post('/api/v1/face-recognition', content=picture()).json()['token']
    with db.connect() as conn:
        conn.execute(sa.update(RecognitionClaim).values(lease=datetime.now(timezone.utc)-timedelta(seconds=1)))
    assert worker.claim() is None
    recognition.sweep()
    assert client.get('/api/v1/face-recognition/status', headers={'Authorization':'Bearer '+token}).json()['status'] == 'cancelled'
    assert not list((tmp_path/'recognition-tmp').iterdir())


@pytest.mark.parametrize('scope,expected', [([], [1, 2, 3, 4, 5]), ([6, 6, 2], [2, 6]), ([99], [])])
def test_person_scope_before_ranking(client, monkeypatch, scope, expected):
    def embedding(first, second):
        return np.array([first, second] + [0] * 510, dtype=np.float32).tobytes()
    with db.connect() as conn:
        for person_id in range(1, 7):
            conn.execute(sa.insert(Person).values(id=person_id, name=f'人物 {person_id}'))
            conn.execute(sa.insert(ReferenceImage).values(person_id=person_id, embedding=embedding(1, person_id),
                                                        model_version=recognition.MODEL_VERSION))
    class Detector:
        def detect(self, *args, **kwargs):
            return [([2, 4, 4, 6], embedding(1, 0))]
    monkeypatch.setattr(recognition, 'Vision', Detector)
    path = '/api/v1/face-recognition'
    client.cookies.clear()
    assert client.post(path, params={'person_id': 0}, content=picture()).status_code == 422
    response = client.post(path, params={'person_id': scope}, content=picture())
    assert response.status_code == 202, response.text
    worker.execute(worker.claim())
    result = client.get(path + '/status', headers={'Authorization': 'Bearer ' + response.json()['token']}).json()
    assert result['status'] == 'done'
    assert [row['person_id'] for row in result['faces'][0]['candidates']] == expected


@pytest.mark.parametrize('backlog,capacity', [(0,5), (4,3), (16,2)])
def test_atomic_admission(client, backlog, capacity):
    with db.connect() as conn:
        for _ in range(backlog):
            conn.execute(sa.insert(Task).values(kind='detect'))
    def attempt(index):
        try:
            recognition.reserve(f'192.0.2.{index}', str(index))
            return 202
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(8) as executor:
        results = list(executor.map(attempt, range(8)))
    assert sorted(results) == [202]*capacity + [503]*(8-capacity)


def test_allowlist_and_restore(tmp_path, database):
    from app.schema import ReviewBatch
    with db.connect() as conn:
        conn.execute(sa.insert(ReviewBatch).values(id='one', status='ready', instructions='', total=0,
            expires=datetime.now(timezone.utc)+timedelta(minutes=10)))
    media = tmp_path/'media'
    expected = ['images/one', 'downloads/partial-one', 'downloads/ready-two', 'review-exports/one.zip']
    for item in expected + ['downloads/attempt-one', 'review-exports/one.part', 'review-exports/expired.zip', 'recognition-tmp/private', 'unknown/data']:
        path = media/item
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'data')
    (media/'images/link').symlink_to(media/'recognition-tmp/private')
    def invoke(action, root, content=None):
        return subprocess.run([sys.executable, '-m', 'app.backup_files', action], input=content, capture_output=True,
                              env=dict(os.environ, DATA_DIR=str(root)), check=True).stdout
    backup = invoke('export', media)
    with tarfile.open(fileobj=io.BytesIO(backup)) as archive:
        assert sorted(item.name for item in archive if item.isfile()) == sorted(expected)
    invoke('restore', tmp_path/'restored', backup)
    assert all((tmp_path/'restored'/item).read_bytes() == b'data' for item in expected)
    legacy = io.BytesIO()
    with tarfile.open(fileobj=legacy, mode='w') as archive:
        archive.add(media/'unknown', arcname='legacy')
    invoke('restore', tmp_path/'old', legacy.getvalue())
    assert (tmp_path/'old/legacy/data').is_file()


def test_public_duplicates(client, monkeypatch, tmp_path):
    from skimage import data
    from app import importer, duplicate_vision
    from app.schema import Image as Photo, DuplicateFeature, DuplicateDecision, DuplicateCheck

    photo = data.astronaut()
    def add(number, pixels):
        path = tmp_path / f'{number}.png'
        Image.fromarray(pixels).save(path)
        identifier = importer.import_file(path, {'category': 'twitter', 'tweet_id': str(number), 'num': 1,
                                                'date': '2026-01-01', 'user': {'name': 'alice'}})
        run_deduplication(identifier)
        return identifier

    padded = add(1, np.pad(photo, ((20, 50), (10, 25), (0, 0)), constant_values=240))
    exact = add(2, photo)
    crop = add(3, photo[100:409, 57:381])
    pending = add(4, np.rot90(photo))
    unrelated = add(5, data.coffee())
    with db.connect() as conn:
        conn.execute(sa.update(Photo).where(Photo.id != pending).values(detection='done'))
        conn.execute(sa.delete(DuplicateFeature).where(DuplicateFeature.image_id == crop))
        # Force a visual-word collision without changing the stored SIFT descriptors.
        from app.schema import DuplicateWordList
        words = conn.connection.scalar(sa.select(DuplicateWordList.words).where(DuplicateWordList.image_id == exact))
        conn.execute(sa.update(DuplicateWordList).where(DuplicateWordList.image_id == unrelated).values(words=words))

    read = recognition.duplicate_index.pixels
    def tracked(row, local):
        assert row['id'] != unrelated
        return read(row, local)
    monkeypatch.setattr(recognition.duplicate_index, 'pixels', tracked)

    def counts():
        with db.connect() as conn:
            return [conn.connection.scalar(sa.select(sa.func.count()).select_from(table))
                    for table in (Photo, DuplicateFeature, DuplicateDecision, DuplicateCheck)]

    before = counts()
    monkeypatch.setattr(recognition.Vision, '__init__', lambda self: None)
    monkeypatch.setattr(recognition.Vision, 'detect', lambda *args, **kwargs: [])
    for method in ('moving_subject', 'edited_match', 'correct_tone'):
        monkeypatch.setattr(duplicate_vision, method, lambda *a, **k: pytest.fail('unneeded classification'))
    client.cookies.clear()
    path = '/api/v1/face-recognition'
    response = client.post(path + '?person_id=7', content=(tmp_path / '2.png').read_bytes())
    headers = {'Authorization': 'Bearer ' + response.json()['token']}
    task = worker.claim()
    worker.execute(task)
    def poll():
        return client.get(path + '/status', headers=headers).json()
    result = poll()
    with db.connect() as conn:
        record = conn.connection.scalar(sa.select(Task.result).where(Task.id == task['id']))
    timings = record['timings_ms']
    stats = record['duplicate_stats']
    assert 'duplicate_stats' not in result
    assert stats['counts']['candidates'] == 3
    assert stats['counts']['prefiltered'] == 1
    assert stats['counts']['verified'] == 2
    assert stats['counts']['missing_features'] == 1
    assert stats['counts']['visual_words'] == 3
    assert 1 <= stats['counts']['phash'] <= 2
    for parent, keys in {
        'candidate_search': ['phash', 'visual_words'],
        'candidate_load': ['file_read', 'image_decode', 'feature_query', 'feature_decode', 'feature_extract', 'prefilter'],
        'candidate_verify': ['registration', 'ssim'],
    }.items():
        values = [stats['timings_ms'][key] for key in keys]
        assert all(value >= 0 for value in values)
        assert sum(values) <= timings[parent] + .005
    assert {'candidate_load', 'candidate_verify'} <= timings.keys()
    assert 'face_matching' not in timings
    assert 'timings_ms' not in result
    assert result['faces'] == [] and not result['duplicates_incomplete']
    assert [item['image_id'] for item in result['duplicates']] == [exact, crop]
    first, second = result['duplicates']
    assert [source['url'] for source in first['sources']] == ['https://x.com/alice/status/2']
    assert [source['url'] for source in second['sources']] == ['https://x.com/alice/status/3']
    assert client.get('/api/v1/posts/' + second['sources'][0]['key']).status_code == 200
    assert first['ssim'] == 1 and first['alignment'] == [1, 0, 0, 1, 0, 0]
    assert second['alignment'] == pytest.approx([1, 0, 0, 1, -57, -100], abs=1)
    assert client.get(second['image_url']).status_code == 200
    assert counts() == before
    expired, incomplete = recognition.find_duplicates(tmp_path / '2.png', task['id'], deadline=0)
    assert incomplete and [item['image_id'] for item in expired] == [exact]
    with db.connect() as conn:
        conn.execute(sa.update(Photo).where(Photo.id == exact).values(trashed_at=datetime.now(timezone.utc)))
        conn.execute(sa.update(Photo).where(Photo.id == crop).values(detection='pending'))
    assert [item['image_id'] for item in poll()['duplicates']] == [padded]


def test_similarity_without_classification(monkeypatch):
    from skimage import data
    from app import duplicate_vision as vision

    photo = data.astronaut()
    moved = photo.copy()
    moved[175:245, 175:265] = photo[180:250, 185:275]
    first = vision.extract(photo)
    def match(other):
        return vision.verify(photo, other, first, vision.extract(other), similarity_only=True)
    for method in ('edited_match', 'moving_subject', 'correct_tone', 'clipped_content'):
        monkeypatch.setattr(vision, method, lambda *a, **k: pytest.fail('unneeded classification'))
    for other in (moved, np.rot90(moved[:, ::-1]), photo[20:400, 80:500]):
        result = match(other)
        assert result.matrix and result.score > .9 and not result.tags
    assert match(data.coffee()) is None
    monkeypatch.setattr(vision, 'registration', lambda *args: None)
    assert match(photo).score == 1
    assert match(np.pad(photo, ((30, 20), (20, 30), (0, 0)), constant_values=255)).score == 1
    assert match(photo[::-1]) is None
    assert match(moved) is None  # No registration and the direct pixel comparison fails.
