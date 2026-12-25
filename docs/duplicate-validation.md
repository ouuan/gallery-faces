# Validating duplicate retrieval

Run the benchmark from the repository root with backend development dependencies and `TEST_DATABASE_URL` set to a disposable PostgreSQL 18 database. It creates and drops a temporary schema and reads source photos from the supplied directory.

```sh
TEST_DATABASE_URL=postgresql://gallery:test@localhost/gallery PYTHONPATH=backend:backend/tests backend/.venv/bin/python scripts/validation/duplicate_retrieval.py photos --generate
TEST_DATABASE_URL=postgresql://gallery:test@localhost/gallery PYTHONPATH=backend:backend/tests backend/.venv/bin/python scripts/validation/duplicate_retrieval.py held-out --labels pairs.json
```

`--generate` creates asymmetric padding, off-center resized crops, patterned padding, and cropped JPEGs with a tone adjustment and caption (`composite`). It also generates pairs with a shared sticker and a translated region (`burst`). For real photographs, `--labels` accepts triples with paths relative to the photo directory, for example `[["original.jpg", "cropped.jpg", "crop"], ["frame1.jpg", "frame2.jpg", "burst"]]`. List every distinct-frame pair in each labeled burst. Keep variants of a source and frames of a burst together when splitting calibration and held-out sets.

For each label the report counts input pairs, pairs retrieved, pairs queued or merged, and incorrect automatic merges. Release targets are ≥99% recall for pure padding, ≥95% for crops retaining at least one quarter of the source, ≤1 false pending pair per 100 burst images and zero incorrect automatic merges. Evaluate complex borders separately. Include changes to eyes, mouths and hands, including after cropping or padding.

For capacity measurements use a representative 100,000-image directory with `--probes 100`. The report includes index footprint, indexing throughput, query and verification P95 latency, and image decodes per probe. `--noise 100000` adds 100,000 synthetic hash records with 24 random visual words each for a lightweight lookup stress test. Each real image contributes up to eight SIFT descriptors from each cell of a 4×4 grid, for a maximum of 128 descriptors and 384 visual words.

Verifier v2 reuses the existing feature index. On upgrade, the worker rechecks old pending pairs and affected exclusions. The authenticated `GET /api/v1/admin/duplicates/backfill` endpoint reports image-index work and a separate `rechecks` count with total, completed, pending and deferred pairs. Missing local files are retried after an hour. Manual decisions take precedence over an in-flight comparison. Pair records retain their detection tags, measured SSIM when available, and oriented overlap rectangles. Benchmark output distinguishes per-probe verification time from `pair_verification_p95_ms`, which times individual comparisons including feature reads and image decoding.

For a denser synthetic workload, pass `--noise 30000 --noise-words 350`. Each simulated image draws 280 words from the full vocabulary and 70 from a shared pool of 8,192, then removes duplicates. Use `--noise-words 1000` to simulate the older feature density. The timing includes both pHash and visual-word candidate retrieval. Verification runs only on the supplied photos and their variants. Use the same source directory and settings for comparisons.

PostgreSQL stores each image's sorted visual words as an `integer[]` with a GIN index and keeps compressed feature descriptors as `bytea`. Benchmark database growth and lookup latency against a disposable copy of the expected production size. Older uncompressed descriptors remain readable.

Migration 0024 builds document frequencies from the existing word lists. Statement triggers maintain counts in the same transaction as inserts, replacements and deletes. Each image contributes once per word, including trashed images until their index rows are deleted. Both search orientations skip words with more than 256 images before probing GIN. The same counts supply inverse-frequency weights.

New candidates in public searches, imports and historical scans pass through a feature screen before pixel loading. It skips a pair only when both images have at least 64 keypoints, all available whole and trimmed pHash distances exceed 20, and fewer than five distinct SIFT targets match in each orientation. Missing features or whole hashes fall back to pixel verification. Explicit rechecks, pending decisions and cross-group merge checks retain full verification.

The distance cutoff is a heuristic. Include low-texture images, heavy blur and strong tonal edits in recall tests, since a pair without a feature fit can still agree in pixels. Public task details count prefiltered pairs separately from completed pixel comparisons. Screening time is part of candidate loading.
