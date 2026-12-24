from postgres_fixture import fixture_sql
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from app import credential_tests, db, download_accounts, worker
from psycopg.types.json import Jsonb as jsonb
from test_workflows import client


ADMIN = '/api/v1/admin'


def create(client, platform, alias, value, **fields):
    response = client.post(ADMIN + '/accounts', data=dict(platform=platform, alias=alias, text=value, **fields))
    assert response.status_code == 200
    return response.json()['id']


def test_write_only_and_independent_tests(client, monkeypatch):
    address = 'socks5h://classified-user:classified-password@private-proxy.example:1080'
    secret = 'private-cookie-value=='
    proxy = client.post(ADMIN + '/proxies', data={'alias': '出口', 'url': address}).json()['id']
    account = create(client, 'instagram', '采集', json.dumps([dict(domain='.instagram.com', name='sessionid', value=secret)]), proxy_id=proxy)
    path = ADMIN + f'/credentials/proxies/{proxy}'
    assert client.delete(path).status_code == 409
    assert client.post(path + '/test').json() == client.post(path + '/test').json()
    probes = []

    def probe(platform, directory, authenticated):
        probes.append((platform, authenticated))
        assert (directory / 'proxy.txt').read_text() == address
        assert (directory / 'cookies.txt').exists() == authenticated
        if authenticated:
            assert secret in (directory / 'cookies.txt').read_text()
        return {'message': '账号可用' if authenticated else '连接成功', 'milliseconds': 5}, '@p•••e' if authenticated else None

    monkeypatch.setattr(credential_tests, 'run_probe', probe)
    worker.execute(worker.claim(('credential_test',)))
    client.post(ADMIN + f'/credentials/accounts/{account}/test')
    worker.execute(worker.claim(('credential_test',)))
    assert probes == [('x', False), ('instagram', False), ('instagram', True)]
    assert client.get(ADMIN + '/accounts').json()[0]['hint'] == '@p•••e'
    assert client.get(ADMIN + '/proxies').json()[0]['test_result']['x']['message'] == '连接成功'
    for endpoint in ('/tasks', '/settings', '/accounts', '/proxies'):
        response = client.get(ADMIN + endpoint)
        assert all(part not in response.text for part in (secret, 'classified-', 'private-proxy.example'))
    assert not client.get(ADMIN + '/accounts').json()[0]['test_result'].get('x')
    with db.connect() as conn:
        assert not fixture_sql(conn, 'SELECT * FROM download_rotation').fetchall()
    invalid = client.put(ADMIN + f'/accounts/{account}', data=dict(alias='采集', platform='instagram', proxy_id=proxy,
                         text=json.dumps([dict(domain='.x.com', name='sessionid', value=secret)])))
    assert invalid.status_code == 400 and secret not in invalid.text
    client.put(ADMIN + f'/proxies/{proxy}', data=dict(alias='出口', url='https://new.example:8443'))
    assert client.get(ADMIN + '/accounts').json()[0]['tested_at'] is None
    assert client.get(ADMIN + '/proxies').json()[0]['test_result'] == {}
    credentials = download_accounts.select_credentials('instagram')
    assert secret.encode() in credentials.cookies and credentials.proxy == 'https://new.example:8443'


def test_edit_preserves_switch_and_cooldown(client):
    identifier = create(client, 'x', 'A', 'auth_token=secret')
    path = ADMIN + f'/accounts/{identifier}'
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE download_accounts SET paused_until=TIMESTAMPTZ '2100-01-01 00:00:00+00' WHERE id=%s", (identifier,))
    assert client.patch(path, json={'enabled': False}).status_code == 200
    assert client.put(path, data={'platform': 'x', 'alias': 'B'}).status_code == 200
    record, = client.get(ADMIN + '/accounts').json()
    assert record['alias'] == 'B' and not record['enabled']
    assert client.patch(path, json={'enabled': True}).status_code == 200
    record, = client.get(ADMIN + '/accounts').json()
    assert record['enabled'] and datetime.fromisoformat(record['paused_until'].replace('Z', '+00:00')) == datetime(2100, 1, 1, tzinfo=timezone.utc)


