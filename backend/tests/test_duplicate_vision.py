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
            hashes = [int(row[0], 16) for row in connection.execute('SELECT phash FROM images')]
            assert (hashes[0] ^ hashes[1]).bit_count() > 10


def test_local_change_rejected_before_queue_and_on_legacy_review(client, tmp_path):
    photo = data.astronaut()
    changed = photo.copy()
    changed[99:106, 195:207] = photo[109:116, 195:207]
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, changed)
    store(tmp_path, 3, changed[60:420, 70:430])
    with db.connect(True) as connection:
        assert connection.execute('SELECT kind FROM duplicate_checks WHERE a=? AND b=?', (first, second)).fetchone()[0] == 'different'
        assert not connection.execute('SELECT 1 FROM duplicate_decisions WHERE a=?', (first,)).fetchone()
        connection.execute('DELETE FROM duplicate_checks WHERE a=? AND b=?', (first, second))
        connection.execute("INSERT INTO duplicate_decisions VALUES(?,?,'pending',.99)", (first, second))
        connection.execute('INSERT INTO duplicate_backfill(image_id) VALUES(?)', (first,))
    assert duplicate_backfill.step()
    db.init()
    assert duplicate_backfill.step()
    with db.connect() as connection:
        assert connection.execute('SELECT outcome FROM duplicate_checks WHERE a=? AND b=?', (first, second)).fetchone()[0] == 'withdrawn'
        assert not connection.execute('SELECT 1 FROM duplicate_decisions WHERE a=?', (first,)).fetchone()
    assert client.get('/api/v1/admin/duplicates/backfill').json()['pairs']['withdrawn'] == 1


def test_backfill_defers_and_resumes_using_local_original(client, tmp_path, monkeypatch):
    photo = data.astronaut()
    first = store(tmp_path, 1, photo)
    second = store(tmp_path, 2, photo[24:312, 48:384])
    with db.connect(True) as connection:
        connection.execute('DELETE FROM duplicate_decisions')
        connection.execute('DELETE FROM duplicate_checks')
        connection.execute('DELETE FROM duplicate_features')
        connection.execute('DELETE FROM duplicate_word_lists')
        connection.execute('INSERT INTO duplicate_backfill(image_id) SELECT id FROM images')
        row = connection.execute('SELECT * FROM images WHERE id=?', (second,)).fetchone()
    monkeypatch.setattr(duplicate_index.media_cache, 'start_recovery', lambda *_: pytest.fail('background network fetch'))
    assert not (db.DATA / 'images' / row['filename']).exists()
    original = db.DATA / 'originals' / row['original_filename']
    original.rename(tmp_path / 'cold.png')
    while duplicate_backfill.step():
        pass
    with db.connect(True) as connection:
        assert connection.execute('SELECT count(*) FROM duplicate_backfill WHERE retry_at>0').fetchone()[0] >= 1
        connection.execute('UPDATE duplicate_backfill SET retry_at=0')
    (tmp_path / 'cold.png').rename(original)
    while duplicate_backfill.step():
        pass
    result, = client.get('/api/v1/admin/duplicates?decision=pending').json()
    assert [result['a'], result['b']] == [first, second]


def test_manual_judgment_during_verification_wins(client, tmp_path, monkeypatch):
    first = store(tmp_path, 1, data.astronaut())
    second = store(tmp_path, 2, data.astronaut()[12:460, 70:430])
    with db.connect(True) as connection:
        connection.execute('DELETE FROM duplicate_checks')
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
        connection.execute("UPDATE images SET phash='0007000700030003' WHERE id=?", (first,))
        assert duplicate_index.hash_candidates(connection, ['0']) == {first}
        plan = connection.execute(f'''EXPLAIN QUERY PLAN SELECT id,phash FROM images WHERE phash IS NOT NULL
            AND {duplicate_index.segment('phash', 0)} IN ('0000','0001')''').fetchall()
        assert any('duplicate_phash_0' in row[3] for row in plan)
        connection.execute("UPDATE images SET phash='0007000700070003' WHERE id=?", (first,))
        assert not duplicate_index.hash_candidates(connection, ['0'])


