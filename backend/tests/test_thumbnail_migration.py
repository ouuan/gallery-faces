from sqlalchemy import select
from app.schema import Image as ImageRecord
from postgres_fixture import fixture_sql
import hashlib
from io import BytesIO
import threading

from PIL import Image
import pytest

from app import db, importer, main, thumbnails, worker
from test_publisher_management import preview, purge
from test_restart_recovery import crash, RAW
from test_trash import run_restore
from test_workflows import client, image


def get_row(identifier):
    with db.connect() as conn:
        return conn.execute(select(ImageRecord).where(ImageRecord.id == identifier)).fetchone()


def legacy(hidden=False, digest=None):
    with db.connect(True) as conn:
        identifier = image(conn, faces=False)
        digest = digest or f'{identifier:064x}'
        name = digest + '.jpg'
        path = db.DATA / 'thumbs' / name
        Image.new('RGB', (40, 30), 'red').save(path)
        fixture_sql(conn, 'UPDATE images SET sha256=%s,thumbnail_sha256=%s,trashed_at=CASE WHEN %s THEN now() END WHERE id=%s',
                     (bytes.fromhex(digest), bytes.fromhex(db.file_hash(path)), hidden, identifier))
    return get_row(identifier), path


@pytest.mark.parametrize('phase', ['temporary', 'published', 'committed'])
def test_crash_migration_and_pinned_reads(client, tmp_path, phase):
    row, old = legacy()
    original = old.read_bytes()
    old_url = main.variant_url(row, 'thumbnail')
    crash(tmp_path, f'''
import os
from pathlib import Path
from app import db, thumbnails
from app.schema import Image
from sqlalchemy import select
with db.connect() as conn:
    row = conn.execute(select(Image)).fetchone()
if {phase!r} == 'temporary':
    Path.replace = lambda *_: os._exit(73)
elif {phase!r} == 'published':
    thumbnails.record = lambda *_: os._exit(73)
thumbnails.convert(row)
os._exit(73)
''')
    committed = phase == 'committed'
    assert get_row(row['id'])['thumbnail_format'] == ('webp' if committed else 'jpeg')
    assert old.with_suffix('.webp').exists() == (phase != 'temporary')
    assert old.exists()
    assert client.get(old_url).status_code == (404 if committed else 200)
    worker.cleanup_interrupted_files()
    with main.MediaRead() as reads:
        pinned, _ = reads.thumbnail(row)
        thumbnails.migrate(threading.Event())
        assert db.cleanup_deleted_files() == 0
        assert pinned.read_bytes() == original
    current = get_row(row['id'])
    path = old.with_suffix('.webp')
    assert current['thumbnail_sha256'] == db.file_hash(path)
    assert not old.exists() and not list(old.parent.glob('.asset-*'))
    assert client.get(old_url).status_code == 404
    url = main.variant_url(current, 'thumbnail', True)
    response = client.get(url)
    assert response.status_code == 200 and response.content == path.read_bytes()
    assert response.headers['etag'] == f'"{current["thumbnail_sha256"]}"'
    assert response.headers['content-type'] == 'image/webp'
    assert path.name in response.headers['content-disposition']
    assert client.head(url, headers={'If-None-Match': response.headers['etag']}).status_code == 304
    assert client.get(url, headers={'Range': 'bytes=0-11'}).content == response.content[:12]
    before = path.stat()
    thumbnails.migrate(threading.Event())
    assert path.stat().st_ino == before.st_ino
    with db.connect() as conn:
        assert not fixture_sql(conn, 'SELECT 1 FROM tasks').fetchone()


