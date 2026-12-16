from concurrent.futures import ThreadPoolExecutor

import pytest

from app import monitors, worker
from app.download_round import DownloadRound
from test_monitors import create, get_task
from test_workflows import client


IMPORT = '/api/v1/admin/import'
BATCH = '/api/v1/admin/monitors/batch'
ALICE = 'https://x.com/alice'
START = '2025-01-01T00:00:00Z'
END = '2025-02-01T00:00:00Z'


def choice(ids, replace):
    return dict(confirmed_ids=ids, replace_ids=replace)


@pytest.mark.parametrize('start,end', [('', ''), (START, ''), ('', END), (START, END)])
def test_one_time_download(client, start, end):
    a = create(client, start=START, scope={'quoted': True}, hashtags=['#A'])
    b = create(client, username='i/lists/123', scope={'retweets': True}, hashtags=['#B'])
    ids = [a['id'], b['id']]
    body = dict(ids=ids, action='download', start=start, end=end)
    for invalid in [dict(start=START, end=START), dict(start=END, end=START), dict(end='invalid')]:
        assert client.post(BATCH, json=body | invalid).status_code == 400
    before = monitors.listing()
    rows = client.post(BATCH, json=body).json()
    assert monitors.listing() == before
    for row, source, subtype in zip(rows, [a, b], ['account', 'list']):
        task = get_task(row['task_id'])
        assert (task['kind'], task['subtype'], task['tier']) == ('download', subtype, 'bulk')
        payload = task['payload']
        assert (payload['start'], payload['end']) == (start or None, end or None)
        original = get_task(source['task_id'])['payload']
        assert all(payload[key] == original[key] for key in ('scope', 'hashtags'))
        conflict, = client.post(IMPORT, json=dict(urls=[original['url']])).json()
        assert conflict['conflict']['existing'][0]['id'] == task['id']
    for action in ['pause', 'resume', 'delete']:
        client.post(BATCH, json=dict(ids=ids, action=action))
        assert all(get_task(row['task_id'])['status'] == 'queued' for row in rows)


def test_partial_resolution_and_stale_ids(client):
    urls = ['https://twitter.com/Alice/?x=1', ALICE, 'https://instagram.com/p/AbC', 'https://x.com/bob']
    first, duplicate, post, bob = client.post(IMPORT, json=dict(urls=urls)).json()
    assert duplicate['status'] == 'duplicate'
    results = client.post(IMPORT, json=dict(urls=urls, start=START, hashtags=['#Live'])).json()
    assert [row['status'] for row in results] == ['conflict', 'duplicate', 'duplicate', 'conflict']
    assert results[2]['task_id'] == post['task_id']
    a, b = create(client), create(client, username='bob')
    old = first['task_id']
    body = dict(ids=[a['id'], b['id']], action='download')
    conflicts = client.post(BATCH, json=body).json()
    assert [row['status'] for row in conflicts] == ['conflict', 'conflict']
    another, = client.post(IMPORT, json=dict(urls=[ALICE], resolutions={ALICE: choice([old], [])})).json()
    stale = choice([old], [old])
    rows = client.post(BATCH, json=body | dict(resolutions={
        str(a['id']): stale, str(b['id']): choice([bob['task_id']], [bob['task_id']]),
    })).json()
    ids = [old, another['task_id']]
    assert [row['id'] for row in rows[0]['conflict']['existing']] == ids
    assert get_task(old)['status'] == 'queued'
    assert get_task(bob['task_id'])['status'] == 'cancelled'
    result, = client.post(IMPORT, json=dict(urls=[ALICE], resolutions={ALICE: choice(ids, [old])})).json()
    assert result['status'] == 'queued'
    assert get_task(old)['status'] == 'cancelled'
    assert get_task(another['task_id'])['status'] == 'queued'


def test_concurrent_monitor_creation(client):
    def submit(_):
        return client.post('/api/v1/admin/monitors', json=dict(platform='x', username='Alice'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(submit, range(4)))
    assert sorted(response.status_code for response in responses) == [200, 409, 409, 409]
    assert all(r.json()['detail'] == '该发布者已在监控列表中' for r in responses if r.status_code == 409)


def test_concurrent_submission(client):
    def submit(index):
        urls = [ALICE, 'https://x.com/bob']
        return client.post(IMPORT, json=dict(urls=urls if index % 2 else urls[::-1])).json()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, range(6)))
    for url in [ALICE, 'https://x.com/bob']:
        rows = [item for result in results for item in result if item['value'] == url]
        queued, = [item for item in rows if item['status'] == 'queued']
        assert all(item == queued or item['conflict']['existing'][0]['id'] == queued['task_id'] for item in rows)


@pytest.mark.parametrize('restart', [False, True])
def test_monitor_replacement(client, ready_accounts, restart):
    a = create(client, start=START)
    original = worker.claim(('monitor',))
    DownloadRound(original['id'], original['rounds']).checkpoint('old')
    body = dict(ids=[a['id']], action='update')
    old = a['task_id']
    for resolutions in [{}, {str(a['id']): choice([old], [])}]:
        conflict = client.post(BATCH, json=body | dict(resolutions=resolutions)).json()[0]['conflict']
        assert conflict['kind'] == 'monitor' and conflict['existing'][0]['status'] == 'running'
        assert conflict['requested']['end'] is conflict['existing'][0]['end'] is None
    body['resolutions'] = {str(a['id']): choice([old], [old])}
    new = client.post(BATCH, json=body).json()[0]['task_id']
    assert get_task(old)['cancel_requested']
    before, = monitors.listing()
    assert before['active_task_id'] == new
    assert client.post(BATCH, json=body).json()[0]['conflict']['existing'][0]['id'] == new
    monitors.schedule_due()
    if restart:
        worker.recover_tasks()
    else:
        original['_account_error'] = 'interrupted'
        worker.execute(original)
    assert get_task(old)['status'] == 'cancelled'
    assert monitors.listing() == [before]
    task = worker.claim(('monitor',))
    assert task['id'] == new and task['_progress'].cursor is None


@pytest.mark.parametrize('kind', ['monitor', 'download'])
def test_retry_replacement_uses_failed_checkpoint(client, ready_accounts, kind):
    if kind == 'monitor':
        source = create(client, start=START)
        url, request = BATCH, dict(ids=[source['id']], action='update')
    else:
        url, request = IMPORT, dict(urls=[ALICE])
        client.post(url, json=request | dict(start=START))
    failed = worker.claim((kind,))
    DownloadRound(failed['id'], failed['rounds']).checkpoint('failed-page')
    failed['_account_error'] = 'interrupted'
    worker.execute(failed)
    old = client.post(url, json=request).json()[0]['task_id']
    path = f"/api/v1/admin/tasks/{failed['id']}/retry"
    conflict = client.post(path).json()['conflict']
    assert conflict['requested']['id'] == failed['id']
    assert conflict['requested']['start'] == START
    assert get_task(failed['id'])['retry_info'] is None
    assert client.post(path, json=dict(resolution=choice([old], [old]))).json()['ok']
    assert get_task(old)['status'] == 'cancelled'
    retry = worker.claim((kind,))
    expected = failed['payload'].copy()
    if kind == 'monitor':
        started = get_task(failed['id'])['started_at'].replace(microsecond=0)
        expected['cursor_started_at'] = started.isoformat().replace('+00:00', 'Z')
    assert retry['payload'] == expected
    assert DownloadRound(retry['id'], retry['rounds']).cursor == 'failed-page'
