import json
import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pytest
from fastapi.testclient import TestClient
import sqlalchemy as sa
from app import schema as model

from app import db, main, worker, importer
from psycopg.types.json import Jsonb as jsonb
from postgres_fixture import fixture_sql


@pytest.fixture
def client(tmp_path, monkeypatch, database):
    for module in (db, main, worker, importer):
        monkeypatch.setattr(module, "DATA", tmp_path)
    monkeypatch.setenv("ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    with TestClient(main.app) as client:
        client.post("/api/v1/login", json={"password": "test-password"})
        client.headers["X-Gallery-Request"] = "1"
        yield client


def run_deduplication(image_id, status='done'):
    task = worker.claim(('deduplicate',))
    assert task and task['image_id'] == image_id
    worker.execute(task)
    with db.connect() as conn:
        row = conn.execute(sa.select(model.Task).where(model.Task.id == task['id'])).fetchone()
    assert row['status'] == status, row['error']
    return row


def image(dbh, faces=True, date="2026-01-01T00:00:00Z", author="alice", group=None):
    group = (
        group or fixture_sql(dbh, "INSERT INTO duplicate_groups DEFAULT VALUES RETURNING id").fetchone()[0]
    )
    i = fixture_sql(dbh,
        "INSERT INTO images(sha256,width,height,group_id,detection) VALUES(%s,%s,%s,%s,%s) RETURNING id",
        (
            fixture_sql(dbh, "SELECT coalesce(max(id),0)+1 FROM images").fetchone()[0].to_bytes(32),
            100,
            100,
            group,
            "done",
        ),
    ).fetchone()[0]
    p = fixture_sql(dbh,
        "INSERT INTO posts(platform,post_key,author,published_at,url,post_text) VALUES(%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            "x",
            str(i),
            author,
            date,
            f"https://x.com/{author}/status/{i}",
            "hello\nworld 🐈",
        ),
    ).fetchone()[0]
    fixture_sql(dbh,
        "INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,%s)", (i, p, "1")
    )
    if faces:
        fixture_sql(dbh,
            "INSERT INTO faces(image_id,box,embedding,model_version) VALUES(%s,%s,%s,%s)",
            (
                i,
                [0, 0, 20, 20],
                np.array([1, 0] + [0] * 510, dtype="float32").tobytes(),
                worker.MODEL_VERSION,
            ),
        )
    return i


def recycle(client, ids):
    preview = client.post('/api/v1/admin/images/recycle-preview', json={'ids': ids})
    if preview.status_code != 200:
        return preview
    return client.post('/api/v1/admin/images/actions', json={'action': 'delete', 'ids': ids, 'scope_token': preview.json()['scope_token']})


def test_detection_tracks_image_speed_even_without_faces(client, monkeypatch):
    (db.DATA / 'images' / f'{1:064x}.jpg').touch()
    clock = SimpleNamespace(monotonic=lambda: 10.0)
    monkeypatch.setattr(worker, "time", clock)
    with db.connect(True) as conn:
        target = image(conn, faces=False)
        task_id = fixture_sql(conn,
            "INSERT INTO tasks(kind,image_id) VALUES('detect',%s) RETURNING id", (target,)
        ).fetchone()[0]

    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE settings SET value='0.35' WHERE key='detection_threshold'")

    def detect(_, **kwargs):
        assert kwargs["threshold"] == 0.35
        with db.connect() as conn:
            task = fixture_sql(conn, "SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
            assert (task["done"], task["total"], task["speed"]) == (0, 1, 0)
        clock.monotonic = lambda: 12.0
        return []

    monkeypatch.setattr(worker, "Vision", lambda: SimpleNamespace(detect=detect))
    worker.step()
    with db.connect() as conn:
        task = fixture_sql(conn, "SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
        assert task["status"] == "done"
        assert (task["done"], task["total"], task["speed"]) == (1, 1, 0.5)
        assert fixture_sql(conn, "SELECT count(*) FROM tasks WHERE kind='rematch'").fetchone()[0] == 0


def test_recycle_unrelated_image_does_not_schedule_rematch(client):
    with db.connect(True) as conn:
        image(conn)
        other = image(conn, faces=False)
    assert recycle(client, [other]).status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT count(*) FROM tasks WHERE kind='rematch'").fetchone()[0] == 0


@pytest.mark.parametrize("face_count", [0, 2])
def test_rematch_tracks_face_progress_and_speed(client, monkeypatch, face_count):
    clock = SimpleNamespace(monotonic=lambda: 10.0)
    monkeypatch.setattr(worker, "time", clock)
    with db.connect(True) as conn:
        target = image(conn, faces=False)
        for _ in range(face_count):
            fixture_sql(conn,
                "INSERT INTO faces(image_id,box,embedding,model_version) VALUES(%s, ARRAY[0,0,20,20], %s, %s)",
                (target, np.array([1, 0] + [0] * 510, dtype="float32").tobytes(), worker.MODEL_VERSION),
            )
        task_id = fixture_sql(conn,
            "INSERT INTO tasks(kind,image_id) VALUES('rematch',%s) RETURNING id", (target,)
        ).fetchone()[0]
    calls = 0

    def candidates(*_):
        nonlocal calls
        with db.connect() as conn:
            task = fixture_sql(conn, "SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
            assert task["done"] == calls
            assert task["total"] == face_count
            assert task["speed"] == (0.5 if calls else 0)
        calls += 1
        clock.monotonic = lambda: 10.0 + calls * 2
        return []

    monkeypatch.setattr(worker, "candidates", candidates)
    worker.step()
    with db.connect() as conn:
        task = fixture_sql(conn, "SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
        assert task["status"] == "done"
        assert task["done"] == task["total"] == face_count
        assert task["speed"] == (0.5 if face_count else 0)


@pytest.mark.parametrize("scores,expected_match", [
    ((0.0, 1.0), True),
    ((-1.0, 0.3), False),
    ((0.75, 0.8), False),
    (None, False),
])
def test_redetect_refreshes_candidates_and_reconsiders_unlocked_labels(
    client, monkeypatch, scores, expected_match
):
    (db.DATA / 'images' / f'{1:064x}.jpg').touch()
    embedding = np.array([1, 0] + [0] * 510, dtype="float32").tobytes()
    with db.connect(True) as conn:
        target = image(conn, faces=False)
        a = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        b = fixture_sql(conn, "INSERT INTO people(name) VALUES('B') RETURNING id").fetchone()[0]
        if scores:
            for person, score in zip((a, b), scores):
                feature = np.array([score, np.sqrt(1 - score ** 2)] + [0] * 510, dtype="float32").tobytes()
                fixture_sql(conn, "INSERT INTO reference_images(person_id,embedding,model_version) VALUES(%s,%s,%s)",
                             (person, feature, worker.MODEL_VERSION))
        old_candidates = [{"person_id": a, "score": 0.123}]
        states = [(a, False, False, embedding), (a, True, False, embedding),
                  (None, True, False, embedding), (None, True, True, embedding),
                  (a, True, False, None), (None, False, False, None)]
        ids = []
        for index, (person, locked, ignored, feature) in enumerate(states):
            ids.append(fixture_sql(conn,
                "INSERT INTO faces(image_id,box,embedding,model_version,person_id,locked,ignored,candidates) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (target, [index * 12, 0, 10, 10], feature, worker.MODEL_VERSION,
                 person, locked, ignored, jsonb(old_candidates if feature else [])),
            ).fetchone()[0])
    assert client.post('/api/v1/admin/images/actions', json={'action': 'redetect', 'ids': [target]}).status_code == 200
    # A reference change can queue a rematch behind detection. Its queue position
    # and unrelated payload must survive promotion to a complete refresh.
    with db.connect(True) as conn:
        queued = fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s) RETURNING id",
                              (target, jsonb({'existing': True}))).fetchone()[0]
    monkeypatch.setattr(worker, "Vision", lambda: SimpleNamespace(
        detect=lambda *args, **kwargs: [([0, 0, 10, 10], embedding),
                                       ([49, 0, 10, 10], embedding),
                                       ([61, 0, 10, 10], embedding),
                                       ([80, 0, 10, 10], embedding)]))
    assert worker.step()
    with db.connect() as conn:
        queued_task = fixture_sql(conn, "SELECT * FROM tasks WHERE kind='rematch'").fetchone()
        assert queued_task['id'] == queued
        assert queued_task['payload'] == {'existing': True, 'refresh_all': True}
    assert worker.step()
    faces = client.get(f'/api/v1/admin/images?state=all&image_id={target}').json()[0]['faces']
    by_id = {face['id']: face for face in faces}
    assert len(faces) == 7
    for index, face_id in enumerate(ids[:3]):
        face = by_id[face_id]
        assert face['person_id'] == ((b if expected_match else None) if index == 0 else states[index][0])
        assert face['locked'] == states[index][1]
        assert face['revision'] == int(index == 0)
        assert [c['person_id'] for c in face['candidates']] == ([b, a] if scores else [])
        if scores:
            assert [c['score'] for c in face['candidates']] == pytest.approx(list(reversed(scores)))
    ignored = by_id[ids[3]]
    assert (ignored['person_id'], ignored['locked'], ignored['ignored'], ignored['revision']) == (*states[3][:3], 0)
    assert ignored['candidates'] == old_candidates
    for index, left, expected_person in ((4, 49, a), (5, 61, b if expected_match else None)):
        face = by_id[ids[index]]
        assert face['box'] == [left, 0, 10, 10] and face['has_embedding']
        assert (face['person_id'], face['locked'], face['revision']) == (expected_person, states[index][1], 1 + int(index == 5 and expected_match))
        assert face['candidates'] == by_id[ids[0]]['candidates']
    new_face = next(face for face in faces if face['id'] not in ids)
    assert new_face['person_id'] == (b if expected_match else None)
    assert new_face['candidates'] == by_id[ids[0]]['candidates']
    with db.connect() as conn:
        task = fixture_sql(conn, 'SELECT * FROM tasks WHERE id=%s', (queued,)).fetchone()
        assert (task['status'], task['done'], task['total']) == ('done', 6, 6)


@pytest.mark.parametrize('replace_manual', [True, False])
def test_manual_box_replacement_conflicts_and_boundary(client, replace_manual):
    with db.connect(True) as conn:
        target = image(conn, faces=False)
        def manual(left, ignored=False, embedding=None):
            return fixture_sql(conn, 'INSERT INTO faces(image_id,box,locked,ignored,embedding) VALUES(%s,%s,true,%s,%s) RETURNING id',
                                (target, [left, 0, 10, 10], ignored, embedding)).fetchone()[0]
        closest, nearby = manual(0, embedding=b''), manual(3)
        boundary, ignored, blocked = manual(20), manual(40, ignored=True), manual(60)
        automatic = manual(60, embedding=b'old')
        detections = [([left, 0, 10, 10], bytes([left])) for left in (4, 1, 25, 40, 60)]
        worker.store_detections(conn, target, detections, replace_manual=replace_manual)
        faces = {row['id']: (row['box'][0], row['embedding'], row['revision'])
                 for row in fixture_sql(conn, 'SELECT * FROM faces WHERE image_id=%s', (target,))}
        assert faces.pop(closest) == ((1, b'\x01', 1) if replace_manual else (0, b'', 0))
        assert faces.pop(nearby) == ((4, b'\x04', 1) if replace_manual else (3, None, 0))
        assert faces.pop(boundary) == (20, None, 0)
        assert faces.pop(ignored) == (40, None, 0)
        assert faces.pop(blocked) == (60, None, 0)
        assert faces.pop(automatic) == (60, b'old', 0)
        assert list(faces.values()) == [(25, bytes([25]), 0)]


@pytest.mark.parametrize('locked', [False, True])
@pytest.mark.parametrize('change', ['reference', 'delete'])
def test_full_refresh_reference_races_without_unknown_faces(client, monkeypatch, locked, change):
    with db.connect(True) as conn:
        target = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=%s', (person, locked))
        fixture_sql(conn, 'INSERT INTO reference_images(person_id,embedding,model_version) SELECT %s,embedding,model_version FROM faces', (person,))
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s)", (target, jsonb({'refresh_all': True})))
    original = worker.candidates
    calls = []

    def change_references(embedding, refs):
        result = original(embedding, refs)
        calls.append(1)
        if len(calls) == 1:
            if change == 'delete':
                assert client.delete(f'/api/v1/admin/people/{person}').status_code == 200
            else:
                with db.connect(True) as conn:
                    fixture_sql(conn, 'DELETE FROM reference_images')
                    db.schedule_rematch(conn)
        return result

    monkeypatch.setattr(worker, 'candidates', change_references)
    worker.step()
    assert len(calls) == 2
    with db.connect() as conn:
        face = fixture_sql(conn, 'SELECT * FROM faces').fetchone()
        assert face['candidates'] == []
        assert face['person_id'] == (person if locked and change == 'reference' else None)
        tasks = fixture_sql(conn, 'SELECT * FROM tasks').fetchall()
        assert len(tasks) == 1
        assert (tasks[0]['status'], tasks[0]['processed_version']) == ('done', 1)


