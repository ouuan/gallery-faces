import json
import re
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from . import db
from .security import cookie_bytes, save_cookie


PLATFORMS = ('x', 'instagram')
TABLES = {'accounts': model.DownloadAccount, 'proxies': model.DownloadProxy}
RESET_TEST = dict(test_id=None, test_result=None, tested_at=None)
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
    account = model.DownloadAccount
    duration = account.rate_limit_pause_minutes if rate_limit else account.round_pause_minutes
    until = sa.func.statement_timestamp() + duration * timedelta(minutes=1)
    row = conn.execute(sa.update(account).where(account.id == identifier, account.enabled, duration > 0)
                       .values(paused_until=sa.func.greatest(account.paused_until, until)).returning(account.paused_until)).fetchone()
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
    account = model.DownloadAccount
    statement = pg_insert(account).values(platform=platform, alias='默认账号', cookies=content, enabled=True, legacy=1)
    conn.execute(statement.on_conflict_do_update(index_elements=[account.platform, account.legacy],
                 set_=dict(cookies=statement.excluded.cookies, hint=None, **RESET_TEST)))


def migrate_cookies():
    with db.connect(True) as conn:
        marker = pg_insert(model.PrivateConfig).values(key='download-accounts:migrated', value='1').on_conflict_do_nothing()
        if conn.connection.scalar(marker.returning(model.PrivateConfig.key)) is not None:
            for platform in PLATFORMS:
                path = db.DATA / 'cookies' / f'{platform}.txt'
                if path.is_file():
                    legacy(conn, platform, cookie_bytes(path.read_bytes(), platform))
    for platform in PLATFORMS:
        (db.DATA / 'cookies' / f'{platform}.txt').unlink(missing_ok=True)


def lookup(conn, kind, identifier):
    row = conn.session.get(TABLES[kind], identifier)
    if not row:
        raise HTTPException(404, '记录不存在')
    return row


def listing(conn, kind):
    record = TABLES[kind]
    account = model.DownloadAccount
    fields = ((account.platform, account.enabled, account.proxy_id, account.paused_until,
               account.round_pause_minutes, account.rate_limit_pause_minutes) if kind == 'accounts' else
              (sa.select(sa.func.count()).where(account.proxy_id == record.id).scalar_subquery().label('references_count'),))
    rows = conn.execute(sa.select(record.id, record.alias, record.hint, record.tested_at, record.test_result,
                                  model.Task.status.label('test_status'), *fields)
                        .outerjoin(model.Task, model.Task.id == record.test_id).order_by(record.id))
    return [dict(row) | {'test_result': row['test_result'] or {}} for row in rows]


@contextmanager
def recovery_accounts():
    token = _recovery_accounts.set({})
    try:
        yield
    finally:
        _recovery_accounts.reset(token)


def account_ready(task):
    account, binding = model.DownloadAccount, model.DownloadBinding
    available = sa.or_(account.paused_until.is_(None), account.paused_until <= sa.func.statement_timestamp())
    bound = (sa.select(sa.or_(account.id.is_(None), ~account.enabled, available))
             .select_from(binding).outerjoin(account, account.id == binding.account_id)
             .where(binding.task_id == task.id, binding.platform == task.download_platform,
                    binding.account_id.is_not(None), ~binding.reassign).correlate(task).scalar_subquery())
    free = sa.select(account.id).where(account.platform == task.download_platform, account.enabled, available).correlate(task).exists()
    return sa.or_(task.download_platform.is_(None), sa.func.coalesce(bound, free))


def assign_account(conn, platform, task_id, *, required=False):
    binding = conn.execute(
        sa.select(model.DownloadBinding.account_id, model.DownloadBinding.reassign).where(
            model.DownloadBinding.platform == platform, model.DownloadBinding.task_id == task_id
        )
    ).fetchone()
    if binding and not binding['reassign'] and (binding['account_id'] is not None or not required):
        return binding['account_id']
    conn.execute(pg_insert(model.DownloadRotation).values(platform=platform, last_id=0).on_conflict_do_nothing(index_elements=[model.DownloadRotation.platform]))
    rotation, account = model.DownloadRotation, model.DownloadAccount
    last_id = conn.connection.scalar(sa.select(rotation.last_id).where(rotation.platform == platform).with_for_update())
    selected = conn.execute(sa.select(account.id).where(account.platform == platform, account.enabled,
                       sa.or_(account.paused_until.is_(None), account.paused_until <= sa.func.statement_timestamp()))
                       .order_by(account.id.is_not_distinct_from(binding['account_id'] if binding else None),
                                 account.id <= last_id, account.id).limit(1)).fetchone()
    identifier = selected[0] if selected else None
    if selected:
        conn.execute(sa.update(rotation).where(rotation.platform == platform).values(last_id=identifier))
    else:
        until = conn.execute(
            sa.select(sa.func.min(model.DownloadAccount.paused_until)).where(
                model.DownloadAccount.platform == platform, model.DownloadAccount.enabled.is_(True)
            )
        ).fetchone()[0]
        if until or required:
            raise AccountPaused(until)
    if task_id is not None:
        statement = pg_insert(model.DownloadBinding).values(task_id=task_id, platform=platform, account_id=identifier, reassign=False)
        conn.execute(statement.on_conflict_do_update(index_elements=['task_id', 'platform'], set_=dict(account_id=identifier, reassign=False)))
    return identifier


def credentials_for(conn, identifier):
    if identifier is None:
        return Credentials(None, None)
    row = conn.execute(
        sa.select(
            model.DownloadAccount.cookies,
            model.DownloadProxy.url,
            model.DownloadAccount.paused_until,
            model.DownloadAccount.rate_limit_pause_minutes,
        )
        .select_from(model.DownloadAccount)
        .outerjoin(model.DownloadProxy, model.DownloadProxy.id == model.DownloadAccount.proxy_id)
        .where(model.DownloadAccount.id == identifier, model.DownloadAccount.enabled.is_(True))
    ).fetchone()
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
    binding = model.DownloadBinding
    source = sa.select(sa.literal(new_id), binding.platform, binding.account_id, sa.true()).where(binding.task_id == task_id)
    statement = pg_insert(binding).from_select(['task_id', 'platform', 'account_id', 'reassign'], source)
    conn.execute(statement.on_conflict_do_update(index_elements=[binding.task_id, binding.platform],
                 set_=dict(account_id=statement.excluded.account_id, reassign=True)))
    conn.execute(sa.delete(model.DownloadCursor).where(model.DownloadCursor.task_id == new_id))


def snapshot(directory, platform, credentials):
    if credentials.cookies:
        save_cookie(directory / 'cookies.txt', cookie_bytes(credentials.cookies, platform))
    if credentials.proxy:
        save_cookie(directory / 'proxy.txt', credentials.proxy.encode())
