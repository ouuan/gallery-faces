from postgres_fixture import fixture_sql
import cv2
import numpy as np
import pytest
from PIL import Image
from skimage import data

from app import db, duplicate_backfill, duplicate_index, duplicate_vision, importer
from test_workflows import client, image


def store(tmp_path, number, pixels):
    path = tmp_path / f'photo-{number}.png'
    Image.fromarray(pixels).save(path)
    return importer.import_file(path, {'category': 'twitter', 'tweet_id': str(number), 'num': 1,
                                      'user': {'name': 'alice'}})


@pytest.mark.parametrize('variant,decision,kind', [('crop', 'pending', 'crop'), ('pattern', 'pending', 'crop'),
                                                   ('padding', 'auto', 'padding')])
def test_import_finds_transformed_versions(client, tmp_path, variant, decision, kind):
    photo = data.astronaut()
    if variant == 'crop':
        other = cv2.resize(photo[100:409, 57:381], (216, 206), interpolation=cv2.INTER_AREA)
    else:
        other = np.pad(photo, ((34, 12), (20, 76), (0, 0)), constant_values=236)
        if variant == 'pattern':
            other[:, -64:] = cv2.blur(np.resize(photo, other[:, -64:].shape), (21, 21))
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, other)
    result, = client.get('/api/v1/admin/duplicates').json()
    assert (result['a'], result['b'], result['decision'], result['match_type']) == (first, second, decision, kind)
    assert result['score'] > .94 and len(result['overlap_rects']) == 2
    if variant == 'crop':
        with db.connect() as connection:
            hashes = [int(row[0], 16) for row in fixture_sql(connection, 'SELECT phash FROM images')]
            assert (hashes[0] ^ hashes[1]).bit_count() > 10


def test_local_change_rejected_before_queue_and_on_legacy_review(client, tmp_path):
    photo = data.astronaut()
    changed = photo.copy()
    changed[99:106, 195:207] = photo[109:116, 195:207]
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, changed)
    store(tmp_path, 3, changed[60:420, 70:430])
    with db.connect(True) as connection:
        assert fixture_sql(connection, 'SELECT kind FROM duplicate_checks WHERE a=%s AND b=%s', (first, second)).fetchone()[0] == 'different'
        assert not fixture_sql(connection, 'SELECT 1 FROM duplicate_decisions WHERE a=%s', (first,)).fetchone()
        fixture_sql(connection, 'DELETE FROM duplicate_checks WHERE a=%s AND b=%s', (first, second))
        fixture_sql(connection, "INSERT INTO duplicate_decisions VALUES(%s,%s,'pending',.99)", (first, second))
        fixture_sql(connection, 'INSERT INTO duplicate_backfill(image_id) VALUES(%s)', (first,))
    assert duplicate_backfill.step()
    db.init()
    assert duplicate_backfill.step()
    with db.connect() as connection:
        assert fixture_sql(connection, 'SELECT outcome FROM duplicate_checks WHERE a=%s AND b=%s', (first, second)).fetchone()[0] == 'withdrawn'
        assert not fixture_sql(connection, 'SELECT 1 FROM duplicate_decisions WHERE a=%s', (first,)).fetchone()
    assert client.get('/api/v1/admin/duplicates/backfill').json()['pairs']['withdrawn'] == 1


def test_backfill_defers_and_resumes_using_local_original(client, tmp_path, monkeypatch):
    photo = data.astronaut()
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, photo[24:312, 48:384])
    with db.connect(True) as connection:
        fixture_sql(connection, 'DELETE FROM duplicate_decisions')
        fixture_sql(connection, 'DELETE FROM duplicate_checks')
        fixture_sql(connection, 'DELETE FROM duplicate_features')
        fixture_sql(connection, 'DELETE FROM duplicate_word_lists')
        fixture_sql(connection, 'INSERT INTO duplicate_backfill(image_id) SELECT id FROM images')
        row = fixture_sql(connection, 'SELECT * FROM images WHERE id=%s', (second,)).fetchone()
    monkeypatch.setattr(duplicate_index.media_cache, 'start_recovery', lambda *_: pytest.fail('background network fetch'))
    assert not (db.DATA / 'images' / row['filename']).exists()
    original = db.DATA / 'originals' / row['original_filename']
    original.rename(tmp_path / 'cold.png')
    while duplicate_backfill.step():
        pass
    with db.connect(True) as connection:
        assert fixture_sql(connection, 'SELECT count(*) FROM duplicate_backfill WHERE retry_at IS NOT NULL').fetchone()[0] >= 1
        fixture_sql(connection, 'UPDATE duplicate_backfill SET retry_at=NULL')
    (tmp_path / 'cold.png').rename(original)
    while duplicate_backfill.step():
        pass
    result, = client.get('/api/v1/admin/duplicates?decision=pending').json()
    assert [result['a'], result['b']] == [first, second]


def test_manual_judgment_during_verification_wins(client, tmp_path, monkeypatch):
    first = store(tmp_path, 1, data.astronaut())
    second = store(tmp_path, 2, data.astronaut()[12:460, 70:430])
    with db.connect(True) as connection:
        fixture_sql(connection, 'DELETE FROM duplicate_checks')
        config = db.settings(connection)
    def edit(*args):
        assert client.post('/api/v1/admin/duplicates', json={'a': first, 'b': second, 'action': 'separate'}).is_success
        return duplicate_vision.Match('different')
    monkeypatch.setattr(importer, 'pair_match', edit)
    importer.consider_pair(first, second, config, local=True)
    result, = client.get('/api/v1/admin/duplicates').json()
    assert result['decision'] == 'separate'


def test_segment_lookup_preserves_radius_and_uses_indexes(client, tmp_path):
    first = store(tmp_path, 1, np.zeros((30, 30, 3), np.uint8))
    with db.connect(True) as connection:
        fixture_sql(connection, "UPDATE images SET phash='0007000700030003' WHERE id=%s", (first,))
        assert duplicate_index.hash_candidates(connection, ['0']) == {first}
        fixture_sql(connection, "UPDATE images SET phash='0007000700070003' WHERE id=%s", (first,))
        assert not duplicate_index.hash_candidates(connection, ['0'])


def test_word_frequency_cutoff_includes_hidden_documents(client):
    with db.connect(True) as connection:
        group = fixture_sql(connection, 'INSERT INTO duplicate_groups DEFAULT VALUES RETURNING id').fetchone()[0]
        for identifier in range(1, 258):
            fixture_sql(connection, 'INSERT INTO images(id,sha256,filename,width,height,group_id,hidden) VALUES(%s,%s,%s,1,1,%s,%s)',
                               (identifier, str(identifier), 'test.jpg', group, identifier > 2))
            duplicate_index.save_words(connection, identifier, [0, 10, 16] if identifier <= 2 else [0])
        row = fixture_sql(connection, 'SELECT * FROM images WHERE id=1').fetchone()
        descriptor = duplicate_vision.extract(np.zeros((30, 30, 3), np.uint8))
        assert duplicate_index.candidates(connection, row, descriptor) == []
        fixture_sql(connection, 'DELETE FROM images WHERE id=257')
        assert duplicate_index.candidates(connection, row, descriptor) == [2]
