from postgres_fixture import fixture_sql
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import sqlalchemy as sa
from app import schema as model

from app import db, monitors, worker
from app.download_round import DownloadRound
from test_workflows import client, image

def create(client, **kwargs):
    response = client.post('/api/v1/admin/monitors', json={'platform': 'x', 'username': 'Alice', **kwargs})
    assert response.status_code == 200, response.text
    return response.json()

def get_task(tid):
    with db.connect() as conn:
        return dict(fixture_sql(conn, 'SELECT * FROM tasks WHERE id=%s', (tid,)).fetchone())

def run(monkeypatch, failure=False):
    def download(task):
        if failure:
            raise ValueError('network failure')
    monkeypatch.setattr(worker, 'import_task', download)
    worker.step()

def test_create_deduplicate_and_concurrent_enqueue(client):
    item = create(client)
    assert client.post('/api/v1/admin/monitors', json={'platform':'x','username':'ALICE'}).status_code == 409
    def enqueue(_):
        with db.connect(True) as conn:
            return monitors.enqueue(conn, item['id'])
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert set(pool.map(enqueue, range(20))) == {item['task_id']}
    monitors.schedule_due()
    assert client.get('/api/v1/admin/tasks?kind=monitor').json()['total'] == 1
    db.init()
    assert len(monitors.listing()) == 1
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT 1 FROM settings WHERE key='timezone'").fetchone() is None

def test_monitor_nicknames_by_platform(client):
    create(client)
    create(client, platform='instagram')
    create(client, username='unknown')
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES (1,'已关联人物')")
        conn.executemany(sa.insert(model.Account).values(person_id=1, username='ALICE'), [dict(platform=platform) for platform, in [('x',), ('instagram',)]])
        conn.executemany(sa.insert(model.Post).values(platform='x', author='Alice'), [dict(post_key=post_key, author_name=author_name) for post_key, author_name in [('1', '旧昵称'), ('2', ' 新昵称 '), ('3', ' ')]])
    rows = client.get('/api/v1/admin/monitors').json()
    assert {(row['platform'], row['username']): row['nickname'] for row in rows} == {
        ('x', 'alice'): '新昵称', ('instagram', 'alice'): '已关联人物', ('x', 'unknown'): None,
    }

def test_list_title_refresh(client, ready_accounts):
    from gallery_dl.exception import HttpError
    from app.downloader import refresh_list_title

    create(client, username='i/lists/123')
    task = worker.claim()
    active = DownloadRound(task['id'], task['rounds'])
    api = Mock(root='https://x.com/i/api', headers={'x-twitter-auth-type': 'OAuth2Session'}, features={})
    extractor = SimpleNamespace(user='123', api=api, request=Mock())
    def title():
        return client.get('/api/v1/admin/monitors').json()[0]['nickname']
    assert title() is None
    for list_id, name, expected in [('123', ' 摄影 ', '摄影'), ('123', '街拍', '街拍'), ('123', ' ', '街拍'), ('456', '其他', '街拍')]:
        extractor.request.return_value.json.return_value = {'data': {'list': {'id_str': list_id, 'name': name}}}
        refresh_list_title(extractor, active)
        assert title() == expected
    assert json.loads(extractor.request.call_args.kwargs['params']['variables']) == {'listId': '123'}
    extractor.request.side_effect = HttpError('unavailable')
    refresh_list_title(extractor, active)
    assert title() == '街拍'

