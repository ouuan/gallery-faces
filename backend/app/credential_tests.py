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
    if response.is_redirect:
        location = response.headers.get('Location', '').lower()
        if 'challenge' in location or 'checkpoint' in location:
            return '需要额外验证', None
        return ('Cookie 已失效' if 'login' in location else '无法验证登录身份'), None
    data = response.json() if 'json' in response.headers.get('Content-Type', '') else {}
    if not isinstance(data, dict):
        return '无法验证登录身份', None
    error_codes = {item.get('code') for item in data.get('errors', []) if isinstance(item, dict)}
    if data.get('challenge') or data.get('checkpoint_url') or data.get('message') in ('challenge_required', 'checkpoint_required') or 326 in error_codes:
        return '需要额外验证', None
    if response.status_code == 401 or data.get('message') == 'login_required' or error_codes.intersection((32, 89, 215)):
        return 'Cookie 已失效', None
    if response.status_code != 200:
        return '平台拒绝请求', None
    user = data.get('user') if platform == 'instagram' else data
    name = user.get('username' if platform == 'instagram' else 'screen_name') if isinstance(user, dict) else None
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', name):
        return '账号可用', '@' + mask(name)
    return '无法验证登录身份', None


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
            profile = extractor.find(root + '/example/')
            profile.initialize()
            if not profile.cookies_check(profile.cookies_names):
                return '缺少登录 Cookie', None
            session = profile.session
            if platform == 'x':
                url = root + '/i/api/1.1/account/settings.json'
                headers = {key: value for key, value in profile.api.headers.items() if value is not None}
            else:
                url = root + '/api/v1/accounts/current_user/?edit=true'
                headers = {'X-IG-App-ID': '936619743392459'}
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
