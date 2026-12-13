"""Benchmark a disposable duplicate index. See docs/duplicate-validation.md."""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import json
from pathlib import Path
import random
import tempfile
from time import perf_counter
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from app import db, duplicate_index, importer, vision
from sqlalchemy import select
from app.schema import Image as ImageRecord
from postgres_fixture import fixture_sql, postgres_schema


def add_image(connection, path, group, size, digest):
    return fixture_sql(connection, '''INSERT INTO images(sha256,width,height,group_id,phash)
        VALUES(sha256(convert_to(%s,'UTF8')),%s,%s,%s,%s) RETURNING id''', (str(path), *size, group, digest)).fetchone()[0]


def seed_noise(count, words_per_image):
    rng = random.Random(34102)
    word_rng = np.random.default_rng(924)
    for start in range(0, count, 250):
        with db.connect(True) as connection:
            group = fixture_sql(connection, 'INSERT INTO duplicate_groups DEFAULT VALUES RETURNING id').fetchone()[0]
            for number in range(start, min(start + 250, count)):
                identifier = add_image(connection, f'noise-{number}', group, (512, 512), f'{rng.getrandbits(64):016x}')
                if words_per_image == 24:
                    words = sorted(rng.sample(range(3 << 20), 24))
                else:
                    common = words_per_image // 5
                    words = np.unique(np.concatenate((word_rng.integers(0, 3 << 20, words_per_image - common),
                                                      word_rng.integers(0, 8192, common)))).tolist()
                duplicate_index.save_words(connection, identifier, words)


