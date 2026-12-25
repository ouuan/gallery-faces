import itertools
import hashlib
import io
import zlib

import numpy as np
from PIL import Image, ImageCms, ImageOps
from sqlalchemy.dialects.postgresql import insert

import sqlalchemy as sa

from . import schema as model
from .upserts import replace_on_conflict
from . import db as storage, duplicate_stats, duplicate_vision, media_cache
from .duplicate_vision import FEATURE_SIDE, FEATURE_VERSION, Features, PHASH_CANDIDATE_DISTANCE, POINTS_PER_CELL, extract
from .schema import DuplicateWordList


MASKS = [0, *(1 << bit for bit in range(16)),
         *((1 << first) | (1 << second) for first, second in itertools.combinations(range(16), 2))]


def compress_batch():
    with storage.connect() as db:
        rows = db.execute(
            sa.select(model.DuplicateFeature, model.Image.width, model.Image.height)
            .select_from(model.DuplicateFeature)
            .join(model.Image, model.Image.id == model.DuplicateFeature.image_id)
            .where(model.DuplicateFeature.compressed.is_(False))
            .limit(64)
        ).fetchall()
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
            written = db.execute(
                sa.update(model.DuplicateFeature)
                .values(points=points, descriptors=descriptors, compressed=True)
                .where(
                    model.DuplicateFeature.image_id == row['image_id'],
                    model.DuplicateFeature.compressed == row['compressed'],
                    model.DuplicateFeature.descriptors == row['descriptors'],
                    model.DuplicateFeature.points == row['points'],
                )
            )
            if written.rowcount and words is not None:
                save_words(db, row['image_id'], words)
    return True


def decode(path):
    with Image.open(path) as image:
        oriented = ImageOps.exif_transpose(image)
        if profile := oriented.info.get('icc_profile'):
            try:
                source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
                return np.asarray(ImageCms.profileToProfile(oriented, source, ImageCms.createProfile('sRGB'),
                                                            outputMode='RGB'))
            except (ImageCms.PyCMSError, OSError, TypeError, ValueError):
                # Malformed profiles or unsupported modes can still have usable pixels.
                pass
        return np.asarray(oriented.convert('RGB'))


@duplicate_stats.measure('file_read')
def open_candidate(path):
    return path.open('rb')


@duplicate_stats.measure('file_read')
def matches_hash(handle, digest):
    return hashlib.file_digest(handle, 'sha256').hexdigest() == digest


def pixels(row, local):
    if not local:
        with media_cache.asset(row, 'image', descriptor=True) as path:
            return decode(path)
    display = media_cache.asset_path(row, 'image')
    if display:
        try:
            with open_candidate(display) as handle:
                physical = media_cache.physical_variant(row, 'image')
                if not row[physical + '_evicted'] or matches_hash(handle, row['image_sha256']):
                    handle.seek(0)
                    return duplicate_stats.decode_candidate(handle, decode)
        except OSError:
            pass
    original = media_cache.asset_path(row, 'original')
    with storage.connect() as db:
        paths = [original, *(path for _, path in media_cache.locations(db, row))]
    for path in paths:
        try:
            if path:
                with open_candidate(path) as handle:
                    if matches_hash(handle, row['sha256']):
                        handle.seek(0)
                        return duplicate_stats.decode_candidate(handle, decode)
        except OSError:
            continue
    raise FileNotFoundError(row['id'])


def load_features(saved):
    descriptors = zlib.decompress(saved['descriptors']) if saved['compressed'] else saved['descriptors']
    return Features(tuple(saved['rect']), saved['trimmed_hash'],
                    np.frombuffer(saved['points'], np.float32).reshape(-1, 2),
                    np.frombuffer(descriptors, np.uint8).reshape(-1, 128))


def indexed_features(row):
    with duplicate_stats.measure('feature_query'), storage.connect() as db:
        saved = db.execute(sa.select(model.DuplicateFeature).where(model.DuplicateFeature.image_id == row['id'], model.DuplicateFeature.version == FEATURE_VERSION)).fetchone()
    if saved:
        with duplicate_stats.measure('feature_decode'):
            return load_features(saved)
    return None


def candidate(row, query_hash, query_features, *, local, persist, candidate_first=False):
    """Read the candidate's pixels only after checking its stored features."""
    saved = indexed_features(row)
    if saved is not None:
        if candidate_first:
            reject = duplicate_vision.reject_candidate(saved, query_features, row['phash'], query_hash)
        else:
            reject = duplicate_vision.reject_candidate(query_features, saved, query_hash, row['phash'])
        if reject:
            duplicate_stats.count('prefiltered')
            return None
    image = pixels(row, local)
    return image, saved if saved is not None else extract_features(row, image, persist)