def test_success_overlap_backfill_and_failure(client, ready_accounts, monkeypatch):
    monkeypatch.setattr(monitors, 'now', lambda: datetime(2026, 1, 2, tzinfo=timezone.utc))
    item = create(client, start='2026-01-01T00:00:00Z')
    task = worker.claim(('monitor',))
    assert task['id'] == item['task_id'] and task['tier'] == 'bulk'
    assert task['payload']['end'] is None
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET started_at='2026-01-02T00:15:00.123Z' WHERE id=%s", (task['id'],))
    worker.recover_tasks()
    monkeypatch.setattr(monitors, 'now', lambda: datetime(2026, 1, 2, 1, tzinfo=timezone.utc))
    run(monkeypatch)
    row = monitors.listing()[0]
    assert row['progress_at'] == datetime(2026, 1, 2, 0, 15, tzinfo=timezone.utc)
    assert row['next_check_at'] == datetime(2026, 1, 2, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(monitors, 'now', lambda: datetime(2026, 1, 3, tzinfo=timezone.utc))
    monitors.schedule_due()
    tid = monitors.listing()[0]['active_task_id']
    payload = get_task(tid)['payload']
    assert payload['start'] == '2026-01-02T00:10:00Z' and payload['end'] is None
    run(monkeypatch, failure=True)
    assert monitors.listing()[0]['progress_at'] == row['progress_at']
    result = monitors.batch(monitors.Batch(ids=[item['id']], action='download', start='2025-01-01T00:00:00Z'))[0]
    assert result['task_id']
    run(monkeypatch)
    assert monitors.listing()[0]['progress_at'] == row['progress_at']
    assert monitors.listing()[0]['next_check_at'] == datetime(2026, 1, 3, 1, tzinfo=timezone.utc)

def test_pause_resume_cancel_race_and_delete(client, ready_accounts, monkeypatch):
    item = create(client, start='2025-01-01T00:00:00Z')
    task = worker.claim()
    monitors.edit(item['id'], monitors.Edit(paused=True))
    resumed = client.post(f"/api/v1/admin/monitors/{item['id']}/resume",json={}).json()
    worker.execute(task)
    assert monitors.listing()[0]['active_task_id'] == resumed['task_id']
    monitors.edit(item['id'], monitors.Edit(paused=True))
    assert monitors.listing()[0]['progress_at'] is None
    for mode in ['catch_up','new','start']:
        response = monitors.resume(item['id'], monitors.Resume(mode=mode, start='2024-01-01T00:00:00Z'))
        assert get_task(response['task_id'])['tier'] == 'bulk'
        monitors.edit(item['id'], monitors.Edit(paused=True))
    result = monitors.batch(monitors.Batch(ids=[item['id']], action='update'))[0]
    assert get_task(result['task_id'])['payload']['end'] is None
    run(monkeypatch)
    assert monitors.listing()[0]['paused'] == 1
    with db.connect(True) as conn:
        photo = image(conn)
    monitors.batch(monitors.Batch(ids=[item['id']], action='delete'))
    assert not monitors.listing()
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT 1 FROM images WHERE id=%s',(photo,)).fetchone()
    assert client.post(f"/api/v1/admin/tasks/{result['task_id']}/retry", json={}).status_code == 400

@pytest.mark.parametrize('subtype,source,feed', [
    ('monitor_initial', {}, 'tweets'),
    ('monitor_now', {'platform': 'instagram'}, 'posts'),
    ('monitor_scheduled', {'username': 'i/lists/123'}, None),
    ('monitor_backfill', {}, 'media'),
])
def test_monitor_retry_inherits_only_original_checkpoint(client, ready_accounts, monkeypatch, subtype, source, feed):
    item = create(client, **source)
    if subtype != 'monitor_initial':
        run(monkeypatch)
        with db.connect(True) as conn:
            if subtype == 'monitor_backfill':
                legacy = get_task(item['task_id'])['payload'] | dict(mode='backfill', start='2025-01-01T00:00:00Z')
                conn.execute(sa.insert(model.Task).values(kind='monitor', payload=legacy))
            else:
                monitors.enqueue(conn, item['id'], trigger=subtype)
    original = worker.claim(('monitor',))
    assert original['subtype'] == subtype
    active = DownloadRound(original['id'], original['rounds'])
    if active.feeds[0] != feed:
        assert active.next_feed()
    active.checkpoint('page-2')
    original['_account_error'] = 'interrupted'
    worker.execute(original)

    retry_id = client.post(f"/api/v1/admin/tasks/{original['id']}/retry").json()['task_id']
    retry = worker.claim(('monitor',))
    assert retry['id'] == retry_id != original['id']
    resumed = DownloadRound(retry_id, retry['rounds'])
    expected = original['payload'].copy()
    if subtype != 'monitor_backfill':
        started = get_task(original['id'])['started_at'].replace(microsecond=0)
        expected['cursor_started_at'] = started.isoformat().replace('+00:00', 'Z')
    assert resumed.payload == expected
    assert (resumed.feeds[resumed.feed_index], resumed.cursor) == (feed, 'page-2')
    resumed.checkpoint('page-3')
    monkeypatch.setattr(worker, 'import_task', lambda task: None)
    worker.execute(retry)
    with db.connect(True) as conn:
        assert not fixture_sql(conn, 'SELECT 1 FROM download_cursors WHERE task_id=%s', (retry_id,)).fetchone()
        assert fixture_sql(conn, 'SELECT cursor FROM download_cursors WHERE task_id=%s',
                           (original['id'],)).fetchone()[0] == retry['_progress'].cursor
        monitors.enqueue(conn, item['id'])
    assert worker.claim(('monitor',))['_progress'].cursor is None

@pytest.mark.parametrize('keep_cursor', [True, False])
def test_monitor_progress_after_repeated_retries(client, ready_accounts, monkeypatch, keep_cursor):
    create(client, start='2025-01-01T00:00:00Z')
    task = worker.claim(('monitor',))
    first_start = datetime(2025, 1, 2, tzinfo=timezone.utc)
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE tasks SET started_at=%s WHERE id=%s', (first_start, task['id']))
    for cursor in ['page-2', 'page-3' if keep_cursor else None]:
        DownloadRound(task['id'], task['rounds']).checkpoint(cursor)
        task['_account_error'] = 'interrupted'
        worker.execute(task)
        assert monitors.listing()[0]['progress_at'] is None
        retry = client.post(f"/api/v1/admin/tasks/{task['id']}/retry").json()
        task = worker.claim(('monitor',))
        assert task['id'] == retry['task_id']
        assert task['payload']['end'] is None
    monkeypatch.setattr(worker, 'import_task', lambda task: None)
    worker.execute(task)
    expected = first_start if keep_cursor else get_task(task['id'])['started_at'].replace(microsecond=0)
    assert monitors.listing()[0]['progress_at'] == expected


def test_legacy_monitor_preserves_end(client, ready_accounts, monkeypatch):
    item = create(client, start='2025-01-01T00:00:00Z')
    end = '2025-01-02T00:00:00Z'
    with db.connect(True) as conn:
        payload = get_task(item['task_id'])['payload'] | dict(end=end)
        conn.execute(sa.update(model.Task).where(model.Task.id == item['task_id']).values(payload=payload))
    run(monkeypatch, failure=True)
    retry = client.post(f"/api/v1/admin/tasks/{item['task_id']}/retry").json()
    assert get_task(retry['task_id'])['payload'] == payload
    run(monkeypatch)
    assert monitors.listing()[0]['progress_at'] == datetime.fromisoformat(end)


def test_partial_batch_retry_and_recovery(client, ready_accounts, monkeypatch):
    a = create(client)
    b = create(client, username='bob')
    monitors.edit(b['id'], monitors.Edit(paused=True))
    result = monitors.batch(monitors.Batch(ids=[a['id'],b['id'],999],action='update'))
    assert [r['status'] for r in result] == ['conflict','queued','error']
    task = worker.claim()
    worker.recover_tasks()
    assert get_task(task['id'])['status'] == 'queued'
    assert monitors.listing()[1]['progress_at'] is None
    run(monkeypatch, failure=True)
    assert get_task(a['task_id'])['status'] == 'failed'
    assert get_task(result[1]['task_id'])['status'] == 'queued'
    run(monkeypatch)
    assert get_task(result[1]['task_id'])['status'] == 'done'
    response = client.post(f"/api/v1/admin/tasks/{task['id']}/retry",json={})
    assert response.status_code == 200
    child = response.json()['task_id']
    assert get_task(child)['payload'] == task['payload']
    assert response.json()['task'] == {'id': task['id'], 'retry_info': {'count': 1, 'task_ids': [child]}}
    assert client.post(f"/api/v1/admin/tasks/{task['id']}/retry",json={}).json()['conflict']['existing'][0]['id'] == child
    original, = client.get('/api/v1/admin/tasks?kind=monitor&status=failed').json()['items']
    assert original['id'] == task['id'] and original['retry_info'] == response.json()['task']['retry_info']
    run(monkeypatch, failure=True)
    again = client.post(f"/api/v1/admin/tasks/{task['id']}/retry").json()
    assert again['task_id'] != child
    assert again['task']['retry_info'] == {'count': 2, 'task_ids': [again['task_id']]}

def test_delete_during_completion_cannot_update_new_monitor(client, ready_accounts, monkeypatch):
    a = create(client)
    task = worker.claim()
    monitors.batch(monitors.Batch(ids=[a['id']], action='delete'))
    b = create(client)
    monkeypatch.setattr(worker, 'import_task', lambda task: None)
    worker.execute(task)
    assert b['id'] != a['id']
    assert monitors.listing()[0]['last_checked_at'] is None

def test_validation_candidates_interval_and_source_roundtrip(client):
    assert client.post('/api/v1/admin/monitors', json={'platform':'x','username':'alice','interval_minutes':4}).status_code == 422
    assert client.post('/api/v1/admin/monitors', json={'platform':'x','username':'alice','start':'2099-01-01T00:00:00Z'}).status_code == 400
    item = create(client)
    monitors.edit(item['id'], monitors.Edit(interval_minutes=5))
    assert monitors.listing()[0]['interval_minutes'] == 5
    with db.connect(True) as conn:
        photo = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('人物甲') RETURNING id").fetchone()[0]
        fixture_sql(conn, "INSERT INTO accounts(person_id,platform,username) VALUES(%s,'x','ALICE')",(person,))
        post = fixture_sql(conn, 'SELECT post_id FROM sources WHERE image_id=%s',(photo,)).fetchone()[0]
    candidates = client.get('/api/v1/admin/publisher-candidates?q=alice').json()
    assert len(candidates) == 1 and candidates[0]['label'] == '人物甲'
    payload = {'author':'alice','published_at':'2026-01-01T12:34:56+05:45','url':'https://x.com/alice/status/1'}
    assert client.put(f'/api/v1/admin/posts/{post}',json=payload).status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT published_at FROM posts WHERE id=%s',(post,)).fetchone()[0] == datetime(2026, 1, 1, 6, 49, 56, tzinfo=timezone.utc)
    assert client.post('/api/v1/admin/monitors/batch',json={'ids':[item['id']],'action':'backfill','start':''}).status_code == 422
    client.post('/api/v1/logout',json={})
    assert client.get('/api/v1/admin/monitors').status_code == 401


@pytest.mark.parametrize('mode', ['catch_up', 'new', 'start'])
def test_batch_pause_resume_respects_task_state(client, ready_accounts, monkeypatch, mode):
    timestamp = datetime(2026, 1, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(monitors, 'now', lambda: timestamp)
    original_start = '2025-01-01T00:00:00Z'
    running = create(client, start=original_start)
    worker.claim()
    queued = create(client, username='bob', start=original_start)
    untouched = create(client, username='charlie')
    path = '/api/v1/admin/monitors/batch'
    ids = [running['id'], 999, queued['id'], queued['id']]
    paused = client.post(path, json={'action': 'pause', 'ids': ids}).json()
    assert [row['status'] for row in paused] == ['paused', 'error', 'paused']
    assert get_task(running['task_id'])['cancel_requested']
    assert get_task(queued['task_id'])['status'] == 'cancelled'
    assert get_task(untouched['task_id'])['status'] == 'queued'
    body = {'action': 'resume', 'ids': ids, 'mode': mode, 'start': '2024-01-01T00:00:00Z'}
    if mode == 'start':
        assert client.post(path, json=body | {'start': ''}).status_code == 400
        assert all(row['paused'] for row in monitors.listing() if row['id'] in ids)
    resumed = client.post(path, json=body).json()
    assert [row['status'] for row in resumed] == ['resumed', 'error', 'resumed']
    payload = get_task(resumed[2]['task_id'])['payload']
    assert payload['end'] is None
    assert payload['start'] == {'catch_up': original_start, 'new': timestamp.isoformat().replace('+00:00', 'Z'), 'start': body['start']}[mode]
    assert {row['id']: row['paused'] for row in monitors.listing()} == {
        running['id']: 0, queued['id']: 0, untouched['id']: 0,
    }


def test_batch_interval_preserves_schedule_and_partial_results(client):
    a = create(client)
    b = create(client, username='bob')
    untouched = create(client, username='charlie')
    monitors.edit(b['id'], monitors.Edit(paused=True))
    before = {row['id']: row for row in monitors.listing()}
    response = client.post('/api/v1/admin/monitors/batch', json={
        'ids': [a['id'], b['id'], 999, a['id']], 'action': 'interval', 'interval_minutes': 5,
    })
    assert response.status_code == 200
    assert [r['status'] for r in response.json()] == ['updated', 'updated', 'error']
    for row in monitors.listing():
        expected = dict(before[row['id']])
        if row['id'] != untouched['id']:
            expected['interval_minutes'] = 5
        assert row == expected


@pytest.mark.parametrize('value', [None, 4, 5.5])
def test_batch_interval_rejects_invalid_values(client, value):
    item = create(client)
    body = {'ids': [item['id']], 'action': 'interval'}
    if value is not None:
        body['interval_minutes'] = value
    response = client.post('/api/v1/admin/monitors/batch', json=body)
    assert response.status_code == (400 if value is None else 422)
    assert monitors.listing()[0]['interval_minutes'] == 60


@pytest.mark.parametrize(('platform', 'scope'), [('x', {'quoted': True, 'retweets': True}),
                                                 ('instagram', {'tagged': True, 'stories': False})])
def test_batch_scope_only_changes_selected_monitors(client, platform, scope):
    targets = [create(client, username=name, platform=platform) for name in ['alice', 'bob']]
    untouched = create(client, platform='instagram' if platform == 'x' else 'x')
    before = monitors.listing()
    ids = [target['id'] for target in targets]
    path = '/api/v1/admin/monitors/batch'
    for invalid in [{'ids': [*ids, untouched['id']], 'scope': scope}, {'ids': ids},
                    {'ids': [untouched['id']], 'scope': scope}]:
        assert client.post(path, json={'action': 'scope', **invalid}).status_code in (400, 422)
        assert monitors.listing() == before
    response = client.post(path, json={'action': 'scope', 'scope': scope, 'ids': [*ids, 999, ids[0]]})
    assert [(row['id'], row['status']) for row in response.json()] == [(ids[0], 'updated'), (ids[1], 'updated'), (999, 'error')]
    assert monitors.listing() == [row | {'scope': scope} if row['id'] in ids else row for row in before]
    for target in targets:
        assert get_task(target['task_id'])['payload']['scope'] != scope


@pytest.mark.parametrize('host', ['x.com', 'twitter.com', 'www.twitter.com'])
def test_list_monitor_canonicalization_and_scheduling(client, ready_accounts, monkeypatch, host):
    item = create(client, username=f'https://{host}/i/lists/123456/?s=20')
    assert monitors.listing()[0]['username'] == 'i/lists/123456'
    assert get_task(item['task_id'])['payload']['url'] == 'https://x.com/i/lists/123456/'
    assert client.post('/api/v1/admin/monitors', json={'platform': 'x', 'username': 'i/lists/123456'}).status_code == 409
    run(monkeypatch)
    result = monitors.batch(monitors.Batch(ids=[item['id']], action='download', start='2020-01-01T00:00:00Z'))[0]
    assert get_task(result['task_id'])['payload']['url'] == 'https://x.com/i/lists/123456'
    run(monkeypatch)
    monitors.edit(item['id'], monitors.Edit(paused=True))
    resumed = monitors.resume(item['id'], monitors.Resume())
    assert get_task(resumed['task_id'])['payload']['url'] == 'https://x.com/i/lists/123456/'


@pytest.mark.parametrize('platform,username', [('instagram', 'i/lists/123'), ('x', 'i/lists/abc'), ('x', 'https://x.com/i/lists/123/members'), ('x', 'https://evil.com/i/lists/123'), ('x', 'https://x.com/alice/status/123')])
def test_invalid_list_monitors(client, platform, username):
    assert client.post('/api/v1/admin/monitors', json={'platform': platform, 'username': username}).status_code == 400
    assert not monitors.listing()
