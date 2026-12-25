from postgres_fixture import fixture_sql
import json
from types import SimpleNamespace

from app import db, importer, monitors, worker
from psycopg.types.json import Jsonb as jsonb
from app.download_round import DownloadRound
from app.metadata import metadata
from test_monitors import create, get_task
from test_restart_recovery import RAW, source
from test_workflows import client, image


def test_manual_incremental_update_precedes_backfill(client, ready_accounts):
    manual = create(client)
    history = create(client, username='bob')
    for monitor in (manual, history):
        monitors.edit(monitor['id'], monitors.Edit(paused=True))
    backfill = monitors.batch(monitors.Batch(ids=[history['id']], action='download', start='2020-01-01T00:00:00Z'))[0]
    update = monitors.batch(monitors.Batch(ids=[manual['id']], action='update'))[0]
    for expected, subtype, tier in [(update, 'monitor_now', 'scheduled'), (backfill, 'account', 'bulk')]:
        task = worker.claim(('monitor', 'download'))
        assert (task['id'], task['subtype'], task['tier']) == (expected['task_id'], subtype, tier)


def test_io_origin_rotation_and_derived_work(client, ready_accounts, tmp_path, monkeypatch):
    api = '/api/v1/admin'
    def submit(*urls):
        return [row['task_id'] for row in client.post(api + '/import', json={'urls': urls}).json()]

    batch = submit('https://x.com/alice/media', 'https://x.com/alice/status/1', 'https://x.com/i/lists/123')
    assert [(get_task(key)['subtype'], get_task(key)['tier']) for key in batch] == [
        ('account', 'bulk'), ('post', 'single'), ('list', 'bulk')]
    posts = submit('https://x.com/alice/status/2', 'https://instagram.com/p/two')
    assert [get_task(key)['tier'] for key in posts] == ['single', 'single']
    monitor = create(client)
    initial = get_task(monitor['task_id'])
    assert (initial['subtype'], initial['tier']) == ('monitor_initial', 'scheduled')
    monitors.schedule_due()
    assert get_task(initial['id']) == initial
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (initial['id'],))
    monitors.schedule_due()
    scheduled = get_task(monitors.listing()[0]['active_task_id'])
    assert monitors.batch(monitors.Batch(action='update', ids=[monitor['id']]))[0]['conflict'].existing[0].id == scheduled['id']
    assert get_task(scheduled['id']) == scheduled
    items = client.post(api + '/import', json={'urls': ['https://instagram.com/p/one', '', 'https://instagram.com/p/one/']}).json()
    assert [row['status'] for row in items] == ['queued', 'duplicate']
    single = items[0]['task_id']
    assert get_task(single)['tier'] == 'single'
    kinds = ('download', 'monitor')
    singles = [batch[1], *posts, single]
    assert [worker.claim(kinds)['id'] for _ in singles] == singles
    task = worker.claim(kinds)
    assert (task['id'], task['subtype'], task['tier']) == (scheduled['id'], 'monitor_scheduled', 'scheduled')
    worker.recover_tasks()
    assert [worker.claim(kinds)['id'] for _ in singles] == singles
    task = worker.claim(kinds)
    download = DownloadRound(task['id'], task['rounds'])
    path = source(tmp_path)
    download.stage(path, metadata(RAW, path.name), tmp_path)
    download.import_ready()
    with db.connect(True) as conn:
        bulk = db.schedule_detection(conn, image(conn))
        highres = db.schedule_detection(conn, image(conn), 'highres')
        fixture_sql(conn, "UPDATE tasks SET status='failed' WHERE id=%s", (task['id'],))
    retry = client.post(f"{api}/tasks/{task['id']}/retry").json()['task_id']
    assert (get_task(retry)['tier'], get_task(retry)['payload']) == ('scheduled', task['payload'])
    compute = ('deduplicate', 'detect', 'rematch')
    assert worker.claim(compute)['id'] == highres
    duplicate = worker.claim(compute)
    assert (duplicate['subtype'], duplicate['tier']) == ('deduplicate', 'scheduled')
    worker.execute(duplicate)
    detect = worker.claim(compute)
    assert detect['image_id'] == duplicate['image_id']
    assert (detect['subtype'], detect['tier']) == ('auto', 'scheduled')
    monkeypatch.setattr(worker, 'Vision', lambda: SimpleNamespace(detect=lambda *args, **kw: [([1, 1, 5, 5], b'x')]))
    worker.execute(detect)
    match = worker.claim(('detect', 'rematch'))
    assert (match['subtype'], match['tier'], match['image_id']) == ('unknown', 'scheduled', detect['image_id'])
    assert worker.claim(('detect', 'rematch'))['id'] == bulk