def features(row, *, local=False, image=None, persist=True):
    saved = indexed_features(row)
    if saved is not None:
        return saved
    return extract_features(row, image if image is not None else pixels(row, local), persist)


def extract_features(row, image, persist):
    duplicate_stats.count('missing_features')
    with duplicate_stats.measure('feature_extract'):
        result = extract(image)
    if not persist:
        return result
    words = result.words()
    descriptors = zlib.compress(result.descriptors.tobytes())
    with storage.connect(True) as db:
        if not db.execute(
            sa.select(sa.literal(1))
            .select_from(model.Image)
            .where(model.Image.id == row['id'], model.Image.hidden.is_(False), model.Image.sha256 == row['sha256'])
        ).fetchone():
            raise FileNotFoundError(row['id'])
        save_words(db, row['id'], words)
        db.execute(
            replace_on_conflict(
                model.DuplicateFeature,
                dict(
                    image_id=row['id'],
                    version=FEATURE_VERSION,
                    rect=list(result.rect),
                    trimmed_hash=result.trimmed_hash,
                    points=result.points.tobytes(),
                    descriptors=descriptors,
                    compressed=True,
                ),
                key=['image_id'],
                replace=['version', 'rect', 'trimmed_hash', 'points', 'descriptors', 'compressed'],
            )
        )
    return result


def save_words(db, identifier, words):
    values = insert(DuplicateWordList).values(image_id=identifier, words=list(map(int, words)))
    db.execute(values.on_conflict_do_update(index_elements=[DuplicateWordList.image_id],
                                            set_={'words': values.excluded.words}))


def hash_candidates(db, hashes):
    wanted = {int(value, 16) for value in hashes if value}
    ids = set()
    if not wanted:
        return ids
    for index in range(4):
        keys = {f'{((value >> (48 - index * 16)) & 65535) ^ mask:04x}' for value in wanted for mask in MASKS}
        for identifier, column in ((model.Image.id, model.Image.phash), (model.DuplicateFeature.image_id, model.DuplicateFeature.trimmed_hash)):
            segment = sa.func.substr(sa.func.right('0000000000000000' + column, 16), 1 + index * 4, 4)
            for image_id, value in db.execute(sa.select(identifier, column).where(column.is_not(None), segment.in_(keys))):
                if image_id not in ids and any((int(value, 16) ^ target).bit_count() <= PHASH_CANDIDATE_DISTANCE for target in wanted):
                    ids.add(image_id)
    return ids


def candidates(db, row, descriptor):
    return retrieve(db, row['phash'], descriptor, exclude=row['id'])


def retrieve(db, phash, descriptor, *, exclude=None, visibility=None):
    with duplicate_stats.measure('phash'):
        found = hash_candidates(db, (phash, descriptor.trimmed_hash))
        found.discard(exclude)
        if visibility is not None and found:
            found = set(db.connection.scalars(sa.select(model.Image.id).where(model.Image.id.in_(found), visibility)))
    duplicate_stats.count('phash', len(found))
    with duplicate_stats.measure('visual_words'):
        words = word_candidates(db, descriptor, exclude, visibility)
    duplicate_stats.count('visual_words', len(words))
    return sorted(found | words)


def word_candidates(db, descriptor, exclude, visibility):
    found = set()
    votes = sa.text('''WITH eligible AS MATERIALIZED (
        SELECT word, frequency FROM duplicate_word_frequencies
        WHERE word = ANY(CAST(:words AS integer[])) AND frequency BETWEEN 1 AND 256
        ), postings AS MATERIALIZED (
        SELECT frequency, ARRAY(SELECT image_id FROM duplicate_word_lists
                                WHERE words @> ARRAY[word] LIMIT eligible.frequency) AS ids
        FROM eligible)
        SELECT image_id,sum(1.0/frequency) AS score
        FROM postings CROSS JOIN unnest(ids) hit(image_id)
        GROUP BY image_id HAVING count(*)>=3''').columns(image_id=sa.BigInteger, score=sa.Numeric).subquery()
    query = (sa.select(votes.c.image_id).join(model.Image, model.Image.id == votes.c.image_id)
             .where(~model.Image.hidden).order_by(votes.c.score.desc(), votes.c.image_id).limit(50))
    if exclude is not None:
        query = query.where(votes.c.image_id != exclude)
    if visibility is not None:
        query = query.where(visibility)
    for mirrored in (False, True):
        words = descriptor.words(mirrored=mirrored)
        if words:
            found.update(item[0] for item in db.execute(query, {'words': words}))
    return found