def test_use_per_task_round_robin_and_retry(client):
    first = create(client, 'x', 'A', 'Cookie: auth_token=first==; ct0=%2F')
    create(client, 'x', 'B', 'auth_token=second')
    create(client, 'instagram', 'IG', 'sessionid=instagram')
    urls = [f'https://x.com/user{i}' for i in range(10)]
    ids = [row['task_id'] for row in client.post(ADMIN + '/import', json={'urls': urls}).json()]

    def select(identifier):
        return download_accounts.select_credentials('x', identifier).cookies
    with ThreadPoolExecutor(max_workers=4) as executor:
        allocations = list(executor.map(select, ids))
    assert sum(b'first==' in entry for entry in allocations) == 5
    assert list(map(select, ids)) == allocations
    assert b'instagram' in download_accounts.select_credentials('instagram', ids[0]).cookies
    previous = next(identifier for identifier in ids if b'first==' in select(identifier))
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='failed' WHERE id=%s", (previous,))
    assert client.post(ADMIN + f'/tasks/{previous}/retry').json()['ok']
    assert b'second' in select(previous)
    client.delete(ADMIN + f'/credentials/accounts/{first}')
    with pytest.raises(ValueError, match='已停用或删除'):
        select(next(identifier for identifier, value in zip(ids, allocations) if b'first==' in value and identifier != previous))


def test_first_available_account_serves_queue_head(client, monkeypatch):
    first = create(client, 'x', 'A', 'auth_token=first')
    second = create(client, 'x', 'B', 'auth_token=second')
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE download_accounts SET paused_until=statement_timestamp()+interval '1 hour'")
    urls = ['https://x.com/' + name for name in ('alice', 'bob', 'carol', 'dave')]
    ids = [row['task_id'] for row in client.post(ADMIN + '/import', json={'urls': urls}).json()]
    ordered = list(reversed(client.get(ADMIN + '/tasks').json()['items']))
    assert all(row['download_accounts'] == [] and row['stage'] == '等待可用下载账号' for row in ordered)
    ranks = [row['queue_rank_at'] for row in ordered]
    assert worker.claim() is None
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE download_accounts SET paused_until=NULL WHERE id=%s', (second,))
    monkeypatch.setattr(worker, 'import_task', lambda task: None)
    for expected in ids[:2]:
        task = worker.claim()
        assert task['id'] == expected and task['rounds'] == 1 and task['_credentials'].account_id == second
        worker.execute(task)
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE download_accounts SET enabled=false WHERE id=%s', (second,))
    worker.recover_tasks()
    assert worker.claim() is None
    with db.connect(True) as conn:
        waiting = fixture_sql(conn, "SELECT id,queue_rank_at,rounds,started_at,round_started_at FROM tasks WHERE status='queued' ORDER BY id").fetchall()
        assert list(map(tuple, waiting)) == [(identifier, rank, 0, None, None) for identifier, rank in zip(ids[2:], ranks[2:])]
        fixture_sql(conn, 'UPDATE download_accounts SET paused_until=NULL WHERE id=%s', (first,))
    for expected in ids[2:]:
        task = worker.claim()
        assert task['id'] == expected and task['rounds'] == 1
        worker.execute(task)


def test_unbound_monitor_waits_before_its_first_round(client):
    account = create(client, 'x', 'A', 'auth_token=first')
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE download_accounts SET paused_until=statement_timestamp()+interval '1 hour'")
        task_id = fixture_sql(conn, 'INSERT INTO tasks(kind,payload) VALUES(%s,%s) RETURNING id',
                               ('monitor', jsonb({'url': 'https://x.com/alice'}))).fetchone()[0]
    assert worker.claim() is None
    row, = client.get(ADMIN + '/tasks').json()['items']
    assert row['download_accounts'] == [] and row['stage'] == '等待可用下载账号'
    assert row['rounds'] == 0 and row['started_at'] is None
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE download_accounts SET paused_until=NULL')
    task = worker.claim()
    assert task['id'] == task_id and task['_credentials'].account_id == account