@pytest.mark.parametrize('action', ['confirm', 'ignore', 'cancel'])
def test_full_refresh_protects_concurrent_decisions_and_cancellation(client, monkeypatch, action):
    with db.connect(True) as conn:
        target = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s', (person,))
        face_id = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
        task_id = fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s) RETURNING id", (target, jsonb({'refresh_all': True}))).fetchone()[0]

    def concurrent_change(*args):
        if action == 'cancel':
            assert client.post(f'/api/v1/admin/tasks/{task_id}/cancel').status_code == 200
        else:
            assert client.put(f'/api/v1/admin/faces/{face_id}', json={
                'revision': 0, 'person_id': person, 'ignored': action == 'ignore',
            }).status_code == 200
        return [{'person_id': person, 'score': 1}]

    monkeypatch.setattr(worker, 'candidates', concurrent_change)
    worker.step()
    with db.connect() as conn:
        face = fixture_sql(conn, 'SELECT * FROM faces').fetchone()
        assert face['candidates'] == []
        assert face['revision'] == (0 if action == 'cancel' else 1)
        assert face['person_id'] == (None if action == 'ignore' else person)
        assert face['locked'] == (action != 'cancel')
        assert face['ignored'] == (action == 'ignore')
        assert fixture_sql(conn, 'SELECT status FROM tasks').fetchone()[0] == ('cancelled' if action == 'cancel' else 'done')


@pytest.mark.parametrize('status', ['failed', 'running'])
def test_full_refresh_survives_retry_and_recovery(client, status):
    with db.connect(True) as conn:
        target = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s', (person,))
        task_id = fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload,status) VALUES('rematch',%s,%s,%s) RETURNING id",
                               (target, jsonb({'refresh_all': True}), status)).fetchone()[0]
    if status == 'failed':
        assert client.post(f'/api/v1/admin/tasks/{task_id}/retry').status_code == 200
    else:
        worker.recover_tasks()
    worker.step()
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT person_id FROM faces').fetchone()[0] is None
        assert fixture_sql(conn, 'SELECT status FROM tasks').fetchone()[0] == 'done'


@pytest.mark.parametrize('assigned,locked,old_score,new_score,changed', [
    (False, False, None, None, False),
    (False, False, 0.2, 0.2, False),
    (False, False, 0.2, 0.3, False),
    (True, False, 1.0, 1.0, False),
    (False, False, 1.0, 1.0, True),
    (True, False, None, None, True),
    (False, True, 1.0, 1.0, False),
    (True, True, 0.2, 0.2, False),
    (True, True, 0.2, 0.3, False),
])
def test_rematch_revision_only_changes_with_assignment(
    client, monkeypatch, assigned, locked, old_score, new_score, changed
):
    with db.connect(True) as conn:
        target = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        old_candidates = [] if old_score is None else [{'person_id': person, 'score': old_score}]
        result = [] if new_score is None else [{'person_id': person, 'score': new_score}]
        # JSON whitespace is not a change to the candidates themselves.
        fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=%s,candidates=%s',
                     (person if assigned else None, locked, jsonb(old_candidates)))
        face_id = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s)",
                     (target, jsonb({'refresh_all': True})))
    monkeypatch.setattr(worker, 'candidates', lambda *_: result)
    assert worker.step()
    with db.connect() as conn:
        face = fixture_sql(conn, 'SELECT * FROM faces').fetchone()
        assert face['revision'] == int(changed)
        assert face['candidates'] == result
        expected_person = (person if assigned else None) if locked else (person if new_score == 1.0 else None)
        assert face['person_id'] == expected_person
        task = fixture_sql(conn, 'SELECT * FROM tasks').fetchone()
        assert (task['status'], task['done'], task['total']) == ('done', 1, 1)
    response = client.put(f'/api/v1/admin/faces/{face_id}', json={'revision': 0, 'person_id': person})
    assert response.status_code == (409 if changed else 200)


def test_candidate_refresh_preserves_undo(client):
    with db.connect(True) as conn:
        target = image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('Alice') RETURNING id").fetchone()[0]
        face_id = fixture_sql(conn, 'SELECT id FROM faces WHERE image_id=%s', (target,)).fetchone()[0]
        fixture_sql(conn, 'INSERT INTO reference_images(person_id,embedding,model_version) '
                     'SELECT %s,embedding,model_version FROM faces WHERE id=%s', (person, face_id))
    endpoint = f'/api/v1/admin/faces/{face_id}'
    assert client.put(endpoint, json={'revision': 0, 'person_id': person}).status_code == 200
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s)",
                     (target, '{"refresh_all":true}'))
    assert worker.step()
    assert client.post(endpoint + '/undo').status_code == 200
    with db.connect() as conn:
        face = fixture_sql(conn, 'SELECT * FROM faces WHERE id=%s', (face_id,)).fetchone()
        assert (face['person_id'], face['locked'], face['revision']) == (None, False, 2)
        assert [candidate['person_id'] for candidate in face['candidates']] == [person]


def test_reference_changes_only_rematch_unknown_faces(client):
    with db.connect(True) as conn:
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        for assigned, locked in [(person, False), (person, True), (None, True), (None, False)]:
            target = image(conn)
            fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=%s WHERE image_id=%s', (assigned, locked, target))
        fixture_sql(conn, 'INSERT INTO reference_images(person_id,embedding,model_version) SELECT %s,embedding,model_version FROM faces LIMIT 1', (person,))
        db.schedule_rematch(conn)
        assert fixture_sql(conn, 'SELECT count(*) FROM tasks').fetchone()[0] == 1
    worker.step()
    with db.connect() as conn:
        faces = fixture_sql(conn, 'SELECT * FROM faces ORDER BY id').fetchall()
        assert [face['revision'] for face in faces] == [0, 0, 0, 1]
        assert faces[-1]['person_id'] == person


def test_task_pagination(client):
    empty = client.get("/api/v1/admin/tasks").json()
    assert empty == {"items": [], "total": 0, "page": 1, "page_size": 20}
    with db.connect(True) as conn:
        conn.executemany(sa.insert(model.Task), [dict(kind=kind) for kind, in [('import',)] * 305])
    first = client.get("/api/v1/admin/tasks").json()
    assert first["total"] == 305
    assert [task["id"] for task in first["items"]] == list(range(305, 285, -1))
    second = client.get("/api/v1/admin/tasks?page=2").json()
    assert [task["id"] for task in second["items"]] == list(range(285, 265, -1))
    last = client.get("/api/v1/admin/tasks?page=999").json()
    assert last["page"] == 16
    assert [task["id"] for task in last["items"]] == [5, 4, 3, 2, 1]
    custom = client.get("/api/v1/admin/tasks?page=4&page_size=100").json()
    assert custom["page_size"] == 100
    assert [task["id"] for task in custom["items"]] == [5, 4, 3, 2, 1]


@pytest.mark.parametrize("query", ["page=0", "page=-1", "page_size=0", "page_size=101"])
def test_task_pagination_rejects_invalid_parameters(client, query):
    assert client.get(f"/api/v1/admin/tasks?{query}").status_code == 422


