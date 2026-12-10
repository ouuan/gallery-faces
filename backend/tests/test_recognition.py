import io
import os
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from PIL import Image

from app import db, recognition, worker
from app.schema import RecognitionClaim, Task
from test_workflows import client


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
            return [([2, 4, 4, 6], None)]
    monkeypatch.setattr(recognition, 'Vision', Detector)
    monkeypatch.setattr(recognition, 'candidates', lambda *args, **kwargs: [])
    worker.execute(task)
    assert poll().json() == {'status': 'done', 'faces': [{'box':[.05, .2, .1, .3], 'candidates':[]}]}
    assert not list((tmp_path/'recognition-tmp').glob('*/input'))
    assert 'no-store' in poll().headers['cache-control']
    with db.connect() as conn:
        conn.execute(sa.update(Task).where(Task.id == task['id']).values(finished_at=datetime.now(timezone.utc)-timedelta(minutes=6)))
    assert poll().status_code == 410
    recognition.sweep()
    assert not list((tmp_path/'recognition-tmp').iterdir())


def test_stale_queue(client, tmp_path):
    token = client.post('/api/v1/face-recognition', content=picture()).json()['token']
    with db.connect() as conn:
        conn.execute(sa.update(RecognitionClaim).values(lease=datetime.now(timezone.utc)-timedelta(seconds=1)))
    assert worker.claim() is None
    recognition.sweep()
    assert client.get('/api/v1/face-recognition/status', headers={'Authorization':'Bearer '+token}).json()['status'] == 'cancelled'
    assert not list((tmp_path/'recognition-tmp').iterdir())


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
