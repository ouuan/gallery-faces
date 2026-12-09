from typing import Annotated, Literal
from datetime import datetime

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

import sqlalchemy as sa

from . import schema as model
from . import db, download_accounts as accounts
from .security import cookie_bytes


Platform = Literal['x', 'instagram']
Kind = Literal['accounts', 'proxies']
PauseMinutes = Annotated[int, Field(ge=0, le=10080)]


class BatchPauseSettings(BaseModel):
    ids: set[int] = Field(min_length=1, max_length=1000)
    round_pause_minutes: PauseMinutes | None = None
    rate_limit_pause_minutes: PauseMinutes | None = None


class TestResult(BaseModel):
    message: str
    milliseconds: int


class Entry(BaseModel):
    id: int
    alias: str
    hint: str | None
    tested_at: datetime | None
    test_status: str | None
    test_result: dict[str, TestResult]


class DownloadAccount(Entry):
    round_pause_minutes: PauseMinutes
    rate_limit_pause_minutes: PauseMinutes
    paused_until: datetime | None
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
                 round_pause_minutes: PauseMinutes | None = Form(None), rate_limit_pause_minutes: PauseMinutes | None = Form(None),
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
    return platform, alias_value(alias), enabled, proxy_id, cookies, round_pause_minutes, rate_limit_pause_minutes


def save_account(conn, identifier, form):
    platform, alias, enabled, proxy_id, cookies, round_minutes, limit_minutes = form
    if proxy_id is not None:
        accounts.lookup(conn, 'proxies', proxy_id)
    if identifier is None:
        if not cookies:
            raise HTTPException(400, '请上传或粘贴 Cookie')
        account = model.DownloadAccount(platform=platform, alias=alias, enabled=True if enabled is None else enabled,
                                        proxy_id=proxy_id, cookies=cookies)
        conn.session.add(account)
    else:
        account = accounts.lookup(conn, 'accounts', identifier)
        if account.platform != platform:
            raise HTTPException(400, '账号平台不可更改')
        if cookies or proxy_id != account.proxy_id:
            account.test_id = account.test_result = account.tested_at = None
        if cookies:
            account.cookies, account.hint = cookies, None
        if enabled is not None:
            account.enabled = enabled
        account.alias, account.proxy_id = alias, proxy_id
    if round_minutes is not None:
        account.round_pause_minutes = round_minutes
    if limit_minutes is not None:
        account.rate_limit_pause_minutes = limit_minutes
    conn.session.flush()
    return account.id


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
            accounts.lookup(conn, 'accounts', identifier).enabled = enabled
        return {'enabled': enabled}

    @router.patch('/accounts/batch/pauses')
    def batch_pauses(body: BatchPauseSettings):
        if body.round_pause_minutes is None and body.rate_limit_pause_minutes is None:
            raise HTTPException(422, '请填写至少一项暂停时长')
        with db.connect(True) as conn:
            updated = conn.execute(sa.update(model.DownloadAccount).where(model.DownloadAccount.id.in_(body.ids))
                                   .values(**body.model_dump(exclude={'ids'}, exclude_none=True)))
            if updated.rowcount != len(body.ids):
                raise HTTPException(404, '所选账号已变更，请刷新列表')
        return {'updated': updated.rowcount}

    @router.get('/proxies', response_model=list[Proxy])
    def list_proxies():
        with db.connect() as conn:
            return accounts.listing(conn, 'proxies')

    @router.post('/proxies')
    def create_proxy(alias: str = Form(), url: str = Form()):
        if len(url) > 2048:
            raise HTTPException(400, '代理地址过长')
        with db.connect(True) as conn:
            proxy = model.DownloadProxy(alias=alias_value(alias), url=url, hint=accounts.proxy_hint(url))
            conn.session.add(proxy)
            conn.session.flush()
            return {'id': proxy.id}

    @router.put('/proxies/{identifier}')
    def update_proxy(identifier: int, alias: str = Form(), url: str | None = Form(None)):
        with db.connect(True) as conn:
            proxy = accounts.lookup(conn, 'proxies', identifier)
            proxy.alias = alias_value(alias)
            if url is not None:
                if len(url) > 2048:
                    raise HTTPException(400, '代理地址过长')
                proxy.url, proxy.hint = url, accounts.proxy_hint(url)
                proxy.test_id = proxy.test_result = proxy.tested_at = None
                conn.execute(sa.update(model.DownloadAccount).where(model.DownloadAccount.proxy_id == identifier).values(**accounts.RESET_TEST))
            return {'id': identifier}

    @router.delete('/credentials/{kind}/{identifier}')
    def delete_credential(kind: Kind, identifier: int):
        with db.connect(True) as conn:
            record = accounts.lookup(conn, kind, identifier)
            if kind == 'proxies' and conn.execute(sa.select(sa.literal(1)).select_from(model.DownloadAccount).where(model.DownloadAccount.proxy_id == identifier)).fetchone():
                raise HTTPException(409, '请先解除关联账号的代理绑定')
            conn.session.delete(record)
        return {'ok': True}

    @router.post('/credentials/{kind}/{identifier}/test', status_code=202)
    def test_credential(kind: Kind, identifier: int):
        with db.connect(True) as conn:
            record = accounts.lookup(conn, kind, identifier)
            if conn.execute(sa.select(sa.literal(1)).select_from(model.Task).where(model.Task.id == record.test_id, model.Task.status.in_(['queued', 'running']))).fetchone():
                return {'task_id': record.test_id}
            payload = {'kind': kind, 'id': identifier}
            task_id = conn.execute(sa.insert(model.Task).values(kind='credential_test', payload=payload, tier='single').returning(model.Task.id)).fetchone()[0]
            record.test_id = task_id
            return {'task_id': task_id}

    return router