@pytest.mark.parametrize("query,kinds,statuses", [
    ("kind=download", {"download"}, None),
    ("status=failed", None, {"failed"}),
    ("kind=import&kind=detect", {"import", "detect"}, None),
    ("status=queued&status=running", None, {"queued", "running"}),
    ("kind=download&kind=import&status=failed&status=cancelled",
     {"download", "import"}, {"failed", "cancelled"}),
])
def test_task_filters(client, query, kinds, statuses):
    with db.connect(True) as conn:
        conn.executemany(sa.insert(model.Task), [{'kind': kind, 'status': status} for kind in ('download', 'import', 'detect', 'rematch') for status in ('queued', 'running', 'done', 'failed', 'cancelled') for _ in range(7)])
        expected_ids = [row["id"] for row in fixture_sql(conn, "SELECT id,kind,status FROM tasks ORDER BY id DESC")
                        if (kinds is None or row["kind"] in kinds)
                        and (statuses is None or row["status"] in statuses)]
    for requested_page in (1, 2, 999):
        data = client.get(f"/api/v1/admin/tasks?{query}&page={requested_page}").json()
        page = min(requested_page, (len(expected_ids) + 19) // 20)
        assert data["total"] == len(expected_ids)
        assert data["page"] == page
        assert [task["id"] for task in data["items"]] == expected_ids[(page - 1) * 20:page * 20]


def test_task_filters_empty(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO tasks(kind,status) VALUES('import','failed')")
    data = client.get("/api/v1/admin/tasks?kind=detect&status=failed&page=999").json()
    assert data == {"items": [], "total": 0, "page": 1, "page_size": 20}


@pytest.mark.parametrize("query", ["kind=unknown", "status=unknown", "kind=import&kind=bad", "status=failed&status=bad"])
def test_task_filters_reject_invalid_values(client, query):
    assert client.get(f"/api/v1/admin/tasks?{query}").status_code == 422


def test_retry_resets_task_statistics(client):
    with db.connect(True) as conn:
        task_id = fixture_sql(conn,
            "INSERT INTO tasks(kind,status,done,total,speed) VALUES('import','failed',2,3,0.5) RETURNING id"
        ).fetchone()[0]
    assert client.post(f"/api/v1/admin/tasks/{task_id}/retry").status_code == 200
    with db.connect() as conn:
        task = fixture_sql(conn, "SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
        assert task["status"] == "queued"
        assert task["done"] == task["total"] == task["speed"] == 0


def test_admin_image_link_beyond_list_limit(client):
    with db.connect(True) as conn:
        ids = [image(conn, faces=False) for _ in range(501)]
    target = ids[-1]
    assert target not in {
        row["id"] for row in client.get("/api/v1/admin/images?state=all").json()
    }
    response = client.get(f"/api/v1/admin/images?state=all&image_id={target}")
    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [target]
    assert response.json()[0]["sources"]
    assert client.get("/api/v1/admin/images?state=all&image_id=99999").json() == []
    client.cookies.clear()
    assert client.get(f"/api/v1/admin/images?state=all&image_id={target}").status_code == 401


def test_manual_face_without_person_remains_unknown(client):
    with db.connect(True) as conn:
        target = image(conn, faces=False)
    response = client.post(
        f"/api/v1/admin/images/{target}/faces",
        json={"box": [0, 0, 20, 20], "person_id": None},
    )
    assert response.status_code == 200
    unknown = client.get(f"/api/v1/admin/images?state=unknown&image_id={target}").json()
    assert len(unknown) == 1
    assert unknown[0]["faces"][0]["locked"] == 0


def test_group_color_setting(client):
    person = client.post('/api/v1/admin/people', json={'name': 'Alice', 'new_groups': ['Team']}).json()['id']
    group = client.get('/api/v1/groups').json()[0]
    path = f"/api/v1/admin/groups/{group['id']}"
    body = {'name': group['name'], 'person_ids': [person]}
    assert group['color'] is None
    assert client.put(path, json={**body, 'color': '#2288ff'}).is_success
    assert client.put(path, json=body).is_success
    assert client.put(path, json={**body, 'color': 'invalid'}).status_code == 422
    assert client.get('/api/v1/people').json()[0]['groups'][0]['color'] == '#2288ff'
    assert client.put(path, json={**body, 'color': None}).is_success
    assert client.get('/api/v1/groups').json()[0]['color'] is None


def test_group_and_member_order(client):
    api = '/api/v1/admin'

    def create(name, groups):
        return client.post(f'{api}/people', json=dict(name=name, new_groups=groups)).json()['id']

    def groups():
        return client.get('/api/v1/groups').json()

    old = create('Old', [])
    a, b = [create(name, ['First', 'Second']) for name in ('A', 'B')]
    first, second = [g['id'] for g in groups()]
    assert client.put(f'{api}/groups/order', json=dict(group_ids=[first, first])).status_code == 400
    assert client.put(f'{api}/groups/order', json=dict(group_ids=[second, first])).is_success
    assert [g['id'] for g in groups()] == [second, first]

    def reorder(one, two):
        return client.put(f'{api}/people/order', json=dict(groups=[
            dict(group_id=first, person_ids=one), dict(group_id=second, person_ids=two),
        ]))

    assert reorder([b, a], [a, b]).is_success
    for bad in ([a, a], [a], [b, old]):
        assert reorder([a, b], bad).status_code in (400, 409)
    assert [g['person_ids'] for g in groups()] == [[a, b], [b, a]]
    assert client.put(f'{api}/people/{a}', json=dict(name='A1', group_ids=[first, second])).is_success
    assert client.put(f'{api}/groups/{first}', json=dict(name='F', person_ids=[old, a, b])).is_success
    assert reorder([a, b], [a, b]).status_code == 409
    assert [g['person_ids'] for g in groups()] == [[a, b], [b, a, old]]
    assert client.delete(f'{api}/people/{b}').is_success
    create('C', ['Third', 'F'])
    assert [g['name'] for g in groups()] == ['Second', 'F', 'Third']
    assert groups()[1]['person_ids'][:2] == [a, old]
    third = groups()[2]['id']
    assert client.put(f'{api}/groups/{third}', json=dict(name='Empty', person_ids=[])).is_success
    assert client.put(f'{api}/groups/order', json=dict(group_ids=[third, second, first])).is_success
    assert [g['person_ids'] for g in groups()[:2]] == [[], [a]]
    assert client.put(f'{api}/people/order', json=dict(groups=[
        dict(group_id=third, person_ids=[]), dict(group_id=second, person_ids=[a]),
        dict(group_id=first, person_ids=list(reversed(groups()[2]['person_ids']))),
    ])).is_success


def test_groups_transaction_and_concurrency(client):
    p = client.post(
        "/api/v1/admin/people", json={"name": "Alice", "new_groups": [" Team ", "Team"]}
    ).json()["id"]
    group = client.get("/api/v1/groups").json()[0]
    assert group["name"] == "Team"
    assert (
        client.put(
            f"/api/v1/admin/people/{p}",
            json={"name": "Alice", "new_groups": ["Rollback"], "group_ids": [999]},
        ).status_code
        == 400
    )
    assert len(client.get("/api/v1/groups").json()) == 1
    client.put(f"/api/v1/admin/people/{p}", json={"name": "Alice"})
    assert client.get("/api/v1/groups").json()[0]["members"] == 0

    def create(n):
        return main.save_person(
            main.PersonInput(name=f"Person {n}", new_groups=["Concurrent"])
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(create, range(8)))
    assert [g["name"] for g in client.get("/api/v1/groups").json()].count(
        "Concurrent"
    ) == 1


def test_no_faces_visibility_and_access(client):
    with db.connect(True) as conn:
        known = image(conn)
        empty = image(conn, False)
        failed = image(conn, False)
        fixture_sql(conn, "UPDATE images SET detection='failed' WHERE id=%s", (failed,))
    assert len(client.get("/api/v1/gallery").json()["items"]) == 1
    assert len(client.get("/api/v1/gallery?include_no_faces=true").json()["items"]) == 2
    assert (
        recycle(client, [known]).status_code
        == 200
    )
    assert client.get(f"/api/v1/gallery/{known}").status_code == 404
    assert client.get(f"/api/v1/media/{known}").status_code == 404
    client.cookies.clear()
    assert client.get("/api/v1/admin/tasks").status_code == 401
    assert client.get("/api/v1/admin/reference-media/a.jpg").status_code == 401


def test_source_filters_and_all_same_image(client):
    with db.connect(True) as conn:
        first = image(conn, date="2025-12-31T16:00:00Z")
        second = image(conn, date="2026-01-03T00:00:00Z", author="bob", group=first)
        a = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        b = fixture_sql(conn, "INSERT INTO people(name) VALUES('B') RETURNING id").fetchone()[0]
        fixture_sql(conn, "UPDATE faces SET person_id=%s WHERE image_id=%s", (a, first))
        fixture_sql(conn, "UPDATE faces SET person_id=%s WHERE image_id=%s", (b, second))
    assert not client.get("/api/v1/gallery?publishers=x:alice&start=2026-01-02T16:00:00Z").json()[
        "items"
    ]
    assert (
        len(
            client.get("/api/v1/gallery?start=2025-12-31T16:00:00Z&end=2026-01-01T16:00:00Z").json()[
                "items"
            ]
        )
        == 1
    )
    assert not client.get(f"/api/v1/gallery?people={a},{b}&match=all").json()["items"]
    assert client.get(f"/api/v1/gallery?people={a},{b}&match=all").json()["total"] == 0
    result = client.get("/api/v1/gallery?publishers=x:bob").json()["items"][0]
    detail = client.get(
        f"/api/v1/gallery/{first}?matched_post={result['matched_source']['post_id']}"
    ).json()
    assert (
        detail["matched_source"]["author"] == "bob"
        and detail["earliest_source"]["author"] == "alice"
    )
    assert "post_text" not in result["matched_source"]
    assert detail["sources"][0]["post_text"] == "hello\nworld 🐈"


def test_people_match_modes_across_gallery_posts_and_review(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(1,'A'),(2,'B'),(3,'C')")
        def photo(people):
            image_id = image(conn, faces=False)
            conn.executemany(sa.insert(model.Face).values(box=[0,0,20,20]), [{'image_id': image_id, 'person_id': person} for person in people])
            return image_id

        pair = photo([1, 2])
        with_unknown = photo([1, 2, 2, None])
        fixture_sql(conn, "INSERT INTO faces(image_id,box,person_id,ignored) VALUES(%s,ARRAY[0,0,20,20],3,true)", (with_unknown,))
        extra = photo([1, 2, 3])
        partial_extra = photo([1, 3])
        partial = photo([1, None])
        photo([None])
        photo([3])

    for mode, expected in [
        ("any", {pair, with_unknown, extra, partial_extra, partial}),
        ("all", {pair, with_unknown, extra}),
        ("subset", {pair, with_unknown, partial}),
        ("exact", {pair, with_unknown}),
    ]:
        params = {"people": "1,2", "match": mode}
        gallery = client.get("/api/v1/gallery", params=params).json()
        assert gallery["total"] == len(expected)
        assert {item["image_id"] for item in gallery["items"]} == expected
        posts = client.get("/api/v1/posts", params=params).json()
        assert {item["embed_id"] for item in posts["items"]} == {str(identifier) for identifier in expected}
        review = client.get("/api/v1/admin/images", params={**params, "state": "all"}).json()
        assert {item["id"] for item in review} == expected


def test_queue_dedup_preserves_position_and_manual_decisions(client, monkeypatch):
    with db.connect(True) as conn:
        i = image(conn)
        image(conn, False)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        fixture_sql(conn,
            "INSERT INTO reference_images(person_id,embedding,model_version) VALUES(%s,%s,%s)",
            (person, np.array([1, 0] + [0] * 510, dtype="float32").tobytes(), worker.MODEL_VERSION),
        )

    def schedule(_):
        with db.connect(True) as conn:
            db.schedule_rematch(conn)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(schedule, range(12)))
    with db.connect() as conn:
        tasks = fixture_sql(conn, "SELECT * FROM tasks").fetchall()
        assert len(tasks) == 1 and tasks[0]["target_version"] == 12
        task = dict(tasks[0])
        face = fixture_sql(conn, "SELECT * FROM faces").fetchone()
    original = worker.candidates

    def concurrent_edit(embedding, refs):
        with db.connect(True) as conn:
            fixture_sql(conn,
                "UPDATE faces SET locked=true,revision=revision+1 WHERE id=%s",
                (face["id"],),
            )
            db.schedule_rematch(conn)
        return original(embedding, refs)

    monkeypatch.setattr(worker, "candidates", concurrent_edit)
    worker.step()
    with db.connect() as conn:
        result = fixture_sql(conn, "SELECT * FROM faces").fetchone()
        assert result["person_id"] is None and result["locked"] == 1
        assert fixture_sql(conn, "SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert fixture_sql(conn, "SELECT status FROM tasks").fetchone()[0] == "done"


def test_rematch_below_saved_threshold(client):
    endpoint = '/api/v1/admin/settings/rematch-below-threshold'
    config = client.get('/api/v1/admin/settings').json()
    assert client.put('/api/v1/admin/settings', json={**config, 'threshold': 0.6}).status_code == 200
    with db.connect(True) as conn:
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        targets = []
        for score, locked, ignored, hidden in [(0.59, False, False, False), (0.6, False, False, False),
                                               (0.4, True, False, False), (0.4, False, True, False),
                                               (0.4, False, False, True)]:
            target = image(conn)
            targets.append(target)
            fixture_sql(conn, 'UPDATE faces SET person_id=%s,candidates=%s,locked=%s,ignored=%s WHERE image_id=%s',
                        (person, jsonb([{'person_id': person, 'score': score}]), locked, ignored, target))
            if hidden:
                fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (target,))
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id) VALUES('rematch',%s)", (targets[0],))
    running = worker.claim(('rematch',))
    assert client.post(endpoint).json() == {'images': 1}
    assert client.post(endpoint).json() == {'images': 1}
    worker.rematch(running)
    with db.connect() as conn:
        assert [tuple(row) for row in fixture_sql(conn, 'SELECT image_id,status FROM tasks')] == [(targets[0], 'done')]
        assert [row[0] for row in fixture_sql(conn, 'SELECT person_id FROM faces ORDER BY image_id')] == [None] + [person] * 4
    assert client.post(endpoint).json() == {'images': 0}


def test_publisher_margin_settings(client):
    endpoint = '/api/v1/admin/settings'
    config = client.get(endpoint).json()
    assert float(config['publisher_margin']) == float(config['margin']) == 0.1
    for publisher, ordinary in [(-0.01, 0.1), (0, -0.01), (0.2, 0.1), (1, 1.01), (1.01, 1)]:
        assert client.put(endpoint, json={**config, 'publisher_margin': publisher, 'margin': ordinary}).status_code == 422
    for publisher, ordinary in [(0, 0), (1, 1), (0.05, 0.1)]:
        assert client.put(endpoint, json={**config, 'publisher_margin': publisher, 'margin': ordinary}).status_code == 200
        saved = client.get(endpoint).json()
        assert (float(saved['publisher_margin']), float(saved['margin'])) == (publisher, ordinary)

    config.pop('publisher_margin')
    for ordinary, expected in [(0.2, 0.05), (0.03, 0.03)]:
        assert client.put(endpoint, json={**config, 'margin': ordinary}).status_code == 200
        assert float(client.get(endpoint).json()['publisher_margin']) == expected


@pytest.mark.parametrize('legacy,expected', [(0.04, 0.04), (1.5, 1)])
def test_publisher_margin_upgrade(client, legacy, expected):
    with db.connect(True) as conn:
        fixture_sql(conn, "DELETE FROM settings WHERE key='publisher_margin'")
        fixture_sql(conn, "UPDATE settings SET value=%s WHERE key='margin'", (str(legacy),))
    db.init()
    endpoint = '/api/v1/admin/settings'
    config = client.get(endpoint).json()
    assert float(config['publisher_margin']) == float(config['margin']) == expected
    assert client.put(endpoint, json={**config, 'publisher_margin': 0}).status_code == 200
    db.init()
    assert float(client.get(endpoint).json()['publisher_margin']) == 0


@pytest.mark.parametrize('publisher_margin', [0, 0.125])
def test_publisher_margin_only_for_first_candidate(client, publisher_margin):
    endpoint = '/api/v1/admin/settings'
    config = {**client.get(endpoint).json(), 'publisher_margin': publisher_margin, 'margin': 0.25}
    assert client.put(endpoint, json=config).status_code == 200
    expected = {}
    with db.connect(True) as conn:
        publisher, other = [fixture_sql(conn, 'INSERT INTO people(name) VALUES(%s) RETURNING id', (name,)).fetchone()[0]
                            for name in ('Publisher', 'Other')]
        fixture_sql(conn, "INSERT INTO accounts(person_id,platform,username) VALUES(%s,'x','alice')", (publisher,))
        for first, score, second_score, match in [
            (publisher, 0.75, 0.625, publisher),
            (publisher, 0.75, 0.75, publisher if publisher_margin == 0 else None),
            (publisher, 0.44, 0.1, None),
            (other, 0.75, 0.75, None),
            (other, 0.75, 0.625, None),
            (other, 0.49, 0.48, None),
            (other, 0.75, 0.5, other),
        ]:
            second = other if first == publisher else publisher
            ranked = [{'person_id': first, 'score': score}, {'person_id': second, 'score': second_score}]
            assert worker.automatic_match(ranked, config, {publisher}) == match
            target = image(conn)
            fixture_sql(conn, 'UPDATE faces SET candidates=%s WHERE image_id=%s', (jsonb(ranked), target))
            expected[target] = match
    applied = client.post(endpoint + '/apply-above-threshold').json()
    assert applied['image_ids'] == [target for target, match in expected.items() if match is not None]
    with db.connect() as conn:
        assert dict(fixture_sql(conn, 'SELECT image_id,person_id FROM faces')) == expected


def test_publisher_match_across_sources(client, monkeypatch):
    endpoint = '/api/v1/admin/settings'
    config = client.get(endpoint).json()
    assert float(config['publisher_threshold']) == 0.45
    assert client.put(endpoint, json={**config, 'publisher_threshold': 0.6}).status_code == 422
    with db.connect(True) as conn:
        publisher, other = [fixture_sql(conn, 'INSERT INTO people(name) VALUES(%s) RETURNING id', (name,)).fetchone()[0]
                            for name in ('Publisher', 'Other')]
        fixture_sql(conn, "INSERT INTO accounts(person_id,platform,username) VALUES(%s,'instagram','ALICE')", (publisher,))
        first = image(conn, author='unrelated')
        group = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (first,)).fetchone()[0]
        duplicate = image(conn, group=group, faces=False)
        post = fixture_sql(conn, 'SELECT post_id FROM sources WHERE image_id=%s', (duplicate,)).fetchone()[0]
        fixture_sql(conn, "UPDATE posts SET platform='instagram',author='other',coauthors=%s WHERE id=%s",
                    (jsonb([{'username': 'alice'}]), post))
        wrong_platform = image(conn, author='alice')
        primary = image(conn, author='alice')
        fixture_sql(conn, "UPDATE posts SET platform='instagram' WHERE id=(SELECT post_id FROM sources WHERE image_id=%s)", (primary,))
        rankings = [[{'person_id': publisher, 'score': 0.45}],
                    [{'person_id': publisher, 'score': 0.49}, {'person_id': other, 'score': 0.48}],
                    [{'person_id': other, 'score': 0.49}, {'person_id': publisher, 'score': 0.30}]]
        fixture_sql(conn, 'UPDATE faces SET candidates=%s', (jsonb(rankings[0]),))
        for ranked in rankings[1:]:
            fixture_sql(conn, 'INSERT INTO faces(image_id,box,embedding,model_version,candidates) SELECT image_id,box,embedding,model_version,%s FROM faces WHERE image_id=%s LIMIT 1',
                        (jsonb(ranked), first))
    assert client.post(endpoint + '/apply-above-threshold').json() == {'faces': 2, 'image_ids': [first, primary], 'has_more': False}
    assert client.post(endpoint + '/rematch-below-threshold').json() == {'images': 0}
    assert client.put(endpoint, json={**config, 'publisher_threshold': 0.46}).status_code == 200
    assert client.post(endpoint + '/rematch-below-threshold').json() == {'images': 2}
    monkeypatch.setattr(worker, 'candidates', lambda *_: [{'person_id': other, 'score': 0.75}])
    worker.step()
    worker.step()
    with db.connect() as conn:
        assert {row[0] for row in fixture_sql(conn, 'SELECT person_id FROM faces WHERE image_id IN (%s,%s)', (first, primary))} == {other}
        assert fixture_sql(conn, 'SELECT person_id FROM faces WHERE image_id=%s', (wrong_platform,)).fetchone()[0] is None
    assert worker.automatic_match(rankings[0], config, {publisher}) == publisher
    assert worker.automatic_match(rankings[0], config, set()) is None
    assert all(worker.automatic_match(result, config, {publisher}) is None for result in rankings[1:])


def test_apply_matches_in_image_batches(client):
    endpoint = '/api/v1/admin/settings/apply-above-threshold'
    with db.connect(True) as conn:
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        targets = [image(conn) for _ in range(201)]
        fixture_sql(conn, 'INSERT INTO faces(image_id,box,embedding) SELECT image_id,box,embedding FROM faces WHERE image_id=%s', (targets[0],))
        for column in ['locked', 'ignored']:
            fixture_sql(conn, f'INSERT INTO faces(image_id,box,embedding,{column}) SELECT image_id,box,embedding,true FROM faces WHERE image_id=%s LIMIT 1', (targets[0],))
        hidden = image(conn)
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (hidden,))
        fixture_sql(conn, 'UPDATE faces SET candidates=%s', (jsonb([{'person_id': person, 'score': 0.5}]),))
    assert client.post(endpoint).json() == {'faces': 201, 'image_ids': targets[:200], 'has_more': True}
    assert client.post(endpoint).json() == {'faces': 1, 'image_ids': targets[200:], 'has_more': False}
    assert client.post(endpoint).json() == {'faces': 0, 'image_ids': [], 'has_more': False}
    with db.connect(True) as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM tasks').fetchone()[0] == 0
        fixture_sql(conn, 'UPDATE faces SET person_id=NULL WHERE image_id < %s', (targets[-1],))
    assert client.post(endpoint).json() == {'faces': 201, 'image_ids': targets[:200], 'has_more': False}


