import json
from typing import Literal

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from . import db, download_accounts as accounts
from .security import cookie_bytes


Platform = Literal['x', 'instagram']
Kind = Literal['accounts', 'proxies']


class TestResult(BaseModel):
    message: str
    milliseconds: int


class Entry(BaseModel):
    id: int
    alias: str
    hint: str | None
    tested_at: int | None
    test_status: str | None
    test_result: dict[str, TestResult]


class DownloadAccount(Entry):
    paused_until: int
    platform: Platform
    enabled: bool
    proxy_id: int | None


class Proxy(Entry):
    references_count: int


def alias_value(value):
    value = value.strip()
    if not value or len(value) > 80 or not value.isprintable():
        raise HTTPException(400, '请输入 1 至 80 个字符的别名')
    return value


def account_form(platform: Platform = Form(), alias: str = Form(), enabled: bool | None = Form(None),
                 proxy_id: int | None = Form(None), file: UploadFile | None = File(None), text: str | None = Form(None)):
    if file and text:
        raise HTTPException(400, '请选择一种 Cookie 输入方式')
    try:
        cookies = None
        if file:
            cookies = cookie_bytes(file.file.read(1024 * 1024 + 1), platform)
        elif text:
            cookies = accounts.pasted_cookies(text, platform)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    return platform, alias_value(alias), enabled, proxy_id, cookies


def save_account(conn, identifier, form):
    platform, alias, enabled, proxy_id, cookies = form
    if proxy_id is not None:
        accounts.lookup(conn, 'proxies', proxy_id)
    if identifier is None:
        if not cookies:
            raise HTTPException(400, '请上传或粘贴 Cookie')
        return conn.execute('INSERT INTO download_accounts(platform,alias,enabled,proxy_id,cookies) VALUES(?,?,coalesce(?,1),?,?)', form).lastrowid
    previous = accounts.lookup(conn, 'accounts', identifier)
    if previous['platform'] != platform:
        raise HTTPException(400, '账号平台不可更改')
    if cookies or proxy_id != previous['proxy_id']:
        conn.execute(f'UPDATE download_accounts SET {accounts.RESET_TEST} WHERE id=?', (identifier,))
    if cookies:
        conn.execute('UPDATE download_accounts SET cookies=?,hint=NULL WHERE id=?', (cookies, identifier))
    conn.execute('UPDATE download_accounts SET alias=?,enabled=coalesce(?,enabled),proxy_id=? WHERE id=?', (alias, enabled, proxy_id, identifier))
    return identifier


def routes(admin):
    router = APIRouter(prefix='/api/v1/admin', dependencies=[Depends(admin)])

    @router.get('/accounts', response_model=list[DownloadAccount])
    def list_accounts():
        with db.connect() as conn:
            return accounts.listing(conn, 'accounts')

    @router.post('/accounts')
    def create_account(form=Depends(account_form)):
        with db.connect(True) as conn:
            return {'id': save_account(conn, None, form)}

    @router.put('/accounts/{identifier}')
    def update_account(identifier: int, form=Depends(account_form)):
        with db.connect(True) as conn:
            return {'id': save_account(conn, identifier, form)}

    @router.patch('/accounts/{identifier}')
    def set_enabled(identifier: int, enabled: bool = Body(embed=True)):
        with db.connect(True) as conn:
            accounts.lookup(conn, 'accounts', identifier)
            conn.execute('UPDATE download_accounts SET enabled=? WHERE id=?', (enabled, identifier))
        return {'enabled': enabled}

    @router.get('/proxies', response_model=list[Proxy])
    def list_proxies():
        with db.connect() as conn:
            return accounts.listing(conn, 'proxies')

    @router.post('/proxies')
    def create_proxy(alias: str = Form(), url: str = Form()):
        if len(url) > 2048:
            raise HTTPException(400, '代理地址过长')
        with db.connect(True) as conn:
            return {'id': conn.execute('INSERT INTO download_proxies(alias,url,hint) VALUES(?,?,?)',
                                       (alias_value(alias), url, accounts.proxy_hint(url))).lastrowid}

    @router.put('/proxies/{identifier}')
    def update_proxy(identifier: int, alias: str = Form(), url: str | None = Form(None)):
        with db.connect(True) as conn:
            accounts.lookup(conn, 'proxies', identifier)
            conn.execute('UPDATE download_proxies SET alias=? WHERE id=?', (alias_value(alias), identifier))
            if url is not None:
                if len(url) > 2048:
                    raise HTTPException(400, '代理地址过长')
                conn.execute(f'UPDATE download_proxies SET url=?,hint=?,{accounts.RESET_TEST} WHERE id=?', (url, accounts.proxy_hint(url), identifier))
                conn.execute(f'UPDATE download_accounts SET {accounts.RESET_TEST} WHERE proxy_id=?', (identifier,))
            return {'id': identifier}

    @router.delete('/credentials/{kind}/{identifier}')
    def delete_credential(kind: Kind, identifier: int):
        with db.connect(True) as conn:
            accounts.lookup(conn, kind, identifier)
            if kind == 'proxies' and conn.execute('SELECT 1 FROM download_accounts WHERE proxy_id=?', (identifier,)).fetchone():
                raise HTTPException(409, '请先解除关联账号的代理绑定')
            conn.execute(f'DELETE FROM {accounts.TABLES[kind]} WHERE id=?', (identifier,))
        return {'ok': True}

    @router.post('/credentials/{kind}/{identifier}/test', status_code=202)
    def test_credential(kind: Kind, identifier: int):
        with db.connect(True) as conn:
            record = accounts.lookup(conn, kind, identifier)
            if conn.execute("SELECT 1 FROM tasks WHERE id=? AND status IN ('queued','running')", (record['test_id'],)).fetchone():
                return {'task_id': record['test_id']}
            payload = json.dumps({'kind': kind, 'id': identifier})
            task_id = conn.execute("INSERT INTO tasks(kind,payload,tier) VALUES('credential_test',?,'single')", (payload,)).lastrowid
            conn.execute(f'UPDATE {accounts.TABLES[kind]} SET test_id=? WHERE id=?', (task_id, identifier))
            return {'task_id': task_id}

    return router
