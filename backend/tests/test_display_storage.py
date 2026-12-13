from postgres_fixture import fixture_sql
import io
import threading
import time
from zipfile import ZipFile

import pytest
from PIL import Image, ImageOps

from app import cache_status, db, display_migration, importer, main, media_cache, vision
from test_restart_recovery import RAW, crash
from test_workflows import client


def imported(path):
    identifier = importer.import_file(path, RAW)
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET detection='done' WHERE id=%s", (identifier,))
        return media_cache.active(conn, identifier)


def test_import_preparation_does_not_block_admin_write(client, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    source = tmp_path / 'source.png'
    Image.new('RGB', (128, 96), 'red').save(source)
    started, release = threading.Event(), threading.Event()
    encode = importer.thumbnails.encode

    def pause(*args):
        started.set()
        assert release.wait(10)
        return encode(*args)

    monkeypatch.setattr(importer.thumbnails, 'encode', pause)
    with ThreadPoolExecutor() as pool:
        imported = pool.submit(importer.import_file, source, RAW)
        try:
            assert started.wait(10)
            with db.connect(True, wait=False) as conn:
                fixture_sql(conn, "UPDATE settings SET value='edited' WHERE key='site_title'")
        finally:
            release.set()
        assert imported.result(timeout=10)


@pytest.mark.parametrize('encoding', ['JPEG', 'PNG', 'WEBP', 'AVIF'])
def test_original_is_inline_and_downloadable(client, tmp_path, encoding):
    source = tmp_path / 'source.jpg'
    image = Image.new('RGB' if encoding == 'JPEG' else 'RGBA', (25, 17), 'red')
    image.save(source, encoding)
    row = imported(source)
    urls = main.media_urls(row)
    assert row['display_mode'] == 'original' and row['image_sha256'] == row['sha256']
    assert list((db.DATA / 'images').iterdir()) == []
    for url in [urls['image_url'], f'/api/v1/admin/media/{row["id"]}', urls['download_url']]:
        response = client.get(url)
        assert response.status_code == 200 and response.content == source.read_bytes()
        assert response.headers['content-type'] == 'image/' + encoding.lower()
        assert ('content-disposition' in response.headers) == (url == urls['download_url'])
    preflight = client.post('/api/v1/gallery/downloads', json={'group_ids': [row['group_id']]}).json()
    assert preflight['display_count'] == preflight['thumbnail_count'] == 0
    with ZipFile(io.BytesIO(client.get(preflight['download_url']).content)) as archive:
        name, = archive.namelist()
        assert name.endswith(importer.SUFFIXES[encoding]) and archive.read(name) == source.read_bytes()
    status = cache_status.status()
    assert [sum(item[key] for key in ('present', 'missing', 'evicted', 'lost', 'unknown')) for item in status['inventory']] == [0, 1]
    assert status['activity_24h'][0]['hits'] == 0 and status['activity_24h'][1]['hits'] > 0
    now = time.time()
    assert [item.variant for item in media_cache.candidates(['image', 'original'], now, now)] == ['original']


@pytest.mark.parametrize('orientation', [2, 6])
def test_faces_and_crops_use_oriented_coordinates(client, tmp_path, orientation):
    source = tmp_path / 'orientation.jpg'
    image = Image.new('RGB', (48, 24), 'blue')
    image.paste('red', (0, 0, 24, 24))
    exif = Image.Exif()
    exif[274] = orientation
    image.save(source, exif=exif)
    row = imported(source)
    with Image.open(source) as raw:
        expected = ImageOps.exif_transpose(raw)
    assert (row['width'], row['height']) == expected.size
    assert tuple(vision.oriented_bgr(source)[3, 3][::-1]) == expected.getpixel((3, 3))
    with Image.open(io.BytesIO(main.cropped_image(source, (1, 1, 8, 8)).body)) as crop:
        assert crop.getpixel((2, 2)) == expected.getpixel((3, 3))


def test_migrate_only_after_verified_original(client, tmp_path, monkeypatch):
    source = tmp_path / 'source.png'
    Image.new('RGB', (20, 10), 'blue').save(source)
    monkeypatch.setattr(importer, 'IMPORT', tmp_path)
    row = imported(source)
    display = db.DATA / 'images' / row['filename']
    with Image.open(source) as image:
        importer.encode_display(image, display)
    old_hash = db.file_hash(display)
    with db.connect(True) as conn:
        fixture_sql(conn, "UPDATE images SET display_mode='legacy',display_sha256=%s", (bytes.fromhex(old_hash),))
    original = media_cache.asset_path(row, 'original')
    original.unlink()
    offline = source.rename(tmp_path / 'offline')
    display_migration.migrate_one(row['id'])
    old_url = f'/api/v1/media/by-hash/image/{old_hash}'
    assert client.get(old_url).content == display.read_bytes()
    offline.rename(source)
    with display.open('rb') as pinned:
        crash(tmp_path, f'''
import os
from app import display_migration, importer
from pathlib import Path
importer.IMPORT = Path({str(tmp_path)!r})
importer.retire_display = lambda *_: os._exit(73)
display_migration.migrate_one({row['id']})
''')
        assert client.get(old_url).content == display.read_bytes()
        display_migration.migrate_one(row['id'])
        display_migration.migrate_one(row['id'])
        assert display.exists() and not db.cleanup_deleted_files() and not display.exists()
        assert pinned.read() and original.read_bytes() == source.read_bytes()
    assert client.get(old_url).status_code == 404
    assert client.get(main.variant_url(row, 'image')).content == source.read_bytes()


def test_shared_recovery(client, tmp_path, monkeypatch):
    source = tmp_path / 'source.png'
    Image.new('RGB', (13, 11)).save(source)
    monkeypatch.setattr(importer, 'IMPORT', tmp_path)
    row = imported(source)
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE images SET original_evicted=true WHERE id=%s', (row['id'],))
        row = media_cache.active(conn, row['id'])
    media_cache.asset_path(row, 'original').unlink()
    started, release = threading.Event(), threading.Event()
    restore = media_cache.recover_original

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return restore(*args, **kwargs)

    monkeypatch.setattr(media_cache, 'recover_original', slow)
    preview = media_cache.prefetch(row, 'image')
    try:
        assert started.wait(10)
        assert media_cache.prefetch(row, 'original') is preview
    finally:
        release.set()
    preview.result(timeout=10)
    assert client.get(main.variant_url(row, 'image')).content == source.read_bytes()
    assert [item['recoveries'] for item in cache_status.status()['activity_24h']] == [0, 1]


def test_animation_only_downloads_as_animation(client, tmp_path):
    source = tmp_path / 'animated.webp'
    first = Image.new('RGB', (16, 16), 'red')
    first.save(source, lossless=True, save_all=True, append_images=[Image.new('RGB', first.size, 'blue')])
    row = imported(source)
    urls = main.media_urls(row)
    assert row['display_mode'] == 'frame' and row['image_sha256'] != row['sha256']
    with Image.open(io.BytesIO(client.get(urls['image_url']).content)) as display:
        assert display.format == 'JPEG' and display.getpixel((0, 0))[0] > 250
    assert client.get(urls['download_url']).content == source.read_bytes()
    assert [item['present'] for item in cache_status.status()['inventory']] == [1, 1]
