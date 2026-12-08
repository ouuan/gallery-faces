# Validating duplicate retrieval

Run the benchmark from the repository root with the backend environment. It builds a disposable SQLite database under `/tmp/gallery-faces` and reads source photos from the supplied directory.

```sh
PYTHONPATH=backend backend/.venv/bin/python scripts/validation/duplicate_retrieval.py photos --generate
PYTHONPATH=backend backend/.venv/bin/python scripts/validation/duplicate_retrieval.py held-out --labels pairs.json
```

`--generate` creates asymmetric padding, off-center resized crops and patterned padding on JPEG copies of each source. `--labels` accepts a JSON array of triples with paths relative to the photo directory, for example `[["original.jpg", "cropped.jpg", "crop"], ["frame1.jpg", "frame2.jpg", "burst"]]`. Supported labels are `whole`, `padding`, `crop`, `pattern` and `burst`. List every distinct-frame pair in each labeled burst. Keep variants of a source and frames of a burst together when splitting calibration and held-out sets.

For each label the report counts input pairs, pairs retrieved, pairs queued or merged, and incorrect automatic merges. Release targets are ≥99% recall for pure padding, ≥95% for crops retaining at least one quarter of the source, ≤1 false pending pair per 100 burst images and zero incorrect automatic merges. Evaluate complex borders separately. Include changes to eyes, mouths and hands, including after cropping or padding.

For capacity measurements use a representative 100,000-image directory with `--probes 100`. The report includes index footprint, indexing throughput, query and verification P95 latency, and image decodes per probe. `--noise 100000` adds 100,000 synthetic hash records with 24 random visual words each for a lightweight lookup stress test. Each real image contributes up to eight SIFT descriptors from each cell of a 4×4 grid, for a maximum of 128 descriptors and 384 visual words.

On upgrade, back up the volume before starting the new API and worker. The authenticated `GET /api/v1/admin/duplicates/backfill` endpoint reports `to_index`, `to_check` and the deferred subset. Pair outcomes include `pending`, `auto`, `updated`, `withdrawn`, `retained` and `excluded`. Missing historical files remain deferred until local media becomes available. Manual decisions take precedence over an in-flight comparison. Each verified pair carries the algorithm version and overlap rectangles. A future algorithm revision needs to enqueue active images again when increasing the feature version.

For a denser synthetic workload, pass `--noise 30000 --noise-words 350`. Each simulated image draws 280 words from the full vocabulary and 70 from a shared pool of 8,192, then removes duplicates. Use `--noise-words 1000` to simulate the older feature density. The timing includes both pHash and visual-word candidate retrieval. Verification runs only on the supplied photos and their variants. Use the same source directory and settings for comparisons.

Schema version 26 stores visual words in a contentless, positionless SQLite FTS5 index. A compressed list of sorted word deltas per image supports lookups and deletion. Allow time and disk space for the index migration and the WAL. The worker reduces existing features to eight points per cell in response order, losslessly compresses the retained descriptors, and updates their visual words in the same transaction. Existing duplicate decisions and completed checks are preserved. The migration reads only database contents and resumes between batches. Run `SELECT count(*) FROM duplicate_features WHERE compressed=0` to check how many images still await compaction.

SQLite reuses freed pages for subsequent writes. To return that space to the filesystem after compression, stop the API and worker and run `sqlite3 /path/to/gallery.sqlite3 'VACUUM;'`. Allow up to twice the database file size in free space for this operation.
