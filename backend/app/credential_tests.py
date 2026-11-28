import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

from . import db
from .download_accounts import PLATFORMS, TABLES, mask, snapshot


def check_response(response, platform, authenticated):
    if response.status_code == 429:
        return '平台限流', None
    if response.status_code == 407:
        return '代理认证失败', None
    if not authenticated:
        return ('连接成功' if response.ok and not response.is_redirect else '平台拒绝请求'), None
    status = f'HTTP {response.status_code}'
    if response.is_redirect:
        location = response.headers.get('Location', '').lower()
        if 'challenge' in location or 'checkpoint' in location:
            return '需要额外验证', None
        return ('Cookie 已失效' if 'login' in location else f'无法验证登录身份（{status}，页面重定向）'), None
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
    if data.get('challenge') or data.get('checkpoint_url') or data.get('message') in ('challenge_required', 'checkpoint_required') or 326 in error_codes:
        return '需要额外验证', None
    if response.status_code == 401 or data.get('message') == 'login_required' or error_codes.intersection((32, 89, 215)):
        return 'Cookie 已失效', None
    if response.status_code != 200:
        if error_codes:
            codes = '、'.join(map(str, sorted(error_codes)[:5]))
            return f'平台拒绝请求（{status}，平台错误码 {codes}）', None
        return f'平台拒绝请求（{status}）', None
    if 'json' not in content_type:
        detail = '响应类型为 HTML' if 'text/html' in content_type else '非 JSON 响应'
        return f'无法验证登录身份（{status}，{detail}）', None
    if platform == 'instagram':
        user = data.get('form_data')
        name = user.get('username') if isinstance(user, dict) else None
        field = 'form_data.username'
    else:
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
        field = 'users[0].screen_name'
        name = user.get('screen_name')
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', name):
        return '账号可用', '@' + mask(name)
    return f'无法验证登录身份（{status}，缺少有效的 {field}）', None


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
                url = root + '/api/v1/accounts/edit/web_form_data/'
                headers = {'Accept': '*/*', 'X-IG-App-ID': '936619743392459'}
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


def execute_test(task):
    payload = json.loads(task['payload'])
    kind, identifier = payload['kind'], payload['id']
    authenticated = kind == 'accounts'
    with db.connect() as conn:
        record = conn.execute(f'SELECT * FROM {TABLES[kind]} WHERE id=? AND test_id=?', (identifier, task['id'])).fetchone()
        if not record:
            return
        if authenticated:
            proxy = conn.execute('SELECT url FROM download_proxies WHERE id=?', (record['proxy_id'],)).fetchone()
            credentials = record['cookies'], proxy[0] if proxy else None
            platforms = (record['platform'],)
        else:
            credentials = None, record['url']
            platforms = PLATFORMS
    results = {}
    with tempfile.TemporaryDirectory(dir=db.DATA / 'downloads', prefix='attempt-test-') as temporary:
        directory = Path(temporary)
        snapshot(directory, platforms[0], credentials)
        for platform in platforms:
            results[platform], hint = run_probe(platform, directory, authenticated)
    with db.connect(True) as conn:
        if authenticated and hint:
            conn.execute('UPDATE download_accounts SET hint=? WHERE id=? AND test_id=?', (hint, identifier, task['id']))
        conn.execute(f'UPDATE {TABLES[kind]} SET tested_at=unixepoch(),test_result=? WHERE id=? AND test_id=?',
                     (json.dumps(results), identifier, task['id']))


if __name__ == '__main__':
    print(json.dumps(probe(sys.argv[1], Path(sys.argv[2]), sys.argv[3] == 'account')))