def test_only_blocking_library_match_is_expedited(client):
    with db.connect(True) as conn:
        other, target = image(conn), image(conn)
        db.schedule_rematch(conn)
        scheduled = db.schedule_detection(conn, image(conn), tier='scheduled')
        manual = db.schedule_detection(conn, target, 'highres')
    kinds = ('detect', 'rematch')
    prerequisite = worker.claim(kinds)
    assert (prerequisite['image_id'], prerequisite['kind'], prerequisite['tier']) == (target, 'rematch', 'maintenance')
    assert worker.claim(kinds)['id'] == scheduled
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE tasks SET status='done' WHERE id=%s", (prerequisite['id'],))
    assert worker.claim(kinds)['id'] == manual
    assert worker.claim(kinds)['image_id'] == other


def test_directory_counts_visible_on_commit_and_imports_idempotently(client, tmp_path, monkeypatch):
    directory = tmp_path / 'fixtures'
    directory.mkdir()
    monkeypatch.setattr(importer, 'IMPORT', directory)
    photo = source(directory)
    photo.with_suffix('.json').write_text(json.dumps(RAW))
    (directory / 'bad.png').touch()
    task_id = client.post('/api/v1/admin/import', json={'directory': '.'}).json()[0]['task_id']
    query = '/api/v1/admin/tasks?has_imported=true'
    task = worker.claim(('import',))
    importer.import_file(photo, RAW, task_id=task_id)
    assert [row['id'] for row in client.get(query + '&status=running').json()['items']] == [task_id]
    worker.recover_tasks()
    worker.execute(worker.claim(('import',)))
    failed = client.get(query + '&status=failed').json()
    assert failed['total'] == 1 and failed['items'][0]['id'] == task['id']
    assert client.post(f'/api/v1/admin/tasks/{task_id}/retry').status_code == 200
    (directory / 'bad.png').unlink()
    worker.execute(worker.claim(('import',)))
    assert client.get('/api/v1/admin/tasks?kind=deduplicate&status=queued').json()['total'] == 1
    result = get_task(task_id)['result']
    assert {key: result.get(key, 0) for key in ('imported', 'skipped_existing', 'skipped_trashed')} == {
        'imported': 1, 'skipped_existing': 0, 'skipped_trashed': 0}
    client.post('/api/v1/admin/import', json={'directory': '.'})
    worker.execute(worker.claim(('import',)))
    assert client.get(query).json()['total'] == 1


def test_filter_unions_intersections_count_and_page(client):
    with db.connect(True) as conn:
        for kind, payload, status, tier, count in [
            ('monitor', {}, 'failed', 'bulk', 2), ('download', {'url': 'https://x.com/a/status/2'}, 'failed', 'bulk', 1),
            ('download', {'url': 'https://x.com/a'}, 'failed', 'bulk', 3), ('import', {}, 'done', 'bulk', 1),
            ('download', {'url': 'https://x.com/a/status/3'}, 'failed', 'single', 1), ('monitor', {}, 'failed', 'bulk', 0)]:
            fixture_sql(conn, 'INSERT INTO tasks(kind,payload,status,tier,result) VALUES(%s,%s,%s,%s,%s)',
                         (kind, jsonb(payload), status, tier, jsonb({'imported': count, 'skipped_trashed': 1})))
    query = '/api/v1/admin/tasks?kind=monitor&subtype=post&tier=bulk&status=failed&has_imported=true&page_size=1'
    for page, kind in [(1, 'download'), (2, 'monitor'), (3, 'monitor')]:
        data = client.get(query + f'&page={page}').json()
        assert (data['page'], data['total'], [row['kind'] for row in data['items']]) == (min(page, 2), 2, [kind])