def generated(directory, sources):
    labels = []
    for number, source in enumerate(sources):
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened).convert('RGB')
        image.thumbnail((768, 768))
        width, height = image.size
        rect = (width // 5, height // 9, 4 * width // 5, 5 * height // 6)
        cropped = image.crop(rect)
        cropped.thumbnail((round(cropped.width * .8), round(cropped.height * .8)))
        padded = ImageOps.expand(image, (47, 24, 10, 64), '#efefef')
        patterned = padded.copy()
        patterned.paste(image.resize((width, 27)), (47, 24 + height + 12))
        captioned = cropped.point(lambda x: round(.72 * x + 28))
        ImageDraw.Draw(captioned).text((captioned.width // 8, captioned.height // 5), 'PHOTO',
                                      fill='white', font_size=max(12, captioned.width // 10))
        base = directory / f'{number}-whole.jpg'
        image.save(base, quality=97)
        for kind, variant in [('crop', cropped), ('padding', padded), ('pattern', patterned), ('composite', captioned)]:
            path = directory / f'{number}-{kind}.jpg'
            variant.save(path, quality=88)
            labels.append((base, path, kind))
        # Both frames have the same sticker. Move a textured region behind it.
        frame = image.copy()
        ImageDraw.Draw(frame).rectangle((0, 0, width // 5, height // 8), fill='#da8777')
        moved = frame.copy()
        region = (width // 3, height // 3, width // 2, height // 2)
        moved.paste(frame.crop(region), (region[0] + 7, region[1] + 4))
        frames = [directory / f'{number}-frame-{i}.jpg' for i in (1, 2)]
        for path, variant in zip(frames, (frame, moved)):
            variant.save(path, quality=93)
        labels.append((*frames, 'burst'))
    return labels


def benchmark(directory, paths, labels, probes, noise, words_per_image):
    db.DATA = directory / 'db'
    db.init()
    if noise:
        seed_noise(noise, words_per_image)
    by_id, ids = {}, {}
    started = perf_counter()
    with db.connect(True) as connection:
        for path in paths:
            with Image.open(path) as image:
                image = ImageOps.exif_transpose(image)
                group = fixture_sql(connection, 'INSERT INTO duplicate_groups DEFAULT VALUES RETURNING id').fetchone()[0]
                identifier = add_image(connection, path, group, image.size, vision.image_phash(image))
                by_id[identifier], ids[path] = path, identifier
    with db.connect() as connection:
        rows = {identifier: connection.execute(select(ImageRecord).where(ImageRecord.id == identifier)).fetchone() for identifier in by_id}
        config = db.settings(connection)
    reads = Counter()
    pair_times = []
    match = importer.pair_match
    def timed_match(*args):
        started = perf_counter()
        result = match(*args)
        pair_times.append(perf_counter() - started)
        return result
    def read(row, local):
        reads[row['id']] += 1
        return duplicate_index.decode(by_id[row['id']])
    pairs = defaultdict(list)
    for first, second, kind in labels:
        pairs[ids[first]].append((ids[second], kind))
    sampled = random.Random(543).sample(list(rows), min(probes, len(rows)))
    retrieval, verification, opens = [], [], []
    totals, found, verified, errors = Counter(), Counter(), Counter(), Counter()
    with patch.object(duplicate_index, 'pixels', read), patch.object(importer, 'pair_match', timed_match):
        for row in rows.values():
            duplicate_index.features(row, local=True)
        index_rate = len(rows) / (perf_counter() - started)
        with db.connect() as connection:
            for identifier in sorted(set(sampled) | pairs.keys()):
                row = rows[identifier]
                descriptor = duplicate_index.features(row, local=True)
                before = perf_counter()
                candidates = set(duplicate_index.candidates(connection, row, descriptor))
                retrieval.append(perf_counter() - before)
                reads.clear()
                before = perf_counter()
                cached = {identifier: (read(row, True), descriptor)}
                for other in sorted(candidates & rows.keys()):
                    importer.consider_pair(identifier, other, config, local=True, cached=cached)
                verification.append(perf_counter() - before)
                opens.append(sum(reads.values()))
                for other, kind in pairs[identifier]:
                    totals[kind] += 1
                    found[kind] += other in candidates
                    pair = sorted((identifier, other))
                    record = fixture_sql(connection, 'SELECT decision FROM duplicate_decisions WHERE a=%s AND b=%s', pair).fetchone()
                    verified[kind] += record is not None
                    errors[kind] += bool(record and record[0] == 'auto' and kind not in ('whole', 'padding'))
            index_bytes = fixture_sql(connection, "SELECT sum(pg_total_relation_size(relid)) FROM pg_stat_user_tables WHERE schemaname=current_schema() AND relname LIKE 'duplicate_%%'").fetchone()[0]
    burst_ids = {path for left, right, kind in labels if kind == 'burst' for path in (left, right)}
    print(json.dumps(dict(images=len(paths), synthetic_background=noise, noise_words=words_per_image,
                          retrieval_probes=len(retrieval), labels=totals, retrieved=found,
                          queued_or_merged=verified, incorrect_auto=errors,
                          burst_pairs_per_100=100 * verified['burst'] / len(burst_ids) if burst_ids else None,
                          index_images_per_second=index_rate, index_bytes=int(index_bytes),
                          scan_images_per_second=len(retrieval) / (sum(retrieval) + sum(verification)),
                          retrieval_p50_ms=1000*np.median(retrieval), retrieval_p95_ms=1000*np.percentile(retrieval, 95),
                          verification_p95_ms=1000*np.percentile(verification, 95),
                          pair_verification_p95_ms=1000*np.percentile(pair_times, 95) if pair_times else None,
                          reads_p95=float(np.percentile(opens, 95))), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path)
    parser.add_argument('--labels', type=Path)
    parser.add_argument('--generate', action='store_true')
    parser.add_argument('--noise', type=int, default=0)
    parser.add_argument('--noise-words', type=int, default=24)
    parser.add_argument('--probes', type=int, default=50)
    args = parser.parse_args()
    paths = sorted(path.resolve() for path in args.photos.rglob('*') if path.suffix.lower() in importer.EXTENSIONS)
    if not paths or args.probes < 1 or args.noise < 0 or not 1 <= args.noise_words <= 1152 or (args.generate and args.labels):
        parser.error('Supply photos, positive probes, and at most one label source')
    with ExitStack() as stack:
        stack.enter_context(postgres_schema())
        root = Path('/tmp/gallery-faces')
        root.mkdir(exist_ok=True)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
        labels = []
        if args.generate:
            labels = generated(directory, paths)
            paths = sorted({path for left, right, _ in labels for path in (left, right)})
        elif args.labels:
            labels = [((args.photos / left).resolve(), (args.photos / right).resolve(), kind)
                      for left, right, kind in json.loads(args.labels.read_text())]
        benchmark(directory, paths, labels, args.probes, args.noise, args.noise_words)


if __name__ == '__main__':
    main()