@pytest.mark.parametrize(('reason', 'disabled'), [
    ('Cookie 已失效', True), ('需要额外验证', True), ('账号已停用', True), ('未登录', True), ('缺少登录 Cookie', True),
    ('账号可用', False), ('平台限流', False), ('代理认证失败', False), ('连接超时', False), ('平台拒绝请求（HTTP 403）', False),
])
def test_download_failure_checks_only_the_bound_account(client, monkeypatch, reason, disabled):
    proxy = client.post(ADMIN + '/proxies', data={'alias': '出口', 'url': 'http://proxy.example'}).json()['id']
    first = create(client, 'x', 'A', 'auth_token=shared', proxy_id=proxy)
    other = create(client, 'x', 'B', 'auth_token=shared', proxy_id=proxy)
    with db.connect(True) as conn:
        task_id = fixture_sql(conn, 'INSERT INTO tasks(kind,payload) VALUES(%s,%s) RETURNING id',
                               ('download', jsonb({'url': 'https://x.com/alice'}))).fetchone()[0]
    process = MagicMock(returncode=16)
    process.poll.return_value = 16
    monkeypatch.setattr(worker.subprocess, 'Popen', lambda *args, **kwargs: process)
    process.__enter__.return_value = process

    def probe(platform, directory, authenticated):
        assert platform == 'x' and authenticated
        assert 'shared' in (directory / 'cookies.txt').read_text()
        assert (directory / 'proxy.txt').read_text() == 'http://proxy.example'
        return {'message': reason, 'milliseconds': 3}, None

    monkeypatch.setattr(credential_tests, 'run_probe', probe)
    worker.execute(worker.claim(('download',)))
    with db.connect() as conn:
        status, error = fixture_sql(conn, 'SELECT status,error FROM tasks WHERE id=%s', (task_id,)).fetchone()
    accounts = {row['id']: row for row in client.get(ADMIN + '/accounts').json()}
    assert status == ('queued' if reason == '平台限流' else 'failed') and accounts[other]['enabled']
    assert bool(accounts[first]['enabled']) != disabled
    if disabled:
        assert reason in error and '自动停用' in error
        assert accounts[first]['test_result']['x']['message'] == error
        assert client.post(ADMIN + f'/tasks/{task_id}/retry').status_code == 200
        assert download_accounts.select_credentials('x', task_id).account_id == other
    elif reason == '平台限流':
        assert datetime.fromisoformat(accounts[first]['paused_until'].replace('Z', '+00:00')) > datetime.now(timezone.utc) and error is None
    else:
        assert '下载失败' in error and accounts[first]['tested_at'] is None


@pytest.mark.parametrize('changed', ['cookies', 'proxy'])
def test_failed_check_preserves_updated_credentials(client, monkeypatch, tmp_path, changed):
    proxy = client.post(ADMIN + '/proxies', data={'alias': '出口', 'url': 'http://old.example'}).json()['id']
    identifier = create(client, 'x', 'A', 'auth_token=old', proxy_id=proxy)
    credentials = download_accounts.select_credentials('x')
    download_accounts.snapshot(tmp_path, 'x', credentials)

    def probe(*args):
        if changed == 'cookies':
            response = client.put(ADMIN + f'/accounts/{identifier}', data=dict(platform='x', alias='A', text='auth_token=new', proxy_id=proxy))
        else:
            response = client.put(ADMIN + f'/proxies/{proxy}', data=dict(alias='出口', url='http://new.example'))
        assert response.status_code == 200
        return {'message': 'Cookie 已失效', 'milliseconds': 1}, None

    monkeypatch.setattr(credential_tests, 'run_probe', probe)
    assert credential_tests.disable_if_invalid('x', tmp_path, credentials) is None
    account, = client.get(ADMIN + '/accounts').json()
    assert account['enabled'] and account['tested_at'] is None


