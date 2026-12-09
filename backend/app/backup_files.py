"""Stream the media part of a Compose backup."""

import argparse
import os
import sys
import tarfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['export', 'restore'])
    args = parser.parse_args()
    root = Path(os.environ.get('DATA_DIR', '/data'))
    if args.action == 'export':
        with tarfile.open(mode='w|', fileobj=sys.stdout.buffer, dereference=True) as archive:
            for path in sorted(root.iterdir()):
                if path.name not in ('gallery.sqlite3', 'gallery.sqlite3-wal', 'gallery.sqlite3-shm', 'gallery.sqlite3-journal'):
                    archive.add(path, arcname=path.name, filter=lambda item: item if item.isfile() or item.isdir() else None)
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
