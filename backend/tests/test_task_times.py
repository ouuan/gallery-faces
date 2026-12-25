from postgres_fixture import fixture_sql
from datetime import datetime

import pytest

from app import db, worker
from test_workflows import client


def record(client):
    return client.get("/api/v1/admin/tasks").json()["items"][0]


def test_cleanup_completed_tasks(database):
    with db.connect() as conn:
        fixture_sql(conn, """
            INSERT INTO tasks(kind, status, created_at, finished_at)
            SELECT kind, status, now() - interval '10 days', now() - age
            FROM (VALUES
                ('detect', 'done', interval '7 days 1 minute'),
                ('rematch', 'done', interval '8 days'),
                ('detect', 'done', interval '6 days 23 hours 59 minutes'),
                ('rematch', 'done', NULL),
                ('detect', 'failed', interval '8 days'),
                ('rematch', 'cancelled', interval '8 days'),
                ('import', 'done', interval '8 days')
            ) AS history(kind, status, age)
        """)

    assert worker.cleanup_completed_tasks(batch_size=1)
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT count(*) FROM tasks").fetchone()[0] == 6
    assert not worker.cleanup_completed_tasks()
    with db.connect() as conn:
        remaining = fixture_sql(conn, """
            SELECT kind, status, finished_at < now() - interval '7 days' FROM tasks ORDER BY id
        """).fetchall()
    assert remaining == [
        ('detect', 'done', False), ('rematch', 'done', None), ('detect', 'failed', True),
        ('rematch', 'cancelled', True), ('import', 'done', True),
    ]


@pytest.mark.parametrize("outcome", ["done", "failed", "cancelled"])
def test_task_finish_time_and_retry(client, ready_accounts, monkeypatch, outcome):
    task_id = client.post("/api/v1/admin/import", json={"urls": ["https://x.com/alice"]}).json()[0]["task_id"]
    created = record(client)["created_at"]
    assert record(client)["started_at"] is None
    assert record(client)["finished_at"] is None

    def process(task):
        assert record(client)["round_started_at"] == record(client)["started_at"]
        assert record(client)["started_at"] is not None
        assert record(client)["finished_at"] is None
        if outcome == "failed":
            raise ValueError("test failure")
        if outcome == "cancelled":
            client.post(f"/api/v1/admin/tasks/{task_id}/cancel")
            assert record(client)["finished_at"] is None

    monkeypatch.setattr(worker, "import_task", process)
    worker.step()
    result = record(client)
    assert result["status"] == outcome
    assert datetime.fromisoformat(created) <= datetime.fromisoformat(result["started_at"]) <= datetime.fromisoformat(result["finished_at"])
    if outcome != "done":
        retried = client.post(f"/api/v1/admin/tasks/{task_id}/retry").json()['task']
        assert retried['id'] == task_id and retried['retry_info'] == {'count': 1, 'task_ids': []}
        assert record(client)["started_at"] is None
        assert record(client)["round_started_at"] is None
        assert record(client)["finished_at"] is None
        assert record(client)["created_at"] == created
        monkeypatch.setattr(worker, "import_task", lambda task: None)
        worker.step()
        assert record(client)["status"] == "done"
        assert record(client)['retry_info'] == retried['retry_info']
        assert record(client)["finished_at"]
        assert record(client)["round_started_at"] == record(client)["started_at"] is not None


def test_cancel_queued_task_time(client):
    task_id = client.post("/api/v1/admin/import", json={"urls": ["https://x.com/alice"]}).json()[0]["task_id"]
    client.post(f"/api/v1/admin/tasks/{task_id}/cancel")
    assert datetime.fromisoformat(record(client)["finished_at"])
    assert record(client)["started_at"] is None


def test_round_start_advances_independently(client, ready_accounts):
    task_id = client.post("/api/v1/admin/import", json={"urls": ["https://x.com/alice"]}).json()[0]["task_id"]
    worker.claim()
    first = '2020-01-01T00:00:00Z'
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET started_at=%s,round_started_at=statement_timestamp() - interval '2 minutes' WHERE id=%s", (first, task_id))
        worker.requeue_round(conn, task_id)
    paused = record(client)
    assert 120 <= paused['elapsed_seconds'] <= 121
    assert paused['round_seconds'] is None
    worker.claim()
    row = record(client)
    assert row['rounds'] == 2
    assert datetime.fromisoformat(row['started_at']) == datetime.fromisoformat(first)
    assert row['started_at'] < row['round_started_at']
    assert row['elapsed_seconds'] == paused['elapsed_seconds'] + row['round_seconds']


@pytest.mark.parametrize('kind', ['deduplicate', 'duplicate_recheck'])
def test_duplicate_rounds_exclude_queue_time(client, kind):
    from app.duplicate_vision import VERSION
    with db.connect(True) as conn:
        fixture_sql(conn, """INSERT INTO tasks(kind,payload,started_at,round_started_at,runtime_seconds)
                    VALUES(%s,jsonb_build_object('version',%s),now()-interval '2 hours',now()-interval '1 hour',15)""",
                    (kind, VERSION))
    task = worker.claim((kind,))
    running = record(client)
    assert running['round_started_at'] > running['started_at']
    assert running['elapsed_seconds'] == 15 + running['round_seconds']
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (task['id'],))
    assert 15 <= record(client)['elapsed_seconds'] < 30


def test_directory_task_has_no_round_time(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO tasks(kind) VALUES('import')")
    worker.claim()
    assert record(client)['started_at'] is not None
    assert record(client)['round_started_at'] is None


@pytest.mark.parametrize("cancel", [False, True])
def test_recovery_times(client, ready_accounts, cancel):
    client.post("/api/v1/admin/import", json={"urls": ["https://x.com/alice"]})
    task = worker.claim()
    if cancel:
        client.post(f"/api/v1/admin/tasks/{task['id']}/cancel")
    worker.recover_tasks()
    assert record(client)["status"] == ("cancelled" if cancel else "queued")
    assert bool(record(client)["finished_at"]) == cancel