@pytest.mark.parametrize(('result', 'minutes'), [('done', 1), ('yield', 2), ('limited', 15)])
def test_round_pauses_and_resumes_account(client, monkeypatch, result, minutes):
    account = create(client, 'x', 'A', 'auth_token=first')
    record, = client.get(ADMIN + '/accounts').json()
    assert (record['round_pause_minutes'], record['rate_limit_pause_minutes']) == (1, 15)
    if result == 'yield':
        assert client.put(ADMIN + f'/accounts/{account}', data=dict(platform='x', alias='A', round_pause_minutes=2)).status_code == 200
    with db.connect(True) as conn:
        task_id = fixture_sql(conn, 'INSERT INTO tasks(kind,payload) VALUES(%s,%s) RETURNING id',
                               ('download', jsonb({'url': 'https://x.com/alice'}))).fetchone()[0]

    def download(*args, env, **kwargs):
        if result == 'limited':
            Path(env['GALLERY_FACES_RATE_LIMIT_REPORT']).touch()
        process = MagicMock(returncode={'done': 0, 'yield': 75, 'limited': 76}[result])
        process.__enter__.return_value = process
        process.poll.return_value = process.returncode
        return process

    monkeypatch.setattr(worker.subprocess, 'Popen', download)
    worker.execute(worker.claim(('download',)))
    with db.connect() as conn:
        status, after, stalled = fixture_sql(conn, 'SELECT status,download_after,stalled_rounds FROM tasks WHERE id=%s', (task_id,)).fetchone()
        until, now, enabled = fixture_sql(conn, 'SELECT paused_until,statement_timestamp(),enabled FROM download_accounts WHERE id=%s', (account,)).fetchone()
    assert enabled and minutes * 60 - 2 <= (until - now).total_seconds() <= minutes * 60
    assert status == ('done' if result == 'done' else 'queued')
    assert after == (None if result == 'done' else until)
    assert stalled == (1 if result == 'yield' else 0)
    assert worker.claim(('download',)) is None
    with pytest.raises(download_accounts.AccountPaused) as paused:
        download_accounts.select_credentials('x')
    assert paused.value.until == until
    other = create(client, 'x', 'B', 'auth_token=second')
    assert download_accounts.select_credentials('x').account_id == other
    with pytest.raises(download_accounts.AccountPaused):
        download_accounts.select_credentials('x', task_id)
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE download_accounts SET paused_until=statement_timestamp() WHERE id=%s', (account,))
    assert download_accounts.select_credentials('x', task_id).account_id == account
    if result != 'done':
        assert worker.claim(('download',))['id'] == task_id


@pytest.mark.parametrize(('platform', 'status', 'body', 'limited'), [
    ('x', 429, {}, True), ('x', 200, {'errors': [{'code': 88}]}, True),
    ('instagram', 401, {'message': 'Please wait a few minutes before you try again.'}, True),
    ('instagram', 401, {'message': 'login_required'}, False), ('x', 503, {}, False),
])
def test_download_rate_limit_signals(platform, status, body, limited):
    from app.download_transport import is_rate_limited
    response = requests.Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    response._content = json.dumps(body).encode()
    assert is_rate_limited(response, platform, False) == limited


def test_bulk_pause_settings_preserve_individual_values(client):
    first = create(client, 'x', 'A', 'auth_token=first', rate_limit_pause_minutes=9)
    second = create(client, 'x', 'B', 'auth_token=second')
    create(client, 'x', 'C', 'auth_token=third')
    endpoint = ADMIN + '/accounts/batch/pauses'
    assert client.patch(endpoint, json=dict(ids=[first, second], round_pause_minutes=0)).status_code == 200
    assert client.patch(endpoint, json=dict(ids=[first, 999], rate_limit_pause_minutes=3)).status_code == 404
    assert client.patch(endpoint, json=dict(ids=[first], round_pause_minutes=-1)).status_code == 422
    assert client.patch(endpoint, json=dict(ids=[first])).status_code == 422
    assert [(item['round_pause_minutes'], item['rate_limit_pause_minutes']) for item in client.get(ADMIN + '/accounts').json()] == [(0, 9), (0, 15), (1, 15)]
    assert download_accounts.select_credentials('x').rate_limit_minutes == 9
    assert download_accounts.select_credentials('x').rate_limit_minutes == 15


def test_task_details_show_selected_accounts(client):
    task_id = client.post(ADMIN + '/import', json={'urls': ['https://x.com/alice']}).json()[0]['task_id']

    def accounts():
        items = client.get(ADMIN + '/tasks', params={'kind': 'download'}).json()['items']
        return next(item['download_accounts'] for item in items if item['id'] == task_id)

    assert accounts() == []
    account = create(client, 'x', '采集', 'auth_token=secret')
    download_accounts.select_credentials('x', task_id)
    download_accounts.select_credentials('instagram', task_id)
    anonymous = dict(platform='instagram', id=None, alias=None)
    assert accounts() == [anonymous, dict(platform='x', id=account, alias='采集')]
    client.delete(ADMIN + f'/credentials/accounts/{account}')
    assert accounts() == [anonymous, dict(platform='x', id=account, alias=None)]
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='failed' WHERE id=%s", (task_id,))
    assert client.post(ADMIN + f'/tasks/{task_id}/retry').json()['ok']
    assert accounts() == []
    replacement = create(client, 'x', '备用', 'auth_token=other')
    download_accounts.select_credentials('x', task_id)
    assert accounts() == [dict(platform='x', id=replacement, alias='备用')]