def test_running_ref_update_reuses_task(client, monkeypatch):
    with db.connect(True) as conn:
        i = image(conn)
        db.schedule_rematch(conn)
    calls = []

    def candidate(embedding, refs):
        calls.append(1)
        if len(calls) == 1:
            with db.connect(True) as conn:
                db.schedule_rematch(conn)
        return []

    monkeypatch.setattr(worker, "candidates", candidate)
    worker.step()
    assert len(calls) == 2
    with db.connect() as conn:
        tasks = fixture_sql(conn, "SELECT * FROM tasks").fetchall()
        assert len(tasks) == 1 and tasks[0]["processed_version"] == 2


def test_review_undo_and_ignored_no_faces(client):
    with db.connect(True) as conn:
        i = image(conn)
    face = client.get("/api/v1/admin/images").json()[0]["faces"][0]
    assert (
        client.put(
            f"/api/v1/admin/faces/{face['id']}", json={"revision": 0, "ignored": True}
        ).status_code
        == 200
    )
    assert not client.get("/api/v1/gallery").json()["items"]
    assert (
        client.put(
            f"/api/v1/admin/faces/{face['id']}", json={"revision": 0, "ignored": False}
        ).status_code
        == 409
    )
    assert client.post(f"/api/v1/admin/faces/{face['id']}/undo").status_code == 200
    assert len(client.get("/api/v1/gallery").json()["items"]) == 1


@pytest.mark.parametrize('keep_history', [True, False])
def test_restore_deleted_face(client, keep_history):
    with db.connect(True) as conn:
        image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('Alice') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=true', (person,))
        face = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
    endpoint = f'/api/v1/admin/faces/{face}'
    assert client.put(endpoint, json={'ignored': True, 'revision': 0}).status_code == 200
    if not keep_history:
        assert client.delete(f'/api/v1/admin/people/{person}').status_code == 200
    assert client.post(endpoint + '/restore', json={'revision': 0}).status_code == 409
    assert client.post(endpoint + '/restore', json={'revision': 1}).status_code == 200
    assert client.post(endpoint + '/restore', json={'revision': 2}).status_code == 409
    with db.connect() as conn:
        row = fixture_sql(conn, 'SELECT ignored,person_id,locked,revision,box FROM faces WHERE id=%s', (face,)).fetchone()
        assert tuple(row) == (False, person if keep_history else None, keep_history, 2, [0, 0, 20, 20])


def test_stable_pagination(client):
    with db.connect(True) as conn:
        for _ in range(5):
            group = image(conn)
        image(conn, group=group)
        image(conn, False)
    first = client.get("/api/v1/gallery?limit=2").json()
    second = client.get(
        "/api/v1/gallery", params={"limit": 2, "cursor": first["next_cursor"]}
    ).json()
    assert first["total"] == second["total"] == 5
    assert not set(p["id"] for p in first["items"]) & set(
        p["id"] for p in second["items"]
    )


def test_import_idempotence_and_text_backfill(client, tmp_path):
    from PIL import Image

    path = tmp_path / "test.jpg"
    Image.new("RGB", (30, 40), "red").save(path)
    raw = {
        "category": "twitter",
        "tweet_id": "123",
        "user": {"name": "alice"},
        "date": "2026-01-01T00:00:00Z",
        "num": 1,
    }
    first = importer.import_file(path, raw)
    raw["content"] = "backfilled 🐈"
    second = importer.import_file(path, raw)
    assert first == second
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT count(*) FROM sources").fetchone()[0] == 1
        assert (
            fixture_sql(conn, "SELECT post_text FROM posts").fetchone()[0] == "backfilled 🐈"
        )


def test_actual_author_not_collection_account(client):
    raw = {
        "category": "twitter",
        "tweet_id": "123",
        "user": {"name": "collector"},
        "author": {"name": "actual"},
        "date": "2026-01-01T00:00:00Z",
    }
    meta = importer.metadata(raw, "one.jpg")
    assert meta["author"] == "actual" and meta["collected"] == "collector"
    assert meta["url"] == "https://x.com/actual/status/123"
    assert not importer.validate_url("https://x.com:bad/hello")


def test_duplicate_split_memory_and_hidden_member(client):
    with db.connect(True) as conn:
        a = image(conn)
        b = image(conn, group=a)
    assert (
        client.post(
            "/api/v1/admin/duplicates", json={"a": a, "b": b, "action": "separate"}
        ).status_code
        == 200
    )
    with db.connect() as conn:
        assert (
            fixture_sql(conn, "SELECT count(DISTINCT group_id) FROM images").fetchone()[0]
            == 2
        )
        assert (
            fixture_sql(conn, "SELECT decision FROM duplicate_decisions").fetchone()[0]
            == "separate"
        )
    client.post("/api/v1/admin/duplicates", json={"a": a, "b": b, "action": "merge"})
    # A partially restored group may have both visible and trashed members.
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET trashed_at=now() WHERE id=%s", (b,))
    detail = client.get(f"/api/v1/gallery/{a}").json()
    assert len(detail["sources"]) == 1 and detail["source_count"] == 1


def test_original_bytes_retained(client, tmp_path):
    from PIL import Image

    path = tmp_path / "original.png"
    Image.new("RGB", (40, 30), "blue").save(path)
    raw = {
        "category": "twitter",
        "tweet_id": "99",
        "author": {"name": "actual"},
        "date": "2026-01-01T00:00:00Z",
    }
    i = importer.import_file(path, raw)
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET detection='done' WHERE id=%s", (i,))
    assert client.get(f"/api/v1/media/{i}?download=true").content == path.read_bytes()


def test_create_person_from_face_atomic_and_undo(client, monkeypatch):
    with db.connect(True) as conn:
        image(conn)
        image(conn)
    face = client.get('/api/v1/admin/images').json()[0]['faces'][0]
    endpoint = f"/api/v1/admin/faces/{face['id']}/person"
    assert face['has_embedding']
    assert client.post(endpoint, json={'name': '  ', 'revision': 0}).status_code == 400
    assert client.post(endpoint, json={'name': 'A', 'revision': 9}).status_code == 409
    original = main.schedule_rematch

    def fail_schedule(conn):
        raise RuntimeError('simulated failure')

    monkeypatch.setattr(main, 'schedule_rematch', fail_schedule)
    with pytest.raises(RuntimeError):
        client.post(endpoint, json={'name': 'Rollback', 'revision': 0})
    assert client.get('/api/v1/people').json() == []
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM reference_images').fetchone()[0] == 0
        assert fixture_sql(conn, 'SELECT count(*) FROM review_history').fetchone()[0] == 0
        assert fixture_sql(conn, 'SELECT revision FROM faces WHERE id=%s', (face['id'],)).fetchone()[0] == 0
    monkeypatch.setattr(main, 'schedule_rematch', original)
    result = client.post(endpoint, json={'name': '  新人物  ', 'revision': 0})
    assert result.status_code == 200
    person = result.json()['id']
    assert client.get('/api/v1/people').json()[0]['name'] == '新人物'
    with db.connect() as conn:
        saved = fixture_sql(conn, 'SELECT * FROM faces WHERE id=%s', (face['id'],)).fetchone()
        assert (saved['person_id'], saved['locked'], saved['revision']) == (person, 1, 1)
        ref = fixture_sql(conn, 'SELECT * FROM reference_images').fetchone()
        assert ref['face_id'] == face['id'] and ref['embedding'] == saved['embedding']
        assert fixture_sql(conn, 'SELECT count(*) FROM tasks').fetchone()[0] == 1
    assert client.post(endpoint, json={'name': 'Duplicate submit', 'revision': 0}).status_code == 409
    assert len(client.get('/api/v1/people').json()) == 1
    assert client.post(f"/api/v1/admin/faces/{face['id']}/undo").status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT person_id FROM faces WHERE id=%s', (face['id'],)).fetchone()[0] is None


def test_create_person_from_face_without_embedding_and_auth(client):
    with db.connect(True) as conn:
        image(conn)
        fixture_sql(conn, 'UPDATE faces SET embedding=NULL')
    face = client.get('/api/v1/admin/images').json()[0]['faces'][0]
    assert not face['has_embedding']
    endpoint = f"/api/v1/admin/faces/{face['id']}/person"
    body = {'name': 'Manual', 'revision': 0}
    assert client.post(endpoint, json=body).status_code == 400
    assert client.get('/api/v1/people').json() == []
    body['add_reference'] = False
    result = client.post(endpoint, json=body)
    assert result.status_code == 200
    assert client.get('/api/v1/people').json()[0]['reference_count'] == 0
    person = result.json()['id']
    client.cookies.clear()
    assert client.post(endpoint, json=body).status_code == 401
    assert client.delete(f'/api/v1/admin/people/{person}').status_code == 401