@pytest.mark.parametrize('source', ['original', 'mounted', 'display', 'thumbnail'])
def test_source_priority_and_hidden_previews(client, tmp_path, monkeypatch, source):
    mounted = tmp_path / 'mounted.png'
    geometry = {'original': (320, 640), 'mounted': (80, 20), 'display': (20, 80), 'thumbnail': (40, 30)}
    Image.new('RGB', geometry['mounted']).save(mounted)
    row, old = legacy(hidden=True, digest=db.file_hash(mounted) if source == 'mounted' else None)
    original = db.DATA / 'originals' / (row['sha256'] + '.png')
    display = db.DATA / 'images' / row['filename']
    exif = Image.Exif()
    exif[274] = 6
    if source == 'original':
        Image.new('RGB', (1280, 640)).save(original, exif=exif)
    else:
        original.write_bytes(b'broken')
    if source != 'thumbnail':
        Image.new('RGB', geometry['display']).save(display)
    monkeypatch.setattr(importer, 'IMPORT', tmp_path)
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET original_extension='.png' WHERE id=%s", (row['id'],))
        fixture_sql(conn, 'INSERT INTO import_locations VALUES(%s,%s)', (row['id'], mounted.name))
        public = image(conn, faces=False)
        fixture_sql(conn, 'INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,%s)', (row['id'], public, 'hidden'))
    thumbnails.migrate(threading.Event())
    db.cleanup_deleted_files()
    post_url = f'/api/v1/posts/x:{public}/thumbnails/{row["group_id"]}'
    admin_url = f'/api/v1/admin/media/{row["id"]}?thumbnail=true'
    for url in (post_url, admin_url):
        response = client.get(url)
        assert response.status_code == 200 and response.headers['content-type'] == 'image/webp'
        with Image.open(BytesIO(response.content)) as decoded:
            assert decoded.format == 'WEBP' and decoded.size == geometry[source]
    assert client.get(post_url).headers['cache-control'] == 'no-store'
    assert client.get(main.variant_url(get_row(row['id']), 'thumbnail')).status_code == 404
    assert not old.exists()


def test_missing_source_does_not_block_or_change_hash(client, caplog):
    missing, broken = legacy()
    other, _ = legacy()
    broken.write_bytes(b'broken')
    thumbnails.migrate(threading.Event())
    assert get_row(missing['id'])['thumbnail_sha256'] == missing['thumbnail_sha256']
    assert get_row(missing['id'])['thumbnail_format'] == 'jpeg' and broken.exists()
    assert get_row(other['id'])['thumbnail_format'] == 'webp'
    assert f"image {missing['id']}" in caplog.text
    Image.new('RGB', (8, 8)).save(broken)
    thumbnails.migrate(threading.Event())
    assert get_row(missing['id'])['thumbnail_format'] == 'webp'


def test_import_writes_webp_without_worker(client, tmp_path):
    source = tmp_path / 'image.png'
    Image.new('RGB', (15, 10)).save(source)
    row = get_row(importer.import_file(source, RAW))
    path = db.DATA / 'thumbs' / thumbnails.name(row)
    with Image.open(path) as decoded:
        assert decoded.format == 'WEBP' and decoded.size == (15, 10)
    assert row['thumbnail_format'] == 'webp' and not path.with_suffix('.jpg').exists()
    assert row['thumbnail_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize('action', ['restore', 'purge'])
def test_concurrent_change_wins_over_migration(client, tmp_path, monkeypatch, action):
    source = tmp_path / 'source.png'
    Image.new('RGB', (12, 22)).save(source)
    row, old = legacy(hidden=True, digest=db.file_hash(source))
    monkeypatch.setattr(importer, 'IMPORT', tmp_path)
    encoded, resume = threading.Event(), threading.Event()
    encode = thumbnails.encode

    def pause(image, output):
        encode(image, output)
        if threading.current_thread() is migration:
            encoded.set()
            assert resume.wait(10)

    monkeypatch.setattr(thumbnails, 'encode', pause)
    migration = threading.Thread(target=thumbnails.migrate, args=(threading.Event(),))
    migration.start()
    try:
        assert encoded.wait(10)
        if action == 'restore':
            assert run_restore(client, row['id'], directory='')['status'] == 'done'
        else:
            assert purge(client, preview(client)['scope_token'], []).status_code == 200
    finally:
        resume.set()
        migration.join(10)
    assert not migration.is_alive()
    assert db.cleanup_deleted_files() == 0
    assert not old.exists()
    if action == 'purge':
        assert not old.with_suffix('.webp').exists()
    if action == 'restore':
        current = get_row(row['id'])
        restored = old.parent / thumbnails.name(current)
        assert current['thumbnail_sha256'] == db.file_hash(restored)
        with Image.open(restored) as result:
            assert result.size == (12, 22)
    else:
        assert get_row(row['id']) is None