def test_legacy_migration_once(client):
    content = b'# Netscape HTTP Cookie File\n.x.com\tTRUE\t/\tTRUE\t0\tauth_token\told\n'
    with db.connect(True) as conn:
        fixture_sql(conn, "DELETE FROM private_config WHERE key='download-accounts:migrated'")
    path = db.DATA / 'cookies' / 'x.txt'
    path.write_bytes(content)
    download_accounts.migrate_cookies()
    assert not path.exists()
    create(client, 'x', 'B', 'auth_token=second')
    client.post(ADMIN + '/cookies/x', files={'file': ('x.txt', content.replace(b'old', b'new'))})
    assert b'new' in download_accounts.select_credentials('x').cookies
    client.delete(ADMIN + '/cookies/x')
    download_accounts.migrate_cookies()
    assert [row['alias'] for row in client.get(ADMIN + '/accounts').json()] == ['B']


@pytest.mark.parametrize(('scheme', 'remote_dns'), [('socks5', False), ('socks5h', True)])
def test_explicit_socks_routing(monkeypatch, scheme, remote_dns):
    import socket
    import socks
    import urllib3.util.connection
    from app.download_transport import install
    monkeypatch.setenv('HTTPS_PROXY', 'http://ambient.invalid:99')
    monkeypatch.setenv('NO_PROXY', '*')
    monkeypatch.setattr(requests.Session, 'send', requests.Session.send)
    monkeypatch.setattr(urllib3.util.connection, 'create_connection', urllib3.util.connection.create_connection)
    resolutions = []

    def resolve(host, port, **kwargs):
        resolutions.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', port))]

    class Connected(Exception):
        pass

    def stop(destination, **options):
        assert destination == ('x.com' if remote_dns else '1.1.1.1', 443)
        assert (options['proxy_addr'], options['proxy_port'], options['proxy_rdns']) == ('localhost', 1080, remote_dns)
        raise Connected

    monkeypatch.setattr(socks, 'create_connection', stop)
    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    install('x', explicit_proxy=f'{scheme}://localhost:1080')
    with pytest.raises(Connected):
        requests.get('https://x.com/')
    assert resolutions == ([] if remote_dns else ['x.com'])


@pytest.mark.parametrize(('status', 'body', 'message'), [
    (200, {'users': [{'screen_name': 'privateusername', 'is_auth_valid': True}]}, '账号可用'),
    (200, {'users': [{'screen_name': 'privateusername', 'is_auth_valid': False}]}, 'Cookie 已失效'),
    (200, {'users': []}, '未登录'), (200, {'users': [{}, {}]}, '无法验证登录身份（返回了多个 X 账号）'),
    (200, {}, '无法验证登录身份（缺少有效的 is_auth_valid）'), (401, {}, 'Cookie 已失效'),
    (403, {'errors': [{'code': 326}]}, '需要额外验证'), (429, {}, '平台限流'),
    (403, {'errors': [{'code': 64}]}, '账号已停用'), (401, {'errors': [{'code': 88}]}, '平台限流'),
    (403, {'errors': [{'code': 353, 'message': 'private'}]}, '平台拒绝请求（HTTP 403，平台错误码 353）')])
def test_authenticated_response(status, body, message):
    response = requests.Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    response._content = json.dumps(body).encode()
    actual, hint = credential_tests.check_response(response, 'x', True)
    assert actual == message and hint == ('@p•••e' if message == '账号可用' else None)


@pytest.mark.parametrize(('status', 'content_type', 'body', 'detail'), [
    (302, 'text/html', b'', '页面重定向'),
    (200, 'text/html', b'<html>private</html>', '首页缺少有效的登录身份'),
    (200, 'application/json', b'{"user":{"username":"alice"}}', '首页未返回 HTML'),
    (200, 'application/json', b'[]', 'JSON 顶层不是对象'),
])
def test_instagram_identity_diagnostics(status, content_type, body, detail):
    response = requests.Response()
    response.status_code = status
    response.headers.update({'Content-Type': content_type, 'Location': '/private?token=secret'})
    response._content = body
    assert credential_tests.check_response(response, 'instagram', True) == (
        f'无法验证登录身份（HTTP {status}，{detail}）', None)


