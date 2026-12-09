from postgres_fixture import fixture_sql
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app import db
from test_workflows import client


ADMIN = '/api/v1/admin/announcements'
PUBLIC = '/api/v1/announcements'
BODY = {'title': '站点更新', 'content': '发布内容\n第二行'}


def test_order_and_history(client):
    with db.connect(True) as conn:
        for title, day in [('第二条', '02'), ('第一条', '01'), ('第三条', '02')]:
            fixture_sql(conn, 'INSERT INTO announcements(title,content,published_at) VALUES(%s,%s,%s)',
                         (title, '历史内容', f'2025-01-{day}T12:00:00Z'))
    first, second, third = client.get(PUBLIC).json()
    assert [item['title'] for item in (first, second, third)] == ['第一条', '第二条', '第三条']
    replacement = client.post(f"{ADMIN}/{first['id']}/replace", json=BODY)
    assert replacement.status_code == 201
    latest = replacement.json()
    assert latest['id'] > third['id'] and latest['published_at'] > first['published_at']
    assert datetime.fromisoformat(latest['published_at']).utcoffset() == timedelta(0)
    assert client.post(f"{ADMIN}/{second['id']}/archive").is_success
    assert [item['id'] for item in client.get(PUBLIC).json()] == [third['id'], latest['id']]
    history = {item['id']: item for item in client.get(ADMIN).json()}
    original = history[first['id']]
    assert original.pop('archived_at') and original == first
    assert history[second['id']]['archived_at'] and latest['archived_at'] is None


def test_validation_and_permissions(client):
    for key in BODY:
        assert client.post(ADMIN, json={**BODY, key: ' \n '}).status_code == 422
    client.cookies.clear()
    assert client.get(PUBLIC).json() == []
    assert client.get(ADMIN).status_code == 401
    for path in [ADMIN, ADMIN + '/1/replace', ADMIN + '/1/archive']:
        assert client.post(path, json=BODY).status_code == 401


def test_concurrent_replace_and_rollback(client):
    original = client.post(ADMIN, json=BODY).json()
    replace = f"{ADMIN}/{original['id']}/replace"
    with db.connect(True) as conn:
        fixture_sql(conn, "ALTER TABLE announcements ADD CONSTRAINT refuse_title CHECK (title <> '失败')")
    try:
        with pytest.raises(IntegrityError, match='refuse_title'):
            client.post(replace, json={**BODY, 'title': '失败'})
        assert client.get(ADMIN).json() == [original]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda title: client.post(replace, json={**BODY, 'title': title}), ['新版一', '新版二']))
        assert sorted(result.status_code for result in results) == [201, 409]
        assert len(client.get(ADMIN).json()) == 2
        assert len(client.get(PUBLIC).json()) == 1
    finally:
        with db.connect(True) as conn:
            fixture_sql(conn, 'ALTER TABLE announcements DROP CONSTRAINT refuse_title')
