"""Stream the media part of a Compose backup."""

import argparse
import os
import sys
import tarfile
from pathlib import Path


def review_archives():
    import sqlalchemy as sa
    from .database import engine
    from .schema import ReviewBatch

    with engine().connect() as db:
        return set(db.scalars(sa.select(ReviewBatch.id).where(ReviewBatch.status == 'ready', ReviewBatch.expires > sa.func.now())))


def media_paths(root, available_exports=review_archives):
    for name in ('originals', 'images', 'thumbs', 'references', 'models'):
        path = root / name
        if path.is_dir() and not path.is_symlink():
            yield path
    for name, patterns in [('downloads', ('ready-*', 'partial-*')), ('review-exports', ('*.zip',))]:
        folder = root / name
        if folder.is_symlink():
            continue
        valid = available_exports() if name == 'review-exports' and folder.is_dir() and any(folder.glob('*.zip')) else None
        for pattern in patterns:
            for path in sorted(folder.glob(pattern)):
                if path.is_file() and not path.is_symlink() and (valid is None or path.stem in valid):
                    yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['export', 'restore'])
    args = parser.parse_args()
    root = Path(os.environ.get('DATA_DIR', '/data'))
    if args.action == 'export':
        with tarfile.open(mode='w|', fileobj=sys.stdout.buffer) as archive:
            for path in media_paths(root):
                archive.add(path, arcname=path.relative_to(root), filter=lambda item: item if item.isfile() or item.isdir() else None)
    else:
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise SystemExit('Restore requires an empty media volume')
        with tarfile.open(mode='r|', fileobj=sys.stdin.buffer) as archive:
            for member in archive:
                if not (member.isfile() or member.isdir()) or '..' in Path(member.name).parts or Path(member.name).is_absolute():
                    raise SystemExit('Unsafe archive member')
                archive.extract(member, root, filter='data')


if __name__ == '__main__':
    main()