@pytest.mark.parametrize(('location', 'reason'), [
    ('/accounts/login/?next=/', 'Cookie 已失效'), ('https://www.instagram.com/challenge/', '需要额外验证'),
    ('/maintenance?next=/login', '无法验证登录身份（HTTP 302，页面重定向）'),
    ('https://proxy.example/login', '无法验证登录身份（HTTP 302，页面重定向）'),
])
def test_account_redirect_diagnosis(location, reason):
    response = requests.Response()
    response.status_code = 302
    response.headers['Location'] = location
    assert credential_tests.check_response(response, 'instagram', True) == (reason, None)


def instagram_home(viewer, eimu='123456'):
    modules = [['CurrentUserInitialData', [], {'IG_USER_EIMU': eimu}],
               ['PolarisViewer', [], viewer]]
    return '<script type="application/json">' + json.dumps({'define': modules}) + '</script>'


@pytest.mark.parametrize('html', [
    instagram_home({'id': '12345', 'data': {'username': 'alice'}}, '0'),
    instagram_home({'id': None, 'data': None}),
    instagram_home({'id': None}, '0'),
    '["PolarisViewer",[],{"id":"12345","data":{"username":"alice"}}]',
    '["CurrentUserInitialData",[],{"IG_USER_EIMU":"0"}],["PolarisViewer",[],{',
])
def test_incomplete_instagram_identity_is_inconclusive(html):
    message, hint = credential_tests.instagram_identity(html)
    assert message.startswith('无法验证登录身份') and hint is None
    assert message not in credential_tests.ACCOUNT_FAILURES


@pytest.mark.parametrize(('platform', 'cookie', 'url', 'status', 'body', 'expected'), [
    ('x', 'auth_token=example', 'https://x.com/i/api/1.1/account/multi/list.json', 200,
     {'users': [{'screen_name': 'alice', 'is_auth_valid': True}]}, ('账号可用', '@a•••e')),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 200,
     instagram_home({'id': '12345', 'data': {'username': 'alice'}}), ('账号可用', '@a•••e')),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 200,
     instagram_home({'id': 12345, 'data': None}), ('账号可用', 'ID 1•••5')),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 200,
     instagram_home({'id': None, 'data': None}, '0'), ('未登录', None)),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 200,
     '<script>{"user":{"id":"12345","username":"someone"}}</script>',
     ('无法验证登录身份（HTTP 200，首页缺少有效的登录身份）', None)),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 403,
     instagram_home({'id': '12345', 'data': {'username': 'alice'}}), ('平台拒绝请求（HTTP 403）', None)),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 403,
     {'message': 'challenge_required'}, ('需要额外验证', None)),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 403,
     {'message': 'login_required'}, ('Cookie 已失效', None)),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/', 403,
     {'message': 'Please wait a few minutes'}, ('平台限流', None)),
])
def test_account_probe_uses_saved_cookie(monkeypatch, tmp_path, platform, cookie, url, status, body, expected):
    from gallery_dl import config

    cookies = download_accounts.pasted_cookies(cookie, platform)
    download_accounts.snapshot(tmp_path, platform, download_accounts.Credentials(cookies, None))
    requests_sent = []

    def send(session, request, **kwargs):
        requests_sent.append(request.url)
        assert request.url == url
        assert kwargs['allow_redirects'] is False
        assert cookie in request.headers['Cookie'].split('; ')
        response = requests.Response()
        response.status_code = status
        response._content_consumed = True
        if isinstance(body, str):
            response.headers['Content-Type'] = 'text/html; charset=utf-8'
            response._content = body.encode()
        else:
            response.headers['Content-Type'] = 'application/json'
            response._content = json.dumps(body).encode()
        return response

    monkeypatch.setattr(requests.Session, 'send', send)
    monkeypatch.setattr('app.download_transport.install', lambda *args, **kwargs: None)
    with config.apply([((), 'extractor', {})]):
        assert credential_tests.probe(platform, tmp_path, True) == expected
    assert requests_sent == [url]
