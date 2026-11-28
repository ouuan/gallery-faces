import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from app import credential_tests, db, download_accounts, worker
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
        assert not conn.execute('SELECT * FROM download_rotation').fetchall()
    invalid = client.put(ADMIN + f'/accounts/{account}', data=dict(alias='采集', platform='instagram', proxy_id=proxy,
                         text=json.dumps([dict(domain='.x.com', name='sessionid', value=secret)])))
    assert invalid.status_code == 400 and secret not in invalid.text
    client.put(ADMIN + f'/proxies/{proxy}', data=dict(alias='出口', url='https://new.example:8443'))
    assert client.get(ADMIN + '/accounts').json()[0]['tested_at'] is None
    assert client.get(ADMIN + '/proxies').json()[0]['test_result'] == {}
    cookies, url = download_accounts.select_credentials('instagram')
    assert secret.encode() in cookies and url == 'https://new.example:8443'


def test_use_per_task_round_robin_and_retry(client):
    first = create(client, 'x', 'A', 'Cookie: auth_token=first==; ct0=%2F')
    create(client, 'x', 'B', 'auth_token=second')
    create(client, 'instagram', 'IG', 'sessionid=instagram')
    with db.connect(True) as conn:
        ids = [conn.execute("INSERT INTO tasks(kind) VALUES('download')").lastrowid for _ in range(10)]
    def select(identifier):
        return download_accounts.select_credentials('x', identifier)[0]
    with ThreadPoolExecutor(max_workers=4) as executor:
        allocations = list(executor.map(select, ids))
    assert sum(b'first==' in entry for entry in allocations) == 5
    assert list(map(select, ids)) == allocations
    assert b'instagram' in download_accounts.select_credentials('instagram', ids[0])[0]
    previous = next(identifier for identifier in ids if b'first==' in select(identifier))
    with db.connect(True) as conn:
        conn.execute("UPDATE tasks SET status='failed' WHERE id=?", (previous,))
    assert client.post(ADMIN + f'/tasks/{previous}/retry').status_code == 200
    assert b'second' in select(previous)
    client.delete(ADMIN + f'/credentials/accounts/{first}')
    with pytest.raises(ValueError, match='已停用或删除'):
        select(next(identifier for identifier, value in zip(ids, allocations) if b'first==' in value and identifier != previous))


def test_task_details_show_selected_accounts(client):
    with db.connect(True) as conn:
        task_id = conn.execute("INSERT INTO tasks(kind) VALUES('download')").lastrowid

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
        conn.execute("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
    assert client.post(ADMIN + f'/tasks/{task_id}/retry').status_code == 200
    assert accounts() == []
    replacement = create(client, 'x', '备用', 'auth_token=other')
    download_accounts.select_credentials('x', task_id)
    assert accounts() == [dict(platform='x', id=replacement, alias='备用')]


def test_legacy_migration_once(client):
    content = b'# Netscape HTTP Cookie File\n.x.com\tTRUE\t/\tTRUE\t0\tauth_token\told\n'
    with db.connect(True) as conn:
        conn.execute("DELETE FROM private_config WHERE key='download-accounts:migrated'")
    path = db.DATA / 'cookies' / 'x.txt'
    path.write_bytes(content)
    download_accounts.migrate_cookies()
    assert not path.exists()
    create(client, 'x', 'B', 'auth_token=second')
    client.post(ADMIN + '/cookies/x', files={'file': ('x.txt', content.replace(b'old', b'new'))})
    assert b'new' in download_accounts.select_credentials('x')[0]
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
    (200, 'text/html', b'<html>private</html>', '响应类型为 HTML'),
    (200, 'application/json', b'{"form_data":{}}', '缺少有效的 form_data.username'),
    (200, 'application/json', b'[]', 'JSON 顶层不是对象'),
])
def test_instagram_identity_diagnostics(status, content_type, body, detail):
    response = requests.Response()
    response.status_code = status
    response.headers.update({'Content-Type': content_type, 'Location': '/private?token=secret'})
    response._content = body
    assert credential_tests.check_response(response, 'instagram', True) == (
        f'无法验证登录身份（HTTP {status}，{detail}）', None)


@pytest.mark.parametrize(('platform', 'cookie', 'url', 'body'), [
    ('x', 'auth_token=example', 'https://x.com/i/api/1.1/account/multi/list.json',
     {'users': [{'screen_name': 'alice', 'is_auth_valid': True}]}),
    ('instagram', 'sessionid=example', 'https://www.instagram.com/api/v1/accounts/edit/web_form_data/',
     {'form_data': {'username': 'alice'}}),
])
def test_account_probe_uses_saved_cookie(monkeypatch, tmp_path, platform, cookie, url, body):
    from gallery_dl import config

    cookies = download_accounts.pasted_cookies(cookie, platform)
    download_accounts.snapshot(tmp_path, platform, (cookies, None))

    def send(session, request, **kwargs):
        assert request.url == url
        assert cookie in request.headers['Cookie'].split('; ')
        response = requests.Response()
        response.status_code = 200
        response.headers['Content-Type'] = 'application/json'
        response._content = json.dumps(body).encode()
        return response

    monkeypatch.setattr(requests.Session, 'send', send)
    monkeypatch.setattr('app.download_transport.install', lambda *args, **kwargs: None)
    with config.apply([((), 'extractor', {})]):
        assert credential_tests.probe(platform, tmp_path, True) == ('账号可用', '@a•••e')
