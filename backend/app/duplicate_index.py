import itertools
import json
import hashlib
import zlib

import numpy as np
from PIL import Image, ImageOps

from . import db as storage, media_cache
from .duplicate_vision import FEATURE_SIDE, Features, POINTS_PER_CELL, VERSION, extract


SCHEMA = '''
CREATE TABLE IF NOT EXISTS duplicate_features(image_id INTEGER PRIMARY KEY REFERENCES images ON DELETE CASCADE,
    version INTEGER NOT NULL, rect TEXT NOT NULL, trimmed_hash TEXT, points BLOB NOT NULL, descriptors BLOB NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS duplicate_postings USING fts5(words, content='', tokenize='ascii', detail=none, columnsize=0);
CREATE TABLE IF NOT EXISTS duplicate_word_lists(image_id INTEGER PRIMARY KEY REFERENCES images ON DELETE CASCADE, packed BLOB NOT NULL);
CREATE TRIGGER IF NOT EXISTS duplicate_postings_delete AFTER DELETE ON duplicate_word_lists BEGIN
    INSERT INTO duplicate_postings(duplicate_postings,rowid,words) VALUES('delete',old.image_id,duplicate_tokens(old.packed)); END;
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


def migrate_storage(db):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='duplicate_words'").fetchone():
        db.create_function('pack_tokens', 1, pack_tokens)
        db.execute('''INSERT INTO duplicate_word_lists(image_id,packed)
            SELECT image_id,pack_tokens(group_concat(printf('%x',word),' ')) FROM duplicate_words
            INDEXED BY duplicate_image_words GROUP BY image_id''')
        db.execute('DROP TABLE duplicate_words')
        db.execute('DROP TABLE duplicate_word_counts')
        db.execute('INSERT INTO duplicate_postings(rowid,words) SELECT image_id,duplicate_tokens(packed) FROM duplicate_word_lists')
    if 'compressed' not in {row[1] for row in db.execute('PRAGMA table_info(duplicate_features)')}:
        db.execute('ALTER TABLE duplicate_features ADD COLUMN compressed INTEGER NOT NULL DEFAULT 0')
    db.execute('CREATE INDEX IF NOT EXISTS duplicate_uncompacted ON duplicate_features(image_id) WHERE compressed=0')


def compress_batch():
    with storage.connect() as db:
        rows = db.execute('''SELECT f.*,i.width,i.height FROM duplicate_features f CROSS JOIN images i ON i.id=f.image_id
            WHERE f.compressed=0 LIMIT 64''').fetchall()
    if not rows:
        return False
    updates = []
    for row in rows:
        features = load_features(row)
        size = np.array([row['width'], row['height']])
        scale = min(1., FEATURE_SIDE / size.max())
        cells = np.clip((features.points * scale * 4 / np.rint(size * scale)).astype(int), 0, 3)
        counts = np.zeros((4, 4), dtype=int)
        keep = []
        for index, cell in enumerate(map(tuple, cells)):
            if counts[cell] < POINTS_PER_CELL:
                keep.append(index)
                counts[cell] += 1
        changed = len(keep) < len(cells)
        if changed:
            features.points = features.points[keep]
            features.descriptors = features.descriptors[keep]
        updates.append((row, features.points.tobytes(), zlib.compress(features.descriptors.tobytes()),
                        features.words() if changed else None))
    with storage.connect(True) as db:
        for row, points, descriptors, words in updates:
            written = db.execute('''UPDATE duplicate_features SET points=?,descriptors=?,compressed=1
                WHERE image_id=? AND compressed=? AND descriptors=? AND points=?''',
                (points, descriptors, row['image_id'], row['compressed'], row['descriptors'], row['points']))
            if written.rowcount and words is not None:
                save_words(db, row['image_id'], words)
    return True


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


def load_features(saved):
    descriptors = zlib.decompress(saved['descriptors']) if saved['compressed'] else saved['descriptors']
    return Features(tuple(json.loads(saved['rect'])), saved['trimmed_hash'],
                    np.frombuffer(saved['points'], np.float32).reshape(-1, 2),
                    np.frombuffer(descriptors, np.uint8).reshape(-1, 128))


def features(row, *, local=False, image=None):
    with storage.connect() as db:
        saved = db.execute('SELECT * FROM duplicate_features WHERE image_id=? AND version=?', (row['id'], VERSION)).fetchone()
    if saved:
        return load_features(saved)
    result = extract(image if image is not None else pixels(row, local))
    words = result.words()
    descriptors = zlib.compress(result.descriptors.tobytes())
    with storage.connect(True) as db:
        if not db.execute('SELECT 1 FROM images WHERE id=? AND hidden=0 AND sha256=?', (row['id'], row['sha256'])).fetchone():
            raise FileNotFoundError(row['id'])
        save_words(db, row['id'], words)
        db.execute('''INSERT OR REPLACE INTO duplicate_features(image_id,version,rect,trimmed_hash,points,descriptors,compressed)
            VALUES(?,?,?,?,?,?,1)''', (row['id'], VERSION, json.dumps(result.rect), result.trimmed_hash, result.points.tobytes(), descriptors))
    return result


def encode_words(words):
    return ' '.join(format(word, 'x') for word in words)


def pack_words(words):
    deltas = np.diff(np.asarray(words, dtype='<u4'), prepend=np.uint32(0)).astype('<u4', copy=False)
    return zlib.compress(deltas.view(np.uint8).reshape(-1, 4).T.tobytes(), 1)


def pack_tokens(tokens):
    return pack_words(sorted(int(token, 16) for token in tokens.split()))


def unpack_words(packed):
    octets = np.frombuffer(zlib.decompress(packed), np.uint8).reshape(4, -1).T.copy()
    return octets.view('<u4').ravel().cumsum().tolist()


def stored_tokens(packed):
    return encode_words(unpack_words(packed))


def save_words(db, identifier, words):
    db.execute('DELETE FROM duplicate_word_lists WHERE image_id=?', (identifier,))
    db.execute('INSERT INTO duplicate_word_lists VALUES(?,?)', (identifier, pack_words(words)))
    db.execute('INSERT INTO duplicate_postings(rowid,words) VALUES(?,?)', (identifier, encode_words(words)))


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
    saved = db.execute('SELECT packed FROM duplicate_word_lists WHERE image_id=?', (row['id'],)).fetchone()
    local = db.execute('''WITH postings AS MATERIALIZED (
        SELECT (SELECT json_group_array(rowid) FROM (SELECT rowid FROM duplicate_postings(word.value) LIMIT 257)) AS ids
        FROM json_each(?) word), votes AS (
        SELECT hit.value AS image_id,sum(1.0/json_array_length(ids)) AS score
        FROM postings CROSS JOIN json_each(ids) hit
        WHERE json_array_length(ids) BETWEEN 2 AND 256 AND hit.value<>?
        GROUP BY hit.value HAVING count(*)>=3)
        SELECT image_id FROM votes CROSS JOIN images active NOT INDEXED ON active.id=votes.image_id
        WHERE active.hidden=0 ORDER BY score DESC,image_id LIMIT 50''',
        (json.dumps([format(word, 'x') for word in unpack_words(saved[0])] if saved else []), row['id']))
    found.update(item[0] for item in local)
    found.discard(row['id'])
    return sorted(found)