def test_delete_person_cleans_labels_candidates_history_and_keeps_images(client):
    person = client.post('/api/v1/admin/people', json={
        'name': 'Delete', 'new_groups': ['Keep group'],
        'accounts': [{'platform': 'x', 'username': 'alice'}],
    }).json()['id']
    other = client.post('/api/v1/admin/people', json={'name': 'Keep'}).json()['id']
    with db.connect(True) as conn:
        image(conn)
        image(conn)
        faces = fixture_sql(conn, 'SELECT id FROM faces ORDER BY id').fetchall()
    a, b = [row[0] for row in faces]
    for face_id in (a, b):
        assert client.put(f'/api/v1/admin/faces/{face_id}', json={'revision': 0, 'person_id': person}).status_code == 200
    assert client.put(f'/api/v1/admin/faces/{b}', json={'revision': 1, 'person_id': other}).status_code == 200
    assert client.post(f'/api/v1/admin/people/{person}/references', json={'face_id': a}).status_code == 200
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE faces SET candidates=%s', (jsonb([{'person_id': person, 'score': 1}, {'person_id': other, 'score': .5}]),))
    assert client.delete(f'/api/v1/admin/people/{person}').status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM images').fetchone()[0] == 2
        assert fixture_sql(conn, 'SELECT count(*) FROM sources').fetchone()[0] == 2
        assert fixture_sql(conn, 'SELECT count(*) FROM reference_images').fetchone()[0] == 0
        assert fixture_sql(conn, 'SELECT count(*) FROM accounts').fetchone()[0] == 0
        assert fixture_sql(conn, 'SELECT count(*) FROM person_groups').fetchone()[0] == 0
        first = fixture_sql(conn, 'SELECT * FROM faces WHERE id=%s', (a,)).fetchone()
        assert (first['person_id'], first['locked'], first['ignored']) == (None, 0, 0)
        assert fixture_sql(conn, 'SELECT person_id FROM faces WHERE id=%s', (b,)).fetchone()[0] == other
        for face in fixture_sql(conn, 'SELECT candidates FROM faces'):
            assert face[0] == [{'person_id': other, 'score': .5}]
        assert fixture_sql(conn, "SELECT count(*) FROM review_history WHERE ((before_json::jsonb->>'person_id')::bigint)=%s", (person,)).fetchone()[0] == 0
        assert fixture_sql(conn, "SELECT count(*) FROM tasks WHERE kind='rematch'").fetchone()[0] == 1
    assert client.post(f'/api/v1/admin/faces/{b}/undo').status_code == 409
    assert client.get('/api/v1/groups').json()[0]['name'] == 'Keep group'
    assert client.delete(f'/api/v1/admin/people/{person}').status_code == 404


def test_delete_person_during_rematch_discards_stale_identity(client, monkeypatch):
    with db.connect(True) as conn:
        image(conn)
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('Delete') RETURNING id").fetchone()[0]
        fixture_sql(conn, 'INSERT INTO reference_images(person_id,embedding,model_version) VALUES(%s,%s,%s)',
                     (person, np.array([1, 0] + [0] * 510, dtype='float32').tobytes(), worker.MODEL_VERSION))
        db.schedule_rematch(conn)
    original = worker.candidates
    calls = []

    def during_match(embedding, refs):
        result = original(embedding, refs)
        if not calls:
            calls.append(1)
            assert client.delete(f'/api/v1/admin/people/{person}').status_code == 200
        return result

    monkeypatch.setattr(worker, 'candidates', during_match)
    worker.step()
    with db.connect() as conn:
        face = fixture_sql(conn, 'SELECT * FROM faces').fetchone()
        assert face['person_id'] is None and face['candidates'] == []
        assert fixture_sql(conn, 'SELECT status FROM tasks').fetchone()[0] == 'done'


def test_person_from_face_groups_accounts_transaction(client):
    existing = client.post('/api/v1/admin/people', json={'name': 'Existing', 'new_groups': ['Existing group']}).json()['id']
    group = client.get('/api/v1/groups').json()[0]['id']
    with db.connect(True) as conn:
        image(conn)
    face = client.get('/api/v1/admin/images').json()[0]['faces'][0]
    endpoint = f"/api/v1/admin/faces/{face['id']}/person"
    body = {'name': 'New', 'name_ja': ' 新人 ', 'revision': 0, 'group_ids': [group, 999], 'new_groups': [{'name': 'New group', 'name_ja': ' 新組 '}], 'accounts': [{'platform': 'x', 'username': 'alice'}]}
    assert client.post(endpoint, json=body).status_code == 400
    assert len(client.get('/api/v1/people').json()) == 1
    assert len(client.get('/api/v1/groups').json()) == 1
    body['group_ids'] = [group]
    body['new_groups'] += [{'name': ' Existing group ', 'name_ja': '変更しない'}]
    result = client.post(endpoint, json=body)
    assert result.status_code == 200
    person = next(p for p in client.get('/api/v1/people').json() if p['id'] == result.json()['id'])
    assert person['name_ja'] == '新人'
    assert {g['name']: g['name_ja'] for g in person['groups']} == {'Existing group': None, 'New group': '新組'}
    assert person['accounts'][0]['username'] == 'alice'
    assert person['reference_count'] == 1


def test_publisher_person_matches_all_platforms_and_same_source_date(client):
    person = client.post('/api/v1/admin/people', json={'name': 'Alice', 'accounts': [
        {'platform': 'x', 'username': 'Alice'},
        {'platform': 'instagram', 'username': 'alice_ig'},
    ]}).json()['id']
    with db.connect(True) as conn:
        x = image(conn, author='alice', date='2026-01-01T00:00:00Z')
        ig = image(conn, author='ALICE_IG', date='2026-01-02T00:00:00Z')
        fixture_sql(conn, "UPDATE posts SET platform='instagram',author_name='Instagram 昵称' WHERE post_key=%s", (str(ig),))
        unrelated = image(conn, author='alice_ig', date='2026-01-03T00:00:00Z')
        image(conn, author='other', date='2026-01-04T00:00:00Z', group=x)
    query = f'/api/v1/gallery?publishers=person:{person}'
    items = client.get(query).json()['items']
    assert {p['id'] for p in items} == {x, ig}
    assert next(p for p in items if p['id'] == ig)['matched_source']['author_name'] == 'Instagram 昵称'
    assert client.get(f'/api/v1/gallery/{ig}').json()['matched_source']['author_name'] == 'Instagram 昵称'
    assert not client.get(query + '&start=2026-01-03T16:00:00Z').json()['items']
    assert {p['id'] for p in client.get(query + ',x:alice_ig').json()['items']} == {x, ig, unrelated}
    for invalid in ('person:no', 'person:-1', 'person:99999999999999999999999', 'person:'):
        assert client.get('/api/v1/gallery', params={'publishers': invalid}).status_code == 400
    client.put(f'/api/v1/admin/people/{person}', json={'name': 'Alice', 'accounts': []})
    assert not client.get(query).json()['items']


def test_nickname_metadata_backfill_and_actual_publisher(client, tmp_path):
    from PIL import Image
    path = tmp_path / 'nickname.jpg'
    Image.new('RGB', (30, 40), 'red').save(path)
    raw = {'category': 'twitter', 'tweet_id': 'nick', 'user': {'name': 'collector', 'nick': '收藏者'},
           'author': {'name': 'author'}, 'date': '2026-01-01T00:00:00Z'}
    i = importer.import_file(path, raw)
    raw['author']['nick'] = '发布者昵称'
    importer.import_file(path, raw)
    del raw['author']['nick']
    importer.import_file(path, raw)
    with db.connect() as conn:
        row = fixture_sql(conn, 'SELECT author,author_name FROM posts').fetchone()
        assert tuple(row) == ('author', '发布者昵称')
    assert importer.metadata({'category': 'twitter', 'author': {'screen_name': 'handle', 'name': 'X 昵称'}}, 'a')['author_name'] == 'X 昵称'
    assert importer.metadata({'category': 'instagram', 'username': 'ig', 'fullname': 'IG 昵称'}, 'a')['author_name'] == 'IG 昵称'
    assert importer.metadata({'category': 'instagram', 'owner': {'username': 'ig', 'full_name': 'IG 昵称'}}, 'a')['author_name'] == 'IG 昵称'


def test_instagram_coauthor_keeps_primary_nickname_and_detail_authors(client, tmp_path):
    from PIL import Image

    path = tmp_path / 'coauthor.jpg'
    Image.new('RGB', (30, 40), 'red').save(path)
    raw = {
        'category': 'instagram',
        'post_id': 'coauthor-post',
        'post_url': 'https://www.instagram.com/p/coauthor-post/',
        'user': {'username': 'coauthor_ig', 'full_name': '共同作者昵称'},
        'username': 'main_author',
        'fullname': '主作者昵称',
        'coauthors': [{'username': 'coauthor_ig', 'full_name': '共同作者昵称'}],
        'date': '2026-01-01T00:00:00Z',
        'num': 1,
    }
    image_id = importer.import_file(path, raw)
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET detection='done' WHERE id=%s", (image_id,))
    assert importer.metadata(raw, path.name)['author'] == 'main_author'
    assert importer.metadata(raw, path.name)['author_name'] == '主作者昵称'
    detail = client.get(f'/api/v1/gallery/{image_id}').json()
    assert detail['sources'][0]['coauthors'] == [
        {'username': 'coauthor_ig', 'full_name': '共同作者昵称'},
    ]


def test_reference_avatars_crop_selected_face_and_recover_legacy_uploads(client, monkeypatch):
    import base64
    import io
    from PIL import Image
    person = client.post('/api/v1/admin/people', json={'name': 'Avatar'}).json()['id']
    assert client.get('/api/v1/people').json()[0]['avatar_reference_id'] is None
    photo = Image.new('RGB', (100, 100), 'blue')
    photo.paste('red', (50, 10, 70, 40))
    photo.save(db.DATA / 'images' / f'{1:064x}.jpg', quality=100)
    with db.connect(True) as conn:
        image(conn)
        face = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
        fixture_sql(conn, "UPDATE faces SET box=ARRAY[50,10,20,30] WHERE id=%s", (face,))
    client.post(f'/api/v1/admin/people/{person}/references', json={'face_id': face})
    avatar = client.get('/api/v1/people').json()[0]['avatar_reference_id']
    crop_url = f'/api/v1/admin/references/{avatar}/crop'
    crop = Image.open(io.BytesIO(client.get(crop_url).content))
    assert crop.size == (20, 30)
    assert crop.getpixel((10, 15))[0] > 240

    token = 'a' * 32
    photo.save(db.DATA / 'references' / f'{token}.jpg', quality=100)
    vectors = [np.array([1, 0] + [0] * 510, dtype='float32').tobytes(), np.array([0, 1] + [0] * 510, dtype='float32').tobytes()]
    boxes = [[0, 0, 20, 20], [50, 10, 20, 30]]
    (db.DATA / 'references' / f'{token}.json').write_text(json.dumps({'model_version': worker.MODEL_VERSION, 'faces': [
        {'box': box, 'embedding': base64.b64encode(vector).decode()} for box, vector in zip(boxes, vectors)
    ]}))
    assert client.post(f'/api/v1/admin/people/{person}/uploaded-reference', json={'token': token, 'index': 1}).status_code == 200
    refs = client.get(f'/api/v1/admin/people/{person}/references').json()
    uploaded = next(r['id'] for r in refs if r['filename'])
    url = f'/api/v1/admin/references/{uploaded}/crop'
    assert Image.open(io.BytesIO(client.get(url).content)).size == (20, 30)
    # Existing uploaded references recover the selected face by embedding.
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE reference_images SET box=NULL WHERE id=%s', (uploaded,))
    calls = []
    class FakeVision:
        def detect(self, path, **kwargs):
            calls.append(path)
            return list(zip(boxes, vectors))
    monkeypatch.setattr(main, 'Vision', FakeVision)
    recovered = Image.open(io.BytesIO(client.get(url).content))
    assert recovered.size == (20, 30) and recovered.getpixel((10, 15))[0] > 240
    assert client.get(url).status_code == 200 and len(calls) == 1
    client.delete(f'/api/v1/admin/references/{avatar}')
    assert client.get('/api/v1/people').json()[0]['avatar_reference_id'] == uploaded
    assert client.get(crop_url).status_code == 404
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_recycle_preserves_records_and_other_groups(client):
    person = client.post('/api/v1/admin/people', json={'name': 'Keep person'}).json()['id']
    with db.connect(True) as conn:
        first = image(conn)
        second = image(conn, group=first)
        third = image(conn)
        fixture_sql(conn, 'INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,%s)', (second, first, 'shared'))
        face = fixture_sql(conn, 'SELECT id FROM faces WHERE image_id=%s', (first,)).fetchone()[0]
        fixture_sql(conn, 'INSERT INTO duplicate_decisions(a,b,decision) VALUES(%s,%s,%s)', (first, second, 'separate'))
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id) VALUES('detect',%s)", (first,))
    client.put(f'/api/v1/admin/faces/{face}', json={'person_id': person, 'revision': 0})
    client.post(f'/api/v1/admin/people/{person}/references', json={'face_id': face})
    for relative in (f'images/{first:064x}.jpg', f'thumbs/{first:064x}.jpg', f'originals/{first:064x}.png'):
        (db.DATA / relative).write_bytes(b'delete me')
    keep = db.DATA / 'images' / f'{third:064x}.jpg'
    keep.write_bytes(b'keep me')
    response = recycle(client, [first, first])
    assert response.status_code == 200 and response.json()['deleted'] == 2
    assert set(response.json()['ids']) == {first, second}
    assert client.get('/api/v1/people').json()[0]['reference_count'] == 0
    assert (db.DATA / f'thumbs/{first:064x}.jpg').exists()
    for relative in (f'images/{first:064x}.jpg', f'originals/{first:064x}.png'):
        assert not (db.DATA / relative).exists()
    assert keep.read_bytes() == b'keep me'
    with db.connect() as conn:
        assert {r[0] for r in fixture_sql(conn, 'SELECT id FROM images')} == {first, second, third}
        assert {r[0] for r in fixture_sql(conn, 'SELECT id FROM images WHERE hidden=true')} == {first, second}
        assert fixture_sql(conn, 'SELECT count(*) FROM people').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT count(*) FROM reference_images').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT count(*) FROM review_history').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT count(*) FROM duplicate_decisions').fetchone()[0] == 1
        assert not fixture_sql(conn, "SELECT 1 FROM tasks WHERE image_id=%s AND status IN ('queued','running')", (first,)).fetchone()
        assert not fixture_sql(conn, "SELECT 1 FROM tasks WHERE image_id=%s AND status IN ('queued','running')", (second,)).fetchone()
        assert fixture_sql(conn, 'SELECT 1 FROM posts WHERE id=%s', (first,)).fetchone()
    assert client.get(f'/api/v1/admin/media/{first}').status_code == 404
    assert client.get(f'/api/v1/admin/faces/{face}/crop').status_code == 404
    assert recycle(client, [second, third]).status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM images WHERE hidden=false').fetchone()[0] == 0
        assert fixture_sql(conn, 'SELECT count(*) FROM posts').fetchone()[0] == 3
        assert fixture_sql(conn, 'SELECT count(*) FROM duplicate_groups').fetchone()[0] == 2
    assert not keep.exists()


