import json
import re
from datetime import datetime, timezone
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException

from . import db
from .security import cookie_bytes, save_cookie


PLATFORMS = ('x', 'instagram')
TABLES = {'accounts': 'download_accounts', 'proxies': 'download_proxies'}
RESET_TEST = 'test_id=NULL,test_result=NULL,tested_at=NULL'
_recovery_accounts = ContextVar('recovery_accounts', default=None)


@dataclass(frozen=True, repr=False)
class Credentials:
    cookies: bytes | None
    proxy: str | None
    account_id: int | None = None
    rate_limit_minutes: int = 0


class AccountPaused(Exception):
    def __init__(self, until):
        super().__init__('等待下载账号恢复')
        self.until = until


def pause_account(conn, identifier, *, rate_limit=False):
    duration = 'rate_limit_pause_minutes' if rate_limit else 'round_pause_minutes'
    row = conn.execute(f'''UPDATE download_accounts SET paused_until=greatest(coalesce(paused_until,'-infinity'::timestamptz),statement_timestamp()+({duration} * interval '1 minute'))
        WHERE id=? AND enabled=true AND {duration}>0 RETURNING paused_until''', (identifier,)).fetchone()
    if row:
        return row[0]


def rate_limited(credentials):
    with db.connect(True) as conn:
        until = pause_account(conn, credentials.account_id, rate_limit=True)
    if until:
        raise AccountPaused(until)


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
    conn.execute(f'''INSERT INTO download_accounts(platform,alias,cookies,enabled,legacy) VALUES(?,'默认账号',?,true,1)
        ON CONFLICT(platform,legacy) DO UPDATE SET cookies=excluded.cookies,hint=NULL,{RESET_TEST}''', (platform, content))


def migrate_cookies():
    with db.connect(True) as conn:
        marker = conn.execute("INSERT INTO private_config VALUES('download-accounts:migrated','1') ON CONFLICT DO NOTHING")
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
    fields = ('r.platform,r.enabled,r.proxy_id,r.paused_until,r.round_pause_minutes,r.rate_limit_pause_minutes' if kind == 'accounts' else
              '(SELECT count(*) FROM download_accounts a WHERE a.proxy_id=r.id) AS references_count')
    rows = conn.execute(f'''SELECT r.id,r.alias,r.hint,r.tested_at,r.test_result,t.status AS test_status,{fields}
        FROM {TABLES[kind]} r LEFT JOIN tasks t ON t.id=r.test_id ORDER BY r.id''')
    return [dict(row) | {'test_result': row['test_result'] or {}} for row in rows]


@contextmanager
def recovery_accounts():
    token = _recovery_accounts.set({})
    try:
        yield
    finally:
        _recovery_accounts.reset(token)


ACCOUNT_READY = '''(t.download_platform IS NULL OR coalesce((SELECT a.id IS NULL OR a.enabled=false OR a.paused_until IS NULL OR a.paused_until<=statement_timestamp()
    FROM download_bindings b LEFT JOIN download_accounts a ON a.id=b.account_id
    WHERE b.task_id=t.id AND b.platform=t.download_platform AND b.account_id IS NOT NULL AND b.reassign=false),
    EXISTS(SELECT 1 FROM download_accounts a WHERE a.platform=t.download_platform AND a.enabled=true AND (a.paused_until IS NULL OR a.paused_until<=statement_timestamp()))))'''


def assign_account(conn, platform, task_id, *, required=False):
    binding = conn.execute('SELECT account_id,reassign FROM download_bindings WHERE platform=? AND task_id=?', (platform, task_id)).fetchone()
    if binding and not binding['reassign'] and (binding['account_id'] is not None or not required):
        return binding['account_id']
    conn.execute('INSERT INTO download_rotation VALUES(?,0) ON CONFLICT(platform) DO NOTHING', (platform,))
    last_id = conn.execute('SELECT last_id FROM download_rotation WHERE platform=? FOR UPDATE', (platform,)).fetchone()[0]
    selected = conn.execute('''SELECT id FROM download_accounts WHERE platform=? AND enabled=true AND (paused_until IS NULL OR paused_until<=statement_timestamp())
        ORDER BY id IS NOT DISTINCT FROM ?,id<=?,id LIMIT 1''',
        (platform, binding['account_id'] if binding else None, last_id)).fetchone()
    identifier = selected[0] if selected else None
    if selected:
        conn.execute('INSERT INTO download_rotation VALUES(?,?) ON CONFLICT(platform) DO UPDATE SET last_id=excluded.last_id', (platform, identifier))
    else:
        until = conn.execute('SELECT min(paused_until) FROM download_accounts WHERE platform=? AND enabled=true', (platform,)).fetchone()[0]
        if until or required:
            raise AccountPaused(until)
    if task_id is not None:
        conn.execute('INSERT INTO download_bindings VALUES(?,?,?,false) ON CONFLICT(task_id,platform) DO UPDATE SET account_id=excluded.account_id,reassign=excluded.reassign', (task_id, platform, identifier))
    return identifier


def credentials_for(conn, identifier):
    if identifier is None:
        return Credentials(None, None)
    row = conn.execute('''SELECT a.cookies,p.url,a.paused_until,a.rate_limit_pause_minutes FROM download_accounts a LEFT JOIN download_proxies p ON p.id=a.proxy_id
        WHERE a.id=? AND a.enabled=true''', (identifier,)).fetchone()
    if not row:
        raise ValueError('绑定账号已停用或删除，请重试任务')
    if row['paused_until'] is not None and row['paused_until'] > datetime.now(timezone.utc):
        raise AccountPaused(row['paused_until'])
    return Credentials(row['cookies'], row['url'], identifier, row['rate_limit_pause_minutes'])


def select_credentials(platform, task_id=None):
    recovery = _recovery_accounts.get() if task_id is None else None
    with db.connect(True) as conn:
        if recovery is not None and platform in recovery:
            identifier = recovery[platform]
        else:
            identifier = assign_account(conn, platform, task_id)
            if recovery is not None:
                recovery[platform] = identifier
        return credentials_for(conn, identifier)


def retry_bindings(conn, task_id, new_id):
    conn.execute('''INSERT INTO download_bindings SELECT ?,platform,account_id,true
        FROM download_bindings WHERE task_id=? ON CONFLICT(task_id,platform) DO UPDATE SET account_id=excluded.account_id,reassign=excluded.reassign''', (new_id, task_id))
    conn.execute('DELETE FROM download_cursors WHERE task_id=?', (new_id,))


def snapshot(directory, platform, credentials):
    if credentials.cookies:
        save_cookie(directory / 'cookies.txt', cookie_bytes(credentials.cookies, platform))
    if credentials.proxy:
        save_cookie(directory / 'proxy.txt', credentials.proxy.encode())