def test_legacy_feature_storage_migrates_without_media(client, monkeypatch):
    monkeypatch.setattr(duplicate_index, 'pixels', lambda *_: pytest.fail('migration opened media'))
    original = duplicate_vision.extract(data.astronaut())
    with monkeypatch.context() as legacy_settings:
        legacy_settings.setattr(duplicate_vision, 'POINTS_PER_CELL', 24)
        legacy_features = duplicate_vision.extract(data.astronaut())
    with db.connect(True) as connection:
        first, second = [image(connection, faces=False) for _ in range(2)]
        connection.execute('UPDATE images SET width=512,height=512')
        words = legacy_features.words()
        connection.execute('CREATE TABLE duplicate_words(word INTEGER,image_id INTEGER,PRIMARY KEY(word,image_id)) WITHOUT ROWID')
        connection.execute('CREATE INDEX duplicate_image_words ON duplicate_words(image_id,word)')
        connection.execute('CREATE TABLE duplicate_word_counts(word INTEGER PRIMARY KEY, documents INTEGER)')
        connection.executemany('INSERT INTO duplicate_words VALUES(?,?)',
                               ((word, identifier) for identifier in (first, second) for word in words))
        connection.execute('DROP INDEX duplicate_uncompacted')
        connection.execute('ALTER TABLE duplicate_features DROP COLUMN compressed')
        connection.execute('''INSERT INTO duplicate_features(image_id,version,rect,trimmed_hash,points,descriptors)
            VALUES(?,1,'[0,0,512,512]',NULL,?,?)''',
                           (first, legacy_features.points.tobytes(), legacy_features.descriptors.tobytes()))
        connection.execute('UPDATE schema_version SET version=25')
    db.init()
    with db.connect() as connection:
        assert connection.execute('SELECT version FROM schema_version').fetchone()[0] == 26
        row = connection.execute('SELECT * FROM images WHERE id=?', (first,)).fetchone()
        assert duplicate_index.candidates(connection, row, original) == [second]
        assert not connection.execute("SELECT 1 FROM sqlite_schema WHERE name IN ('duplicate_words','duplicate_image_words','duplicate_word_counts')").fetchone()
    assert np.array_equal(duplicate_index.features(row).descriptors, legacy_features.descriptors)
    assert duplicate_index.compress_batch()
    db.init()
    assert not duplicate_index.compress_batch()
    restored = duplicate_index.features(row)
    assert np.array_equal(restored.points, original.points)
    assert np.array_equal(restored.descriptors, original.descriptors)
    with db.connect(True) as connection:
        assert connection.execute('SELECT length(descriptors) FROM duplicate_features').fetchone()[0] < original.descriptors.nbytes
        connection.execute('DELETE FROM sources WHERE image_id=?', (second,))
        connection.execute('DELETE FROM images WHERE id=?', (second,))
        term = format(original.words()[0], 'x')
        assert [item[0] for item in connection.execute('SELECT rowid FROM duplicate_postings(?)', (term,))] == [first]


def test_word_frequency_cutoff_includes_hidden_documents(client):
    with db.connect(True) as connection:
        group = connection.execute('INSERT INTO duplicate_groups DEFAULT VALUES').lastrowid
        for identifier in range(1, 258):
            connection.execute('INSERT INTO images(id,sha256,filename,width,height,group_id,hidden) VALUES(?,?,?,1,1,?,?)',
                               (identifier, str(identifier), 'test.jpg', group, identifier > 2))
            duplicate_index.save_words(connection, identifier, [0, 10, 16] if identifier <= 2 else [0])
        row = connection.execute('SELECT * FROM images WHERE id=1').fetchone()
        descriptor = duplicate_vision.extract(np.zeros((30, 30, 3), np.uint8))
        assert duplicate_index.candidates(connection, row, descriptor) == []
        connection.execute('DELETE FROM images WHERE id=257')
        assert duplicate_index.candidates(connection, row, descriptor) == [2]