def test_delete_images_is_atomic_and_blocks_running_work(client, monkeypatch):
    with db.connect(True) as conn:
        first = image(conn)
        second = image(conn)
    body = {'action': 'delete', 'ids': [first, 999]}
    assert client.post('/api/v1/admin/images/actions', json=body).status_code == 404
    body['ids'] = [first, second]
    body['scope_token'] = client.post('/api/v1/admin/images/recycle-preview', json={'ids': body['ids']}).json()['scope_token']
    for kind, image_id in [('detect', first), ('rematch', second), ('import', None), ('download', None)]:
        with db.connect(True) as conn:
            task = fixture_sql(conn, "INSERT INTO tasks(kind,image_id,status) VALUES(%s,%s,'running') RETURNING id", (kind, image_id)).fetchone()[0]
        assert client.post('/api/v1/admin/images/actions', json=body).status_code == 409
        with db.connect(True) as conn:
            assert fixture_sql(conn, 'SELECT count(*) FROM images').fetchone()[0] == 2
            fixture_sql(conn, 'DELETE FROM tasks WHERE id=%s', (task,))
    client.cookies.clear()
    assert client.post('/api/v1/admin/images/actions', json=body).status_code == 401


def test_deleted_file_cleanup_retries_and_protects_reimport(client, tmp_path, monkeypatch):
    from pathlib import Path
    from PIL import Image
    source = tmp_path / 'import-source.png'
    Image.new('RGB', (32, 32), 'red').save(source)
    raw = {'category': 'twitter', 'tweet_id': '123', 'author': {'name': 'alice'}, 'date': '2026-01-01T00:00:00Z'}
    i = importer.import_file(source, raw)
    original_unlink = Path.unlink
    def blocked(path, *args, **kwargs):
        if path.parent in (db.DATA/'images', db.DATA/'originals', db.DATA/'thumbs'):
            raise PermissionError('simulated file lock')
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', blocked)
    result = recycle(client, [i])
    assert result.status_code == 200 and result.json()['cleanup_pending'] == 1
    assert source.exists()
    reimported = importer.import_file(source, raw)
    assert reimported == i
    assert client.post('/api/v1/admin/images/actions', json={'action': 'restore', 'ids': [i]}).status_code == 200
    worker.execute(worker.claim(('restore',)))
    monkeypatch.setattr(Path, 'unlink', original_unlink)
    assert db.cleanup_deleted_files() == 0
    with db.connect() as conn:
        filename = fixture_sql(conn, 'SELECT original_filename FROM images WHERE id=%s', (reimported,)).fetchone()[0]
    assert (db.DATA/'originals'/filename).exists()
    assert recycle(client, [reimported]).status_code == 200
    assert not (db.DATA/'originals'/filename).exists() and source.exists()


def test_image_delete_rolls_back_on_reference_update_failure(client, monkeypatch):
    person = client.post('/api/v1/admin/people', json={'name':'A'}).json()['id']
    with db.connect(True) as conn:
        i = image(conn)
        face = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
    client.post(f'/api/v1/admin/people/{person}/references', json={'face_id':face})
    asset = db.DATA/'images'/f'{1:064x}.jpg'
    asset.write_bytes(b'original')
    def fail_schedule(conn):
        raise RuntimeError('simulate transaction failure')
    monkeypatch.setattr(db, 'schedule_rematch', fail_schedule)
    with pytest.raises(RuntimeError):
        recycle(client, [i])
    assert asset.read_bytes() == b'original'
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM images').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT count(*) FROM reference_images').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT count(*) FROM pending_file_deletions').fetchone()[0] == 0


def test_default_review_includes_all_unresolved_categories(client):
    with db.connect(True) as conn:
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        unknown = image(conn)
        automatic = image(conn)
        no_faces = image(conn, False)
        failed = image(conn, False)
        pending = image(conn, False)
        incomplete = image(conn)
        confirmed = image(conn)
        skipped = image(conn)
        ignored = image(conn)
        hidden = image(conn)
        fixture_sql(conn, 'UPDATE faces SET person_id=%s WHERE image_id=%s', (person, automatic))
        fixture_sql(conn, "UPDATE images SET detection='failed' WHERE id=%s", (failed,))
        fixture_sql(conn, "UPDATE images SET detection='pending' WHERE id=%s", (pending,))
        fixture_sql(conn, 'DELETE FROM sources WHERE image_id=%s', (incomplete,))
        fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=true WHERE image_id IN (%s,%s)', (person, confirmed, incomplete))
        fixture_sql(conn, 'UPDATE faces SET locked=true WHERE image_id=%s', (skipped,))
        fixture_sql(conn, 'UPDATE faces SET ignored=true,locked=true WHERE image_id=%s', (ignored,))
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (hidden,))
    expected = {unknown, automatic, no_faces, failed, pending, incomplete}
    assert {row['id'] for row in client.get('/api/v1/admin/images').json()} == expected
    assert {row['id'] for row in client.get('/api/v1/admin/images?state=review').json()} == expected
    assert {row['id'] for row in client.get('/api/v1/admin/images?state=hidden').json()} == {hidden}
    assert len(client.get('/api/v1/admin/images?state=all').json()) == 9
    assert automatic not in {row['id'] for row in client.get('/api/v1/admin/images?state=unknown').json()}
    face = next(row for row in client.get('/api/v1/admin/images').json() if row['id'] == automatic)['faces'][0]
    assert client.put(f"/api/v1/admin/faces/{face['id']}", json={'revision':face['revision'],'person_id':person}).status_code == 200
    assert automatic not in {row['id'] for row in client.get('/api/v1/admin/images').json()}


def test_x_details_text_compatibility_preserves_existing_and_long_posts():
    from app.downloader import normalize_twitter_text
    from gallery_dl.extractor.twitter import TwitterExtractor
    class Stub:
        _user = None
        _transform_user = staticmethod(lambda user: {'name':'fixture'})
        _tweetid_to_datetime = staticmethod(lambda value: 'date')
        _extract_media_source = staticmethod(lambda *args: None)
    raw = {'id_str':'2122604348073230483', 'lang':'ja', 'author':{}, 'entities':{},
           'details': {'full_text':'正文\n🐈 https://t.co/media', 'hashtag_entities':[]}}
    assert TwitterExtractor._transform_tweet(Stub(), raw)['content'] == ''
    normalized = normalize_twitter_text(raw)
    assert 'full_text' not in raw
    assert TwitterExtractor._transform_tweet(Stub(), normalized)['content'] == '正文\n🐈'
    raw['full_text'] = '已有完整正文'
    assert normalize_twitter_text(raw) is raw
    assert TwitterExtractor._transform_tweet(Stub(), normalize_twitter_text(raw))['content'] == '已有完整正文'
    del raw['full_text']
    raw['note_tweet'] = {'note_tweet_results': {'result': {'text':'长文优先', 'entity_set':{}}}}
    assert TwitterExtractor._transform_tweet(Stub(), normalize_twitter_text(raw))['content'] == '长文优先'
    del raw['note_tweet']
    nested = {'legacy':{k:v for k,v in raw.items() if k not in ('details','author')}, 'details':raw['details'], 'author':{}}
    assert TwitterExtractor._transform_tweet(Stub(), normalize_twitter_text(nested))['content'] == '正文\n🐈'


def test_x_import_text_fallback_does_not_use_image_alt_text(client, tmp_path):
    from PIL import Image
    base = {'category':'twitter','tweet_id':'fallback','author':{'name':'alice'},'date':'2026-01-01T00:00:00Z'}
    for fields in ({'content':'正文','post_text':None}, {'content':'','details':{'full_text':'正文'}}, {'full_text':'正文'}):
        assert importer.metadata({**base,**fields},'test.jpg')['text'] == '正文'
    assert importer.metadata({**base,'description':'图片替代文字'},'test.jpg')['text'] is None
    path=tmp_path/'text.png'
    Image.new('RGB',(32,32),'red').save(path)
    importer.import_file(path,{**base,'content':''})
    importer.import_file(path,{**base,'content':'','details':{'full_text':'补全正文'}})
    importer.import_file(path,{**base,'content':'   '})
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT post_text FROM posts').fetchone()[0] == '补全正文'
        assert fixture_sql(conn, 'SELECT count(*) FROM images').fetchone()[0] == 1


def test_edit_person_references_atomic(client):
    import base64
    person = client.post('/api/v1/admin/people', json={'name': 'Before'}).json()['id']
    other = client.post('/api/v1/admin/people', json={'name': 'Other'}).json()['id']
    with db.connect(True) as conn:
        image(conn)
        image(conn)
        faces = [r[0] for r in fixture_sql(conn, 'SELECT id FROM faces ORDER BY id')]
        fixture_sql(conn, 'UPDATE faces SET person_id=%s,locked=true', (person,))
    endpoint = f'/api/v1/admin/people/{person}'
    client.post(f'/api/v1/admin/people/{person}/references', json={'face_id': faces[0]})
    reference = client.get(endpoint + '/references').json()[0]['id']
    assert client.put(f'/api/v1/admin/people/{other}', json={
        'name': 'Other', 'removed_reference_ids': [reference],
    }).status_code == 409
    token = 'a' * 32
    staged = main.DATA / 'references' / f'{token}.json'
    staged.write_text(json.dumps({'model_version': worker.MODEL_VERSION, 'faces': [{'box': [0, 0, 20, 20], 'embedding': base64.b64encode(np.eye(1, 512, dtype='float32').tobytes()).decode()}]}))
    body = {'name': 'After', 'removed_reference_ids': [reference],
            'uploaded_references': [{'token': token, 'index': 9}]}
    assert client.put(endpoint, json=body).status_code == 400
    assert staged.exists()
    assert [r['id'] for r in client.get(endpoint + '/references').json()] == [reference]
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT name FROM people WHERE id=%s', (person,)).fetchone()[0] == 'Before'
    body['uploaded_references'][0]['index'] = 0
    assert client.put(endpoint, json=body).status_code == 200
    refs = client.get(endpoint + '/references').json()
    assert len(refs) == 1
    assert refs[0]['face_id'] is None
    assert not staged.exists()