def test_cancelled_recheck_requires_explicit_retry(client):
    from app import duplicate_backfill, duplicate_vision
    with db.connect(True) as conn:
        a, b = image(conn), image(conn)
        fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)', (a,b,duplicate_vision.VERSION))
        identifier = duplicate_backfill.ensure_recheck_task(conn)
    url = f'/api/v1/admin/tasks/{identifier}'
    assert client.post(url + '/cancel').is_success
    assert worker.claim(('duplicate_recheck',)) is None
    with db.connect() as conn:
        assert duplicate_backfill.ensure_recheck_task(conn) == identifier
        assert fixture_sql(conn, 'SELECT count(*) FROM duplicate_rechecks').fetchone()[0] == 1
    assert client.post(url + '/retry').is_success
    assert worker.claim(('duplicate_recheck',))['id'] == identifier
    assert worker.claim(('duplicate_recheck',)) is None


def test_retry_keeps_recheck_progress(client, monkeypatch):
    from app import duplicate_backfill, duplicate_vision
    with db.connect(True) as conn:
        first, *others = [image(conn) for _ in range(10)]
        for other in others:
            fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)',
                        (first, other, duplicate_vision.VERSION))
    monkeypatch.setattr(importer, 'consider_pair', lambda *args, **kwargs: None)
    kinds = ('duplicate_recheck',)
    task = worker.claim(kinds)
    worker.execute(task)
    url = f"/api/v1/admin/tasks/{task['id']}"
    assert client.post(url + '/cancel').is_success
    retried = client.post(url + '/retry').json()['task']
    assert (retried['done'], retried['total']) == (8, 9)
    worker.execute(worker.claim(kinds))
    with db.connect() as conn:
        assert duplicate_backfill.recheck_progress(conn) == dict(total=9, completed=9, pending=0, deferred=0)


def test_recheck_counts_once_and_checkpoints_before_restart(client, monkeypatch):
    from sqlalchemy import event
    from app import duplicate_backfill, duplicate_vision
    from app.database import engine

    with db.connect(True) as conn:
        first, *others = [image(conn) for _ in range(11)]
        for other in others:
            fixture_sql(conn, 'INSERT INTO duplicate_rechecks(a,b,version) VALUES(%s,%s,%s)',
                        (first, other, duplicate_vision.VERSION))
    monkeypatch.setattr(importer, 'consider_pair', lambda *args, **kwargs: None)
    counts = []

    def trace(conn, cursor, statement, params, context, many):
        if 'duplicate_rechecks' in statement and 'count(' in statement.lower():
            counts.append(statement)

    event.listen(engine(), 'before_cursor_execute', trace)
    try:
        kinds = ('duplicate_recheck',)
        task = worker.claim(kinds)
        assert len(counts) == 1
        assert duplicate_backfill.recheck_step(task['id'])
        worker.recover_tasks()
        resumed = worker.claim(kinds)
        assert (resumed['id'], resumed['done'], resumed['total']) == (task['id'], 1, 10)
        worker.execute(resumed)
        assert get_task(task['id'])['done'] == 9
        worker.execute(worker.claim(kinds))
        assert get_task(task['id'])['done'] == 10
        assert worker.claim(kinds) is None
        assert len(counts) == 1
    finally:
        event.remove(engine(), 'before_cursor_execute', trace)
