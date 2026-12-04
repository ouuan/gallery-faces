# Validating duplicate retrieval

Run the benchmark from the repository root with the backend environment. It builds a disposable SQLite database under `/tmp/gallery-faces` and reads source photos from the supplied directory.

```sh
PYTHONPATH=backend backend/.venv/bin/python scripts/validation/duplicate_retrieval.py photos --generate
PYTHONPATH=backend backend/.venv/bin/python scripts/validation/duplicate_retrieval.py held-out --labels pairs.json
```

`--generate` creates asymmetric padding, off-center resized crops and patterned padding on JPEG copies of each source. `--labels` accepts a JSON array of triples with paths relative to the photo directory, for example `[["original.jpg", "cropped.jpg", "crop"], ["frame1.jpg", "frame2.jpg", "burst"]]`. Supported labels are `whole`, `padding`, `crop`, `pattern` and `burst`. List every distinct-frame pair in each labeled burst. Keep variants of a source and frames of a burst together when splitting calibration and held-out sets.

For each label the report counts input pairs, pairs retrieved, pairs queued or merged, and incorrect automatic merges. Release targets are ≥99% recall for pure padding, ≥95% for crops retaining at least one quarter of the source, ≤1 false pending pair per 100 burst images and zero incorrect automatic merges. Evaluate complex borders separately. Include changes to eyes, mouths and hands, including after cropping or padding.

For capacity measurements use a representative 100,000-image directory with `--probes 100`. The report includes index footprint, indexing throughput, query and verification P95 latency, and image decodes per probe. `--noise 100000` adds 100,000 synthetic hash records with 24 random visual words each for a lightweight lookup stress test. Real images contribute up to 384 descriptors and three visual words per descriptor.

On upgrade, back up the volume before starting the new API and worker. The authenticated `GET /api/v1/admin/duplicates/backfill` endpoint reports `to_index`, `to_check` and the deferred subset. Pair outcomes include `pending`, `auto`, `updated`, `withdrawn`, `retained` and `excluded`. Missing historical files remain deferred until local media becomes available. Manual decisions take precedence over an in-flight comparison. Each verified pair carries the algorithm version and overlap rectangles. A future algorithm revision needs to enqueue active images again when increasing the feature version.