def test_detection_upgrade_append_retry(client):
    with db.connect(True) as conn:
        target = image(conn, faces=False)
        first = db.schedule_detection(conn, target)
        assert db.schedule_detection(conn, target, 'highres') == first
        assert fixture_sql(conn, 'SELECT payload FROM tasks WHERE id=%s', (first,)).fetchone()[0]['mode'] == 'highres'
        fixture_sql(conn, "UPDATE tasks SET payload='{}'::jsonb,status='running' WHERE id=%s", (first,))
        second = db.schedule_detection(conn, target, 'highres')
        assert second != first
        assert db.schedule_detection(conn, target, 'highres') == second
        fixture_sql(conn, "UPDATE tasks SET status='failed' WHERE id=%s", (second,))
    assert client.post(f'/api/v1/admin/tasks/{second}/retry').status_code == 200
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT payload FROM tasks WHERE id=%s', (second,)).fetchone()[0]['mode'] == 'highres'
    assert worker.claim(('detect',)) is None


@pytest.mark.parametrize('kinds', [(('download', 'import', 'restore', 'monitor', 'avatar'),), ()], ids=['io', 'all'])
def test_claim_prioritizes_publisher_avatars(client, kinds):
    with db.connect(True) as conn:
        conn.executemany(sa.insert(model.Task), [dict(kind=kind, queue_rank_at=queue_rank_at) for kind, queue_rank_at in [('import', 2), ('download', 1)]])
        conn.executemany(sa.insert(model.Task).values(kind='avatar', queue_rank_at=3), [dict(payload=payload) for payload, in [({'username': 'alice'},), ({'username': 'bob'},)]])
        expected = [row[0] for row in fixture_sql(conn, 'SELECT id FROM tasks ORDER BY id')]
    imported, download, first_avatar, second_avatar = expected
    assert [worker.claim(*kinds)['id'] for _ in expected] == [first_avatar, second_avatar, download, imported]


@pytest.mark.parametrize('kinds', [(('detect', 'rematch'),), ()], ids=['compute', 'all'])
def test_claim_prioritizes_manual_redetection_then_ordinary_rematches(client, kinds):
    with db.connect(True) as conn:
        first_image = image(conn)
        first_detect = db.schedule_detection(conn, first_image)
        blocked = fixture_sql(conn, "INSERT INTO tasks(kind,image_id) VALUES('rematch',%s) RETURNING id", (first_image,)).fetchone()[0]
        second_detect = db.schedule_detection(conn, image(conn))
        ready = [fixture_sql(conn, "INSERT INTO tasks(kind,image_id,tier) VALUES('rematch',%s,'bulk') RETURNING id", (image(conn),)).fetchone()[0] for _ in range(2)]
        target = image(conn)
        manual = db.schedule_detection(conn, target)
        assert db.schedule_detection(conn, target, 'highres') == manual
        refresh = fixture_sql(conn, "INSERT INTO tasks(kind,image_id,payload) VALUES('rematch',%s,%s) RETURNING id",
                               (target, jsonb({'refresh_all': True}))).fetchone()[0]

    assert worker.claim(*kinds)['id'] == manual
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (manual,))
    assert worker.claim(*kinds)['id'] == refresh
    assert [worker.claim(*kinds)['id'] for _ in range(4)] == [*ready, first_detect, second_detect]
    assert worker.claim(*kinds) is None
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (first_detect,))
    assert worker.claim(*kinds)['id'] == blocked


def test_worker_parallel_slots_and_order(client, monkeypatch):
    monkeypatch.setenv('WORKER_CONCURRENCY', '2')
    stop, release = threading.Event(), threading.Event()
    entered = threading.Condition()
    active, history = set(), []
    counts = {'compute': 0, 'io': 0}
    peak = dict(counts)
    with db.connect(True) as conn:
        first, second = image(conn, False), image(conn, False)
        db.schedule_detection(conn, first)
        fixture_sql(conn, "INSERT INTO tasks(kind,image_id) VALUES('rematch',%s)", (first,))
        db.schedule_detection(conn, second)
        fixture_sql(conn, "INSERT INTO tasks(kind) VALUES('import')")
        fixture_sql(conn, "INSERT INTO tasks(kind) VALUES('download')")
    def work(task):
        category = 'compute' if task['image_id'] else 'io'
        with entered:
            assert task['image_id'] is None or task['image_id'] not in active
            if task['image_id']:
                active.add(task['image_id'])
            history.append((task['kind'], task['image_id']))
            counts[category] += 1
            peak[category] = max(peak[category], counts[category])
            entered.notify_all()
        assert release.wait(5)
        with entered:
            counts[category] -= 1
            active.discard(task['image_id'])
        if task['kind'] == 'detect' and task['image_id'] == first:
            raise ValueError('isolated failure')
    monkeypatch.setattr(worker, 'detect', work)
    monkeypatch.setattr(worker, 'import_task', work)
    def rematch(task):
        work(task)
        with db.connect(True) as conn:
            fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (task['id'],))
        stop.set()
    monkeypatch.setattr(worker, 'rematch', rematch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker.run_worker, stop, limits=None, min_idle=0)
        try:
            with entered:
                assert entered.wait_for(lambda: len(history) == 3, timeout=5)
            assert peak == {'compute': 2, 'io': 1}
        finally:
            release.set()
        future.result(timeout=10)
    assert history.index(('rematch', first)) > history.index(('detect', first))
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT status FROM tasks WHERE kind='detect' AND image_id=%s", (first,)).fetchone()[0] == 'failed'
        assert fixture_sql(conn, "SELECT status FROM tasks WHERE kind='detect' AND image_id=%s", (second,)).fetchone()[0] == 'done'


def test_cancel_detection_before_write(client, monkeypatch):
    (db.DATA / 'images' / f'{1:064x}.jpg').touch()
    with db.connect(True) as conn:
        target = image(conn)
        task_id = db.schedule_detection(conn, target)
    def detect(*args, **kwargs):
        assert kwargs['mode'] == 'auto'
        with db.connect(True) as conn:
            fixture_sql(conn, 'UPDATE tasks SET cancel_requested=true WHERE id=%s', (task_id,))
        return []
    monkeypatch.setattr(worker, 'Vision', lambda: SimpleNamespace(detect=detect))
    worker.step()
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM faces').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT status FROM tasks WHERE id=%s', (task_id,)).fetchone()[0] == 'cancelled'


def test_reject_old_face_and_staged_features(client):
    with db.connect(True) as conn:
        target = image(conn)
        fixture_sql(conn, "UPDATE faces SET model_version='old'")
        face_id = fixture_sql(conn, 'SELECT id FROM faces').fetchone()[0]
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('A') RETURNING id").fetchone()[0]
        db.schedule_rematch(conn)
    assert client.post(f'/api/v1/admin/people/{person}/references', json={'face_id': face_id}).status_code == 400
    token = 'b' * 32
    (db.DATA / 'references' / f'{token}.json').write_text('[]')
    assert client.post(f'/api/v1/admin/people/{person}/uploaded-reference', json={'token': token, 'index': 0}).status_code == 400
    worker.step()
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT status FROM tasks WHERE image_id=%s', (target,)).fetchone()[0] == 'failed'


def test_recovery_preserves_payload_and_cancellation(client):
    with db.connect(True) as conn:
        first, second = image(conn, False), image(conn, False)
        a = db.schedule_detection(conn, first, 'highres')
        b = db.schedule_detection(conn, second)
        fixture_sql(conn, "UPDATE tasks SET status='running'")
        fixture_sql(conn, 'UPDATE tasks SET cancel_requested=true WHERE id=%s', (b,))
    worker.recover_tasks()
    with db.connect() as conn:
        rows = {row['id']: row for row in fixture_sql(conn, 'SELECT * FROM tasks')}
        assert rows[a]['status'] == 'queued'
        assert rows[a]['payload']['mode'] == 'highres'
        assert rows[b]['status'] == 'cancelled'


def test_reference_upload_uses_highres(client, monkeypatch):
    import io
    from PIL import Image
    content = io.BytesIO()
    Image.new('RGB', (100, 100)).save(content, format='PNG')
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE settings SET value='0.3' WHERE key='detection_threshold'")
    def detect(path, mode, threshold):
        assert threshold == 0.3
        assert mode == 'highres'
        return [([0, 0, 50, 50], np.eye(1, 512, dtype=np.float32).tobytes())]
    monkeypatch.setattr(main, 'Vision', lambda: SimpleNamespace(detect=detect))
    response = client.post('/api/v1/admin/reference-upload', files={'file': ('face.png', content.getvalue(), 'image/png')})
    assert response.status_code == 200
    staged = json.loads((db.DATA / 'references' / (response.json()['token'] + '.json')).read_text())
    assert staged['model_version'] == worker.MODEL_VERSION


def test_detection_threshold_settings_and_migration(client):
    endpoint = "/api/v1/admin/settings"
    config = client.get(endpoint).json()
    assert float(config["detection_threshold"]) == 0.5
    for value in (0, 0.3, 1):
        config["detection_threshold"] = value
        assert client.put(endpoint, json=config).status_code == 200
        assert float(client.get(endpoint).json()["detection_threshold"]) == value
    for value in (-0.01, 1.01, None, "bad"):
        config["detection_threshold"] = value
        assert client.put(endpoint, json=config).status_code == 422
    # Older clients can still save settings without resetting the new value.
    config.pop("detection_threshold")
    assert client.put(endpoint, json=config).status_code == 200
    db.init()
    assert float(client.get(endpoint).json()["detection_threshold"]) == 1

def test_representative_original_size(client):
    with db.connect(True) as conn:
        first = image(conn)
        group = fixture_sql(conn, "SELECT group_id FROM images WHERE id=%s", (first,)).fetchone()[0]
        second = image(conn, group=group)
        hidden = image(conn, group=group)
        fixture_sql(conn, "UPDATE images SET width=2000,file_size=10 WHERE id=%s", (first,))
        fixture_sql(conn, "UPDATE images SET file_size=20 WHERE id=%s", (second,))
        fixture_sql(conn, "UPDATE images SET file_size=100,trashed_at=now() WHERE id=%s", (hidden,))
    assert client.get(f"/api/v1/gallery/{group}").json()["image_id"] == second
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET file_size=20 WHERE id=%s", (first,))
    assert client.get(f"/api/v1/gallery/{group}").json()["image_id"] == first


def test_title_uses_representative_face_centers(client):
    with db.connect(True) as conn:
        first = image(conn, faces=False)
        group = fixture_sql(conn, "SELECT group_id FROM images WHERE id=%s", (first,)).fetchone()[0]
        second = image(conn, faces=False, group=group)
        for name in ("wide", "left", "ignored", "other"):
            fixture_sql(conn, "INSERT INTO people(name) VALUES(%s)", (name,))
        for target, person, box, ignored in [
            (first, 1, [0, 0, 100, 10], False),
            (first, 2, [20, 0, 10, 10], False),
            (first, 2, [90, 0, 10, 10], False),
            (first, 3, [0, 0, 1, 1], True),
            (second, 4, [0, 0, 1, 1], False),
        ]:
            fixture_sql(conn, "INSERT INTO faces(image_id,person_id,box,ignored) VALUES(%s,%s,%s,%s)",
                         (target, person, box, ignored))
    detail = client.get(f"/api/v1/gallery/{group}").json()
    assert [p["name"] for p in detail["people"]] == ["left", "wide"]
    assert client.get("/api/v1/gallery").json()["items"][0]["people"] == detail["people"]


def test_detail_sources_dimensions(client):
    with db.connect(True) as conn:
        first = image(conn)
        group = fixture_sql(conn, "SELECT group_id FROM images WHERE id=%s", (first,)).fetchone()[0]
        second = image(conn, group=group)
        hidden = image(conn, group=group)
        fixture_sql(conn, "UPDATE images SET width=200 WHERE id=%s", (second,))
        fixture_sql(conn, "UPDATE images SET trashed_at=now() WHERE id=%s", (hidden,))
        fixture_sql(conn, "INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,1,'extra')", (second,))
        fixture_sql(conn, "INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,1,'repeat')", (second,))
        incomplete = fixture_sql(conn, "INSERT INTO posts(platform,post_key) VALUES('x','incomplete') RETURNING id").fetchone()[0]
        fixture_sql(conn, "INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,'1')", (first, incomplete))
    detail = client.get(f"/api/v1/gallery/{group}?matched_post=2").json()
    assert detail["source_count"] == 3
    assert [s["id"] for s in detail["sources"]] == [1, 2]
    assert detail["sources"][0]["images"] == [
        {"image_id": first, "width": 100, "height": 100},
        {"image_id": second, "width": 200, "height": 100},
    ]
    assert detail["sources"][1]["images"] == [{"image_id": second, "width": 200, "height": 100}]


