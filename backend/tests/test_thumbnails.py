import hashlib

import pytest
from PIL import Image
from sqlalchemy import select

from app import db, importer, main, thumbnails
from app.schema import Image as ImageRecord
from postgres_fixture import fixture_sql
from test_publisher_management import preview, purge
from test_restart_recovery import RAW
from test_trash import run_restore
from test_workflows import client, image


def get_row(identifier):
    with db.connect() as conn:
        return conn.execute(select(ImageRecord).where(ImageRecord.id == identifier)).fetchone()


def trashed_jpeg(digest=None):
    with db.connect(True) as conn:
        identifier = image(conn, faces=False)
        digest = digest or f'{identifier:064x}'
        name = digest + '.jpg'
        path = db.DATA / 'thumbs' / name
        Image.new('RGB', (40, 30), 'red').save(path)
        fixture_sql(conn, """UPDATE images SET sha256=%s, thumbnail_format='jpeg', thumbnail_sha256=%s,
                     trashed_at=now() WHERE id=%s""",
                     (bytes.fromhex(digest), bytes.fromhex(db.file_hash(path)), identifier))
    return get_row(identifier), path


def test_hidden_jpeg_previews(client):
    row, old = trashed_jpeg()
    with db.connect(True) as conn:
        public = image(conn, faces=False)
        fixture_sql(conn, 'INSERT INTO sources(image_id,post_id,media_key) VALUES(%s,%s,%s)', (row['id'], public, 'hidden'))
    db.init()
    post_url = f'/api/v1/posts/x:{public}/thumbnails/{row["group_id"]}'
    admin_url = f'/api/v1/admin/media/{row["id"]}?thumbnail=true'
    for url in (post_url, admin_url):
        response = client.get(url)
        assert response.status_code == 200 and response.headers['content-type'] == 'image/jpeg'
        assert response.content == old.read_bytes()
    assert client.get(post_url).headers['cache-control'] == 'no-store'
    assert client.get(main.variant_url(row, 'thumbnail')).status_code == 404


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
def test_legacy_thumbnail_cleanup(client, tmp_path, monkeypatch, action):
    source = tmp_path / 'source.png'
    Image.new('RGB', (12, 22)).save(source)
    row, old = trashed_jpeg(db.file_hash(source))
    monkeypatch.setattr(importer, 'IMPORT', tmp_path)
    original = old.read_bytes()
    with main.MediaRead() as reads:
        pinned, _ = reads.thumbnail(row)
        if action == 'restore':
            assert run_restore(client, row['id'], directory='')['status'] == 'done'
        else:
            assert purge(client, preview(client)['scope_token'], []).status_code == 200
        assert db.cleanup_deleted_files() == 0
        assert not old.exists()
        assert pinned.read_bytes() == original
    if action == 'restore':
        current = get_row(row['id'])
        assert current['thumbnail_format'] == 'webp'
        restored = old.parent / thumbnails.name(current)
        assert current['thumbnail_sha256'] == db.file_hash(restored)
        with Image.open(restored) as result:
            assert result.size == (12, 22)
    else:
        assert not old.with_suffix('.webp').exists()
        assert get_row(row['id']) is None
