import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

import sqlalchemy as sa

from . import schema as model
from . import db
from .download_accounts import Credentials, PLATFORMS, TABLES, mask, pause_account, rate_limited, snapshot


ACCOUNT_FAILURES = {'缺少登录 Cookie', '未登录', 'Cookie 已失效', '需要额外验证', '账号已停用'}


def instagram_identity(html):
    # A home page also contains other people's profiles. Only read the viewer modules.
    modules = {}
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\[\s*"(CurrentUserInitialData|PolarisViewer)"\s*,\s*\[\s*\]\s*,\s*', html):
        try:
            value, _ = decoder.raw_decode(html, match.end())
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            modules[match[1]] = value
    viewer = modules.get('PolarisViewer', {})
    eimu = str(modules.get('CurrentUserInitialData', {}).get('IG_USER_EIMU'))
    if eimu == '0' and viewer.get('id', '') is None and viewer.get('data', '') is None:
        return '未登录', None
    identifier = str(viewer.get('id'))
    if not all(re.fullmatch(r'[1-9][0-9]{0,19}', value) for value in (identifier, eimu)):
        return '无法验证登录身份（HTTP 200，首页缺少有效的登录身份）', None
    user = viewer.get('data')
    name = user.get('username') if isinstance(user, dict) else None
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', name):
        return '账号可用', '@' + mask(name)
    return '账号可用', 'ID ' + mask(identifier)


def check_response(response, platform, authenticated):
    if response.status_code == 429:
        return '平台限流', None
    if response.status_code == 407:
        return '代理认证失败', None
    if not authenticated:
        return ('连接成功' if response.ok and not response.is_redirect else '平台拒绝请求'), None
    status = f'HTTP {response.status_code}'
    if response.is_redirect:
        domains = ('x.com', 'twitter.com') if platform == 'x' else ('instagram.com',)
        target = urlsplit(urljoin('https://' + domains[0], response.headers['Location']))
        if target.scheme == 'https' and any(target.hostname == host or (target.hostname or '').endswith('.' + host) for host in domains):
            parts = target.path.lower().split('/')
            if 'challenge' in parts or 'checkpoint' in parts:
                return '需要额外验证', None
            if 'login' in parts:
                return 'Cookie 已失效', None
        return f'无法验证登录身份（{status}，页面重定向）', None
    content_type = response.headers.get('Content-Type', '').lower()
    data = {}
    if 'json' in content_type:
        try:
            data = response.json()
        except ValueError:
            return f'无法验证平台响应（{status}，JSON 格式无效）', None
    if not isinstance(data, dict):
        return f'无法验证登录身份（{status}，JSON 顶层不是对象）', None
    error_codes = set()
    errors = data.get('errors')
    if isinstance(errors, list):
        for item in errors:
            code = item.get('code') if isinstance(item, dict) else None
            if type(code) is int and 0 <= code <= 9999:
                error_codes.add(code)
    if 88 in error_codes or str(data.get('message', '')).lower().startswith('please wait a few minutes'):
        return '平台限流', None
    if platform == 'x' and 64 in error_codes:
        return '账号已停用', None
    if data.get('challenge') or data.get('checkpoint_url') or data.get('message') in ('challenge_required', 'checkpoint_required') or 326 in error_codes:
        return '需要额外验证', None
    if response.status_code == 401 or data.get('message') == 'login_required' or error_codes.intersection((32, 89, 215)):
        return 'Cookie 已失效', None
    if response.status_code != 200 or (platform == 'instagram' and data.get('status', 'ok') != 'ok'):
        if error_codes:
            codes = '、'.join(map(str, sorted(error_codes)[:5]))
            return f'平台拒绝请求（{status}，平台错误码 {codes}）', None
        return f'平台拒绝请求（{status}）', None
    if platform == 'instagram':
        if 'text/html' not in content_type:
            return f'无法验证登录身份（{status}，首页未返回 HTML）', None
        return instagram_identity(response.text)
    if 'json' not in content_type:
        detail = '响应类型为 HTML' if 'text/html' in content_type else '非 JSON 响应'
        return f'无法验证登录身份（{status}，{detail}）', None
    users = data.get('users')
    if isinstance(users, list) and not users:
        return '未登录', None
    if isinstance(users, list) and len(users) > 1:
        return '无法验证登录身份（返回了多个 X 账号）', None
    user = users[0] if isinstance(users, list) and users and isinstance(users[0], dict) else {}
    if user.get('is_auth_valid') is False:
        return 'Cookie 已失效', None
    if user.get('is_suspended') is True:
        return '账号已停用', None
    if user.get('is_auth_valid') is not True:
        return '无法验证登录身份（缺少有效的 is_auth_valid）', None
    name = user.get('screen_name')
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', name):
        return '账号可用', '@' + mask(name)
    return f'无法验证登录身份（{status}，缺少有效的 users[0].screen_name）', None


def probe(platform, directory, authenticated):
    from .download_transport import install
    proxy = directory / 'proxy.txt'
    install(platform, explicit_proxy=proxy.read_text() if proxy.is_file() else None)
    try:
        root = 'https://x.com' if platform == 'x' else 'https://www.instagram.com'
        if authenticated:
            from gallery_dl import config, extractor
            config.set(('extractor',), 'cookies', str(directory / 'cookies.txt'))
            config.set(('extractor',), 'cookies-update', False)
            config.set(('extractor',), 'netrc', False)
            timeline_path = '/example/media' if platform == 'x' else '/example/posts/'
            profile = extractor.find(root + timeline_path)
            profile.initialize()
            if not profile.cookies_check(profile.cookies_names):
                return '缺少登录 Cookie', None
            session = profile.session
            if platform == 'x':
                url = root + '/i/api/1.1/account/multi/list.json'
                headers = {key: value for key, value in profile.api.headers.items() if value is not None}
            else:
                url = root + '/'
                headers = {'Accept': 'text/html'}
        else:
            session = requests.Session()
            session.trust_env = False
            url = root + '/robots.txt'
            headers = {}
        with session.get(url, headers=headers, allow_redirects=False, timeout=(5, 8), stream=True) as response:
            return check_response(response, platform, authenticated)
    except requests.RequestException as error:
        reason = str(error).lower()
        if '407 proxy authentication' in reason or 'socks5 authentication failed' in reason or 'socks5 authentication methods' in reason:
            return '代理认证失败', None
        return '连接失败', None
    except (ValueError, OSError):
        return '无法验证平台响应', None


def run_probe(platform, directory, authenticated):
    started = time.monotonic()
    try:
        process = subprocess.run([sys.executable, '-m', 'app.credential_tests', platform, str(directory),
                                  'account' if authenticated else 'proxy'], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=15, check=True)
        message, hint = json.loads(process.stdout)
    except subprocess.TimeoutExpired:
        message, hint = '连接超时', None
    except (subprocess.SubprocessError, ValueError, OSError):
        message, hint = '测试失败', None
    return {'message': message, 'milliseconds': round(1000 * (time.monotonic() - started))}, hint


def disable_if_invalid(platform, directory, credentials):
    if credentials.account_id is None:
        return None
    result, _ = run_probe(platform, directory, True)
    reason = result['message']
    if reason == '平台限流' and credentials.rate_limit_minutes:
        rate_limited(credentials)
    if reason in ACCOUNT_FAILURES:
        message = f'下载账号已自动停用（{reason}）'
        with db.connect(True) as conn:
            account = model.DownloadAccount
            proxy = sa.select(model.DownloadProxy.url).where(model.DownloadProxy.id == account.proxy_id).scalar_subquery()
            changed = conn.execute(sa.update(account).where(account.id == credentials.account_id, account.platform == platform,
                                   account.enabled, account.cookies == credentials.cookies, proxy.is_not_distinct_from(credentials.proxy))
                                   .values(enabled=False, tested_at=sa.func.statement_timestamp(), test_id=None,
                                           test_result={platform: result | {'message': message}}))
            if changed.rowcount:
                return message
    return None


def execute_test(task):
    payload = task['payload']
    kind, identifier = payload['kind'], payload['id']
    authenticated = kind == 'accounts'
    with db.connect() as conn:
        table = TABLES[kind]
        record = conn.execute(sa.select(table).where(table.id == identifier, table.test_id == task['id'])).fetchone()
        if not record:
            return
        if authenticated:
            proxy = conn.execute(sa.select(model.DownloadProxy.url).where(model.DownloadProxy.id == record['proxy_id'])).fetchone()
            credentials = Credentials(record['cookies'], proxy[0] if proxy else None)
            platforms = (record['platform'],)
        else:
            credentials = Credentials(None, record['url'])
            platforms = PLATFORMS
    results = {}
    with tempfile.TemporaryDirectory(dir=db.DATA / 'downloads', prefix='attempt-test-') as temporary:
        directory = Path(temporary)
        snapshot(directory, platforms[0], credentials)
        for platform in platforms:
            results[platform], hint = run_probe(platform, directory, authenticated)
    with db.connect(True) as conn:
        if authenticated and hint:
            conn.execute(sa.update(model.DownloadAccount).values(hint=hint).where(model.DownloadAccount.id == identifier, model.DownloadAccount.test_id == task['id']))
        changed = conn.execute(sa.update(table).where(table.id == identifier, table.test_id == task['id'])
                               .values(tested_at=sa.func.statement_timestamp(), test_result=results))
        if changed.rowcount and authenticated and results[platform]['message'] == '平台限流':
            pause_account(conn, identifier, rate_limit=True)


if __name__ == '__main__':
    print(json.dumps(probe(sys.argv[1], Path(sys.argv[2]), sys.argv[3] == 'account')))