def test_duplicate_review_orders_names_by_face_center_per_image(client):
    with db.connect(True) as conn:
        first, second = image(conn, faces=False), image(conn, faces=False)
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.9)", (first, second))
        fixture_sql(conn, "INSERT INTO people(name,name_ja) VALUES('A','a'),('B','b'),('ignored',NULL)")
        for target, person, x, width in [(first, 1, 0, 90), (first, 2, 20, 10), (first, 2, 80, 10),
                                         (first, 3, 0, 10), (second, 1, 0, 10), (second, 2, 30, 10)]:
            fixture_sql(conn, "INSERT INTO faces(image_id,person_id,box,ignored) VALUES(%s,%s,%s,%s)",
                        (target, person, [x, 0, width, 10], person == 3))
    pair, = client.get('/api/v1/admin/duplicates').json()
    left, right = pair['images']
    assert [p['name'] for p in left['people']] == ['B', 'A']
    assert [p['name_ja'] for p in right['people']] == ['a', 'b']


def test_duplicate_sources_open_the_corresponding_posts(client):
    with db.connect(True) as conn:
        first, second = image(conn), image(conn)
        fixture_sql(conn, "UPDATE posts SET url='https://example.com/archived' WHERE id=%s", (second,))
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.9)", (first, second))
    pair, = client.get('/api/v1/admin/duplicates').json()
    sources = [member['sources'][0] for member in pair['images']]
    assert [source['key'] for source in sources] == [f'x:{first}', f'x:record:{second}']
    for source in sources:
        assert client.get('/api/v1/posts/' + source['key']).json()['url'] == source['url']


@pytest.mark.parametrize('separate_first', [False, True])
@pytest.mark.parametrize('automatic', [False, True])
def test_duplicate_review_follows_current_groups(client, monkeypatch, separate_first, automatic):
    url = '/api/v1/admin/duplicates'
    with db.connect(True) as conn:
        left, other, copy = [image(conn) for _ in range(3)]
        fixture_sql(conn, "UPDATE images SET phash='0'")
        conn.executemany(sa.insert(model.DuplicateDecision).values(decision='pending'), [dict(a=a, b=b, score=score) for a, b, score in [(left, other, 0.95), (other, copy, 0.8)]])
        config = db.settings(conn)

    def decide(first, second, action):
        assert client.post(url, json={'a': first, 'b': second, 'action': action}).status_code == 200

    def pending():
        return [(row['a'], row['b']) for row in client.get(url, params={'decision': 'pending'}).json()]

    if separate_first:
        decide(left, other, 'separate')
        assert pending() == [(other, copy)]
    if automatic:
        for identifier in (left, copy, other):
            (db.DATA / 'images' / f'{identifier:064x}.jpg').touch()
        monkeypatch.setattr(importer, 'pair_match', lambda *_: importer.duplicate_vision.Match(['whole'], 1))
        importer.consider_pair(left, copy, config)
    else:
        decide(left, copy, 'merge')
    if not separate_first:
        assert pending() == [(left, other)]
        assert client.get(url + '?decision=pending&page=2&page_size=1').json()['total'] == 1
        decide(left, other, 'separate')
    assert pending() == []
    expected = ['auto', 'separate'] if automatic else ['separate', 'merge']
    assert [row['decision'] for row in client.get(url).json()] == expected
    decide(left, copy, 'separate')
    assert pending() == [(other, copy)]


def test_duplicate_review_ranks_eligible_pairs_only(client):
    with db.connect(True) as conn:
        first, second = image(conn), image(conn)
        third = image(conn, group=first)
        fourth = image(conn, group=second)
        conn.executemany(sa.insert(model.DuplicateDecision).values(decision='pending'), [dict(a=a, b=b, score=score) for a, b, score in [(first, second, None), (first, third, 1), (first, fourth, 0.9), (second, third, 0.9)]])
    url = '/api/v1/admin/duplicates?decision=pending'
    assert [(row['a'], row['b']) for row in client.get(url).json()] == [(first, fourth)]
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE images SET trashed_at=now() WHERE id=%s', (fourth,))
    assert [(row['a'], row['b']) for row in client.get(url).json()] == [(second, third)]
    assert client.post('/api/v1/admin/duplicates', json={'a': second, 'b': third, 'action': 'merge'}).status_code == 200
    assert client.get(url).json() == []


def test_duplicate_review_can_scope_to_an_image_group_and_review_counts_are_grouped(client):
    with db.connect(True) as conn:
        first = image(conn)
        member = image(conn, group=fixture_sql(conn, "SELECT group_id FROM images WHERE id=%s", (first,)).fetchone()[0])
        other = image(conn)
        unrelated = image(conn)
        conn.executemany(sa.insert(model.DuplicateDecision).values(decision='pending'), [dict(a=a, b=b, score=score) for a, b, score in [(member, other, 0), (first, other, -0.01), (other, unrelated, 0.7)]])
        fixture_sql(conn, "INSERT INTO duplicate_decisions VALUES(%s,%s,'auto',.99)", (first, member))

    url = '/api/v1/admin/duplicates'
    def scoped(**params):
        return client.get(url, params={'image_id': first, 'page': 1, **params}).json()

    def count():
        return client.get('/api/v1/admin/images', params={'state': 'all', 'image_id': first}).json()[0]['pending_duplicate_count']

    assert [(row['a'], row['b']) for row in scoped()['items']] == [(first, member), (member, other)]
    assert scoped(decision='pending')['total'] == count() == 1
    global_pending = client.get(url, params={'decision': 'pending'}).json()
    assert [(row['a'], row['b']) for row in global_pending] == [(other, unrelated), (member, other)]
    located = scoped(page_size=1, pair=[first, member])
    assert (located['page'], located['total'], located['items'][0]['decision']) == (1, 2, 'auto')
    for action, expected in [('merge', [(other, unrelated)]), ('separate', [])]:
        assert client.post(url, json={'a': member, 'b': other, 'action': action}).is_success
        pending = scoped(decision='pending')
        assert [(row['a'], row['b']) for row in pending['items']] == expected
        assert count() == len(expected)
    assert scoped(decision='separate')['total'] > 0
    assert client.post(url, json={'a': first, 'b': member, 'action': 'delete_a'}).is_success
    assert client.get(url, params={'image_id': first}).status_code == 409


def test_duplicate_review_score_order_and_status_filters(client):
    with db.connect(True) as conn:
        ids = [image(conn) for _ in range(9)]
        for i, (decision, score) in enumerate([('pending', None), ('pending', -.1), ('pending', .5), ('pending', .5), ('auto', .4), ('merge', .3), ('separate', None)]):
            fixture_sql(conn, 'INSERT INTO duplicate_decisions VALUES(%s,%s,%s,%s)', (ids[0], ids[i+1], decision, score))
        for i, outcome, ssim in [(5, 'auto', .9), (6, 'updated', None), (8, 'excluded', .5)]:
            fixture_sql(conn, """INSERT INTO duplicate_checks(a,b,version,outcome,tags,ssim)
                        VALUES(%s,%s,2,%s,ARRAY['whole'],%s)""", (ids[0], ids[i], outcome, ssim))
    url = '/api/v1/admin/duplicates'
    for scope in ({}, {'image_id': ids[0]}):
        params = {**scope, 'decision': 'pending'}
        pending = client.get(url, params=params).json()
        assert [row['b'] for row in pending] == [ids[3], ids[4], ids[2], ids[1]]
        located = client.get(url, params={**params, 'page': 1, 'page_size': 2, 'pair': [ids[0], ids[2]]}).json()
        assert located['page'] == 2 and located['items'] == pending[2:]
        mixed = client.get(url, params=scope).json()
        assert [row['b'] for row in mixed] == [ids[i] for i in (5, 3, 4, 8, 6, 2, 1, 7)]
        located = client.get(url, params={**scope, 'page': 1, 'page_size': 2, 'pair': [ids[0], ids[8]]}).json()
        assert located['page'] == 2 and located['items'] == mixed[2:4]
    def window(direction, member, score, expected, offset, index, **filters):
        params = dict(direction=direction, pair=[ids[0], ids[member]], page=1, page_size=3, **filters)
        if score is not None:
            params['anchor_score'] = score
        response = client.get(url, params=params)
        response.raise_for_status()
        batch = response.json()
        assert [row['b'] for row in batch['items']] == [ids[i] for i in expected]
        assert (batch['offset'], batch['index']) == (offset, index)

    window('next', 3, .5, [4, 8, 6], 2, 0)
    window('previous', 8, .5, [5, 3, 4], 0, 2)
    window('next', 1, None, [2, 1, 7], 5, 2)
    window('next', 7, None, [2, 1, 7], 5, 2)
    window('advance', 7, None, [2, 1, 7], 5, 1)
    window('restore', 5, None, [5, 3, 4], 0, 0)
    window('restore', 8, .5, [4, 2, 1], 1, 1, decision='pending')
    window('restore', 7, None, [4, 2, 1], 1, 2, decision='pending')
    window('advance', 6, .3, [6], 0, 0, decision='merge')
    empty = client.get(url, params=dict(direction='restore', pair=ids[:2], detection='blur', page=1)).json()
    assert (empty['items'], empty['total'], empty['offset'], empty['index']) == ([], 0, 0, 0)
    for decision in ('auto', 'merge', 'separate'):
        assert [row['decision'] for row in client.get(url, params={'decision': decision}).json()] == [decision]
    assert client.get(url, params={'decision': 'invalid'}).status_code == 422


@pytest.mark.parametrize('score,phash,width,decision', [
    (.49, '0', 100, 'pending'),
    (.5, '0', 100, 'pending'),
    (.98, '0', 100, 'auto'),
    (.99, '1f', 100, 'pending'),
    (.99, '0', 200, 'pending'),
])
def test_duplicate_threshold_classification(client, monkeypatch, score, phash, width, decision):
    from PIL import Image
    for identifier in (1, 2):
        Image.new('RGB', (100, 100), 'red').save(db.DATA / 'images' / f'{identifier:064x}.jpg')
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        fixture_sql(conn, "UPDATE images SET phash='0' WHERE id=%s", (a,))
        fixture_sql(conn, 'UPDATE images SET phash=%s,width=%s WHERE id=%s', (phash, width, b))
    monkeypatch.setattr(importer, 'pair_match', lambda *_: importer.duplicate_vision.Match(['whole'], score))
    importer.deduplicate(b)
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT decision FROM duplicate_decisions').fetchone()[0] == decision
    assert [row['decision'] for row in client.get('/api/v1/admin/duplicates').json()] == [decision]
    client.post('/api/v1/admin/duplicates', json={'a': a, 'b': b, 'action': 'separate'})
    importer.deduplicate(b)
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT decision FROM duplicate_decisions').fetchone()[0] == 'separate'
        assert fixture_sql(conn, 'SELECT count(DISTINCT group_id) FROM images').fetchone()[0] == 2


def test_batch_face_edit_partial_failure_retry_and_undo(client):
    with db.connect(True) as conn:
        for _ in range(4):
            image(conn)
        ids = [row[0] for row in fixture_sql(conn, "SELECT id FROM faces ORDER BY id")]
        person = fixture_sql(conn, "INSERT INTO people(name) VALUES('Batch') RETURNING id").fetchone()[0]
    edits = [{"id": id, "revision": 0, "person_id": person} for id in ids]
    edits[1]["revision"] = 1
    edits[2]["person_id"] = person + 100
    edits.append({"id": 9999, "revision": 0})
    response = client.put('/api/v1/admin/faces', json={"faces": edits})
    assert response.status_code == 200
    result = response.json()
    assert result["saved"] == [ids[0], ids[3]]
    assert [(f["id"], f["status"]) for f in result["failures"]] == [(ids[1], 409), (ids[2], 400), (9999, 404)]
    with db.connect() as conn:
        assert [r[0] for r in fixture_sql(conn, "SELECT revision FROM faces ORDER BY id")] == [1, 0, 0, 1]
        assert fixture_sql(conn, "SELECT count(*) FROM review_history").fetchone()[0] == 2
    retry = [{"id": id, "revision": 0, "person_id": person} for id in ids[1:3]]
    assert client.put('/api/v1/admin/faces', json={"faces": retry}).json() == {"saved": ids[1:3], "failures": []}
    for id in ids:
        assert client.post(f'/api/v1/admin/faces/{id}/undo').status_code == 200
    with db.connect() as conn:
        assert all(r[0] is None and not r[1] for r in fixture_sql(conn, "SELECT person_id,locked FROM faces"))


def test_batch_face_edit_validation_and_auth(client):
    with db.connect(True) as conn:
        image(conn)
        id = fixture_sql(conn, "SELECT id FROM faces").fetchone()[0]
    edit = {"id": id, "revision": 0}
    assert client.put('/api/v1/admin/faces', json={"faces": []}).status_code == 422
    assert client.put('/api/v1/admin/faces', json={"faces": [edit, edit]}).status_code == 400
    with db.connect() as conn:
        assert fixture_sql(conn, "SELECT revision FROM faces").fetchone()[0] == 0
        assert fixture_sql(conn, "SELECT count(*) FROM review_history").fetchone()[0] == 0
    client.cookies.clear()
    assert client.put('/api/v1/admin/faces', json={"faces": [edit]}).status_code == 401
