import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from fastapi import HTTPException

from . import db
from .security import cookie_bytes, save_cookie


PLATFORMS = ('x', 'instagram')
TABLES = {'accounts': 'download_accounts', 'proxies': 'download_proxies'}
RESET_TEST = 'test_id=NULL,test_result=NULL,tested_at=NULL'
_recovery_accounts = ContextVar('recovery_accounts', default=None)


def mask(value):
    return value[0] + '•••' + value[-1] if len(value) >= 5 else '•••'


def proxy_hint(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https', 'socks5', 'socks5h') or not parsed.hostname
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment or parsed.port == 0
                or any(char.isspace() or ord(char) < 32 or char == '\\' for char in url)):
            raise ValueError
        return mask(parsed.hostname)
    except ValueError:
        raise HTTPException(400, '代理地址格式无效') from None


def pasted_cookies(text, platform):
    if len(text.encode()) > 1024 * 1024:
        raise ValueError('Cookie 不能超过 1 MiB')
    text = text.strip()
    if text.startswith('['):
        try:
            entries = json.loads(text)
        except (ValueError, RecursionError):
            raise ValueError('Cookie JSON 数组格式无效') from None
    else:
        domain = '.x.com' if platform == 'x' else '.instagram.com'
        entries = []
        for item in re.sub(r'^cookie:\s*', '', text, flags=re.I).split(';'):
            if item.strip():
                name, equal, value = item.strip().partition('=')
                if not equal:
                    raise ValueError('Cookie 字符串需要使用 name=value 格式')
                entries.append(dict(domain=domain, name=name.strip(), value=value))
    lines = ['# Netscape HTTP Cookie File']
    for index, entry in enumerate(entries, 1):
        try:
            domain, name, value = (entry[key] for key in ('domain', 'name', 'value'))
            path = entry.get('path', '/')
            if not all(isinstance(field, str) and not re.search(r'[\x00-\x1f\x7f]', field) for field in (domain, name, value, path)):
                raise ValueError
            if not re.fullmatch(r'\.?[a-zA-Z0-9.-]+', domain) or not re.fullmatch(r"[!#$%&'*+.^_`|~A-Za-z0-9-]+", name):
                raise ValueError
            host_only = entry.get('hostOnly', not domain.startswith('.'))
            secure = entry.get('secure', True)
            http_only = entry.get('httpOnly', False)
            if not all(isinstance(flag, bool) for flag in (host_only, secure, http_only)):
                raise ValueError
            domain = ('' if host_only else '.') + domain.lstrip('.').lower()
            expires = entry.get('expirationDate', entry.get('expires', 0))
            expires = max(0, int(expires))
            fields = (('#HttpOnly_' if http_only else '') + domain, str(not host_only).upper(), path,
                      str(secure).upper(), str(expires), name, value)
            line = '\t'.join(fields)
            cookie_bytes((lines[0] + '\n' + line).encode(), platform)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            raise ValueError(f'第 {index} 个 Cookie 的字段或平台域名无效') from None
        lines.append(line)
    return cookie_bytes(('\n'.join(lines) + '\n').encode(), platform)


def legacy(conn, platform, content):
    conn.execute(f'''INSERT INTO download_accounts(platform,alias,cookies,legacy) VALUES(?,'默认账号',?,1)
        ON CONFLICT(platform,legacy) DO UPDATE SET cookies=excluded.cookies,hint=NULL,{RESET_TEST}''', (platform, content))


def migrate_cookies():
    with db.connect(True) as conn:
        marker = conn.execute("INSERT OR IGNORE INTO private_config VALUES('download-accounts:migrated','1')")
        if marker.rowcount:
            for platform in PLATFORMS:
                path = db.DATA / 'cookies' / f'{platform}.txt'
                if path.is_file():
                    legacy(conn, platform, cookie_bytes(path.read_bytes(), platform))
    for platform in PLATFORMS:
        (db.DATA / 'cookies' / f'{platform}.txt').unlink(missing_ok=True)


def lookup(conn, kind, identifier):
    row = conn.execute(f'SELECT * FROM {TABLES[kind]} WHERE id=?', (identifier,)).fetchone()
    if not row:
        raise HTTPException(404, '记录不存在')
    return row


def listing(conn, kind):
    fields = ('r.platform,r.enabled,r.proxy_id' if kind == 'accounts' else
              '(SELECT count(*) FROM download_accounts a WHERE a.proxy_id=r.id) AS references_count')
    rows = conn.execute(f'''SELECT r.id,r.alias,r.hint,r.tested_at,r.test_result,t.status AS test_status,{fields}
        FROM {TABLES[kind]} r LEFT JOIN tasks t ON t.id=r.test_id ORDER BY r.id''')
    return [dict(row) | {'test_result': json.loads(row['test_result'] or '{}')} for row in rows]


@contextmanager
def recovery_accounts():
    token = _recovery_accounts.set({})
    try:
        yield
    finally:
        _recovery_accounts.reset(token)


def select_credentials(platform, task_id=None):
    recovery = _recovery_accounts.get() if task_id is None else None
    with db.connect(True) as conn:
        binding = conn.execute('SELECT account_id,reassign FROM download_bindings WHERE platform=? AND task_id=?', (platform, task_id)).fetchone()
        if recovery is not None and platform in recovery:
            identifier = recovery[platform]
        elif binding and not binding['reassign']:
            identifier = binding['account_id']
        else:
            previous = binding['account_id'] if binding else None
            selected = conn.execute('''SELECT id FROM download_accounts WHERE platform=? AND enabled
                ORDER BY id IS ?,id<=coalesce((SELECT last_id FROM download_rotation WHERE platform=?),0),id LIMIT 1''',
                (platform, previous, platform)).fetchone()
            identifier = selected[0] if selected else None
            if selected:
                conn.execute('INSERT OR REPLACE INTO download_rotation VALUES(?,?)', (platform, identifier))
            if task_id is not None:
                conn.execute('INSERT OR REPLACE INTO download_bindings VALUES(?,?,?,0)', (task_id, platform, identifier))
            if recovery is not None:
                recovery[platform] = identifier
        if identifier is None:
            return None, None
        row = conn.execute('''SELECT a.cookies,p.url FROM download_accounts a LEFT JOIN download_proxies p ON p.id=a.proxy_id
            WHERE a.id=? AND a.enabled''', (identifier,)).fetchone()
        if not row:
            raise ValueError('绑定账号已停用或删除，请重试任务')
        return tuple(row)


def retry_bindings(conn, task_id, new_id):
    conn.execute('''INSERT OR REPLACE INTO download_bindings SELECT ?,platform,account_id,1
        FROM download_bindings WHERE task_id=?''', (new_id, task_id))
    conn.execute('DELETE FROM download_cursors WHERE task_id=?', (new_id,))


def snapshot(directory, platform, credentials):
    cookies, proxy = credentials
    if cookies:
        save_cookie(directory / 'cookies.txt', cookie_bytes(cookies, platform))
    if proxy:
        save_cookie(directory / 'proxy.txt', proxy.encode())
