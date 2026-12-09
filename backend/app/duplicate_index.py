import itertools
import hashlib
import zlib

import numpy as np
from PIL import Image, ImageOps
from sqlalchemy.dialects.postgresql import insert

from . import db as storage, media_cache
from .duplicate_vision import FEATURE_SIDE, Features, POINTS_PER_CELL, VERSION, extract
from .schema import duplicate_word_lists


MASKS = [0, *(1 << bit for bit in range(16)),
         *((1 << first) | (1 << second) for first, second in itertools.combinations(range(16), 2))]


def segment(column, index):
    return f"substr(right('0000000000000000'||{column},16),{1 + index * 4},4)"


def compress_batch():
    with storage.connect() as db:
        rows = db.execute('''SELECT f.*,i.width,i.height FROM duplicate_features f JOIN images i ON i.id=f.image_id
            WHERE f.compressed=false LIMIT 64''').fetchall()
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
            written = db.execute('''UPDATE duplicate_features SET points=?,descriptors=?,compressed=true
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
    return Features(tuple(saved['rect']), saved['trimmed_hash'],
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
        if not db.execute('SELECT 1 FROM images WHERE id=? AND hidden=false AND sha256=?', (row['id'], row['sha256'])).fetchone():
            raise FileNotFoundError(row['id'])
        save_words(db, row['id'], words)
        db.execute('''INSERT INTO duplicate_features(image_id,version,rect,trimmed_hash,points,descriptors,compressed)
            VALUES(?,?,?,?,?,?,true) ON CONFLICT(image_id) DO UPDATE SET version=excluded.version,rect=excluded.rect,trimmed_hash=excluded.trimmed_hash,points=excluded.points,descriptors=excluded.descriptors,compressed=excluded.compressed''', (row['id'], VERSION, list(result.rect), result.trimmed_hash, result.points.tobytes(), descriptors))
    return result


def pack_words(words):
    deltas = np.diff(np.asarray(words, dtype='<u4'), prepend=np.uint32(0)).astype('<u4', copy=False)
    return zlib.compress(deltas.view(np.uint8).reshape(-1, 4).T.tobytes(), 1)


def unpack_words(packed):
    octets = np.frombuffer(zlib.decompress(packed), np.uint8).reshape(4, -1).T.copy()
    return octets.view('<u4').ravel().cumsum().tolist()


def save_words(db, identifier, words):
    values = insert(duplicate_word_lists).values(image_id=identifier, packed=pack_words(words), words=list(map(int, words)))
    db.execute(values.on_conflict_do_update(index_elements=[duplicate_word_lists.c.image_id],
                                            set_={'packed': values.excluded.packed, 'words': values.excluded.words}))


def hash_candidates(db, hashes):
    wanted = {int(value, 16) for value in hashes if value}
    ids = set()
    if not wanted:
        return ids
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
    local = db.execute('''WITH postings AS MATERIALIZED (
        SELECT ARRAY(SELECT image_id FROM duplicate_word_lists WHERE words @> ARRAY[word] LIMIT 257) AS ids
        FROM duplicate_word_lists saved CROSS JOIN unnest(saved.words) word WHERE saved.image_id=?), votes AS (
        SELECT image_id,sum(1.0/cardinality(ids)) AS score
        FROM postings CROSS JOIN unnest(ids) hit(image_id)
        WHERE cardinality(ids) BETWEEN 2 AND 256 AND image_id<>?
        GROUP BY image_id HAVING count(*)>=3)
        SELECT image_id FROM votes JOIN images active ON active.id=votes.image_id
        WHERE active.hidden=false ORDER BY score DESC,image_id LIMIT 50''',
        (row['id'], row['id']))
    found.update(item[0] for item in local)
    found.discard(row['id'])
    return sorted(found)
