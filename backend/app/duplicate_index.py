import itertools
import json
import hashlib

import numpy as np
from PIL import Image, ImageOps

from . import db as storage, media_cache
from .duplicate_vision import Features, VERSION, extract


SCHEMA = '''
CREATE TABLE IF NOT EXISTS duplicate_features(image_id INTEGER PRIMARY KEY REFERENCES images ON DELETE CASCADE,
    version INTEGER NOT NULL, rect TEXT NOT NULL, trimmed_hash TEXT, points BLOB NOT NULL, descriptors BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS duplicate_words(word INTEGER NOT NULL, image_id INTEGER NOT NULL REFERENCES images ON DELETE CASCADE,
    PRIMARY KEY(word,image_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS duplicate_image_words ON duplicate_words(image_id,word);
CREATE TABLE IF NOT EXISTS duplicate_word_counts(word INTEGER PRIMARY KEY, documents INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS duplicate_word_insert AFTER INSERT ON duplicate_words BEGIN
    INSERT INTO duplicate_word_counts VALUES(new.word,1) ON CONFLICT(word) DO UPDATE SET documents=documents+1; END;
CREATE TRIGGER IF NOT EXISTS duplicate_word_delete AFTER DELETE ON duplicate_words BEGIN
    UPDATE duplicate_word_counts SET documents=documents-1 WHERE word=old.word;
    DELETE FROM duplicate_word_counts WHERE word=old.word AND documents=0; END;
CREATE TABLE IF NOT EXISTS duplicate_checks(a INTEGER NOT NULL REFERENCES images ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES images ON DELETE CASCADE, version INTEGER NOT NULL, kind TEXT NOT NULL,
    rects TEXT, outcome TEXT NOT NULL, PRIMARY KEY(a,b)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS duplicate_checks_right ON duplicate_checks(b,a);
CREATE TABLE IF NOT EXISTS duplicate_backfill(image_id INTEGER PRIMARY KEY REFERENCES images ON DELETE CASCADE,
    phase INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS duplicate_work_order ON duplicate_backfill(phase,retry_at,image_id);
CREATE TRIGGER IF NOT EXISTS duplicate_during_backfill AFTER INSERT ON images
    WHEN new.hidden=0 AND EXISTS(SELECT 1 FROM duplicate_backfill) BEGIN
    INSERT INTO duplicate_backfill(image_id) VALUES(new.id); END;
CREATE TRIGGER IF NOT EXISTS duplicate_visibility AFTER UPDATE OF hidden ON images WHEN new.hidden<>old.hidden BEGIN
    DELETE FROM duplicate_backfill WHERE image_id=new.id;
    INSERT INTO duplicate_backfill(image_id) SELECT new.id WHERE new.hidden=0; END;
'''


MASKS = [0, *(1 << bit for bit in range(16)),
         *((1 << first) | (1 << second) for first, second in itertools.combinations(range(16), 2))]


def segment(column, index):
    return f"substr(substr('0000000000000000'||{column},-16),{1 + index * 4},4)"


def migrate(db):
    for table, column in [('images', 'phash'), ('duplicate_features', 'trimmed_hash')]:
        for index in range(4):
            db.execute(f'CREATE INDEX IF NOT EXISTS duplicate_{column}_{index} ON {table}({segment(column, index)}) WHERE {column} IS NOT NULL')
    db.execute('INSERT OR IGNORE INTO duplicate_backfill(image_id) SELECT id FROM images WHERE hidden=0')


def decode(path):
    with Image.open(path) as image:
        return np.asarray(ImageOps.exif_transpose(image).convert('RGB'))


def pixels(row, local):
    if not local:
        with media_cache.asset(row, 'image', descriptor=True) as path:
            return decode(path)
    display = media_cache.asset_path(row, 'image')
    if display:
        try:
            with display.open('rb') as handle:
                physical = media_cache.physical_variant(row, 'image')
                if not row[physical + '_evicted'] or hashlib.file_digest(handle, 'sha256').hexdigest() == row['image_sha256']:
                    handle.seek(0)
                    return decode(handle)
        except OSError:
            pass
    original = media_cache.asset_path(row, 'original')
    with storage.connect() as db:
        paths = [original, *(path for _, path in media_cache.locations(db, row))]
    for path in paths:
        try:
            if path:
                with path.open('rb') as handle:
                    if hashlib.file_digest(handle, 'sha256').hexdigest() == row['sha256']:
                        handle.seek(0)
                        return decode(handle)
        except OSError:
            continue
    raise FileNotFoundError(row['id'])


def features(row, *, local=False, image=None):
    with storage.connect() as db:
        saved = db.execute('SELECT * FROM duplicate_features WHERE image_id=? AND version=?', (row['id'], VERSION)).fetchone()
    if saved:
        return Features(tuple(json.loads(saved['rect'])), saved['trimmed_hash'],
                        np.frombuffer(saved['points'], np.float32).reshape(-1, 2),
                        np.frombuffer(saved['descriptors'], np.uint8).reshape(-1, 128))
    result = extract(image if image is not None else pixels(row, local))
    words = result.words()
    with storage.connect(True) as db:
        if not db.execute('SELECT 1 FROM images WHERE id=? AND hidden=0 AND sha256=?', (row['id'], row['sha256'])).fetchone():
            raise FileNotFoundError(row['id'])
        db.execute('DELETE FROM duplicate_words WHERE image_id=?', (row['id'],))
        db.executemany('INSERT INTO duplicate_words VALUES(?,?)', ((word, row['id']) for word in words))
        db.execute('INSERT OR REPLACE INTO duplicate_features VALUES(?,?,?,?,?,?)', (row['id'], VERSION, json.dumps(result.rect),
                   result.trimmed_hash, result.points.tobytes(), result.descriptors.tobytes()))
    return result


def hash_candidates(db, hashes):
    wanted = {int(value, 16) for value in hashes if value}
    ids = set()
    for index in range(4):
        keys = {f'{((value >> (48 - index * 16)) & 65535) ^ mask:04x}' for value in wanted for mask in MASKS}
        marks = ','.join('?' for _ in keys)
        for table, column, identifier in [('images', 'phash', 'id'), ('duplicate_features', 'trimmed_hash', 'image_id')]:
            for image_id, value in db.execute(f'''SELECT {identifier},{column} FROM {table} WHERE {column} IS NOT NULL
                    AND {segment(column, index)} IN ({marks})''', list(keys)):
                if image_id not in ids and any((int(value, 16) ^ target).bit_count() <= 10 for target in wanted):
                    ids.add(image_id)
    return ids


def candidates(db, row, descriptor):
    found = hash_candidates(db, (row['phash'], descriptor.trimmed_hash))
    local = db.execute('''SELECT hit.image_id FROM duplicate_words query
        CROSS JOIN duplicate_word_counts counts ON counts.word=query.word
        CROSS JOIN duplicate_words hit ON hit.word=query.word
        CROSS JOIN images active NOT INDEXED ON active.id=hit.image_id
        WHERE query.image_id=? AND hit.image_id<>? AND active.hidden=0 AND counts.documents<=256
        GROUP BY hit.image_id HAVING count(*)>=3 ORDER BY sum(1.0/counts.documents) DESC,hit.image_id LIMIT 50''',
        (row['id'], row['id']))
    found.update(item[0] for item in local)
    found.discard(row['id'])
    return sorted(found)
