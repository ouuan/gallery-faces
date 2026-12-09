"""Back up or restore the Compose database and media together while writers are stopped."""

import argparse
import subprocess
import tarfile
import tempfile
from pathlib import Path


def compose(*args, **kwargs):
    return subprocess.run(['docker', 'compose', *args], check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['backup', 'restore'])
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    if compose('ps', '--status', 'running', '--services', 'web', 'worker', capture_output=True).stdout.strip():
        raise SystemExit('Stop web and worker first')
    postgres = ('exec', '-T', 'postgres')
    media = ('run', '--rm', '--no-deps', '-T', 'web', 'python', '-m', 'app.backup_files')
    with tempfile.TemporaryDirectory(prefix='gallery-backup-') as directory:
        dump = Path(directory) / 'database.dump'
        assets = Path(directory) / 'media.tar'
        if args.action == 'backup':
            with dump.open('wb') as output:
                compose(*postgres, 'pg_dump', '-Fc', '-U', 'gallery', 'gallery', stdout=output)
            with assets.open('wb') as output:
                compose(*media, 'export', stdout=output)
            with tarfile.open(args.archive, 'x') as archive:
                for path in (dump, assets):
                    archive.add(path, arcname=path.name)
            return
        with tarfile.open(args.archive, 'r:') as archive:
            if sorted(archive.getnames()) != ['database.dump', 'media.tar'] or not all(item.isfile() for item in archive):
                raise SystemExit('Expected a Gallery Faces PostgreSQL backup')
            archive.extractall(directory, filter='data')
        tables = compose(*postgres, 'psql', '-U', 'gallery', '-d', 'gallery', '-Atc',
                         "SELECT count(*) FROM pg_tables WHERE schemaname=current_schema()", capture_output=True)
        if tables.stdout.strip() != b'0':
            raise SystemExit('Restore requires an empty database')
        with assets.open('rb') as source:
            compose(*media, 'restore', stdin=source)
        with dump.open('rb') as source:
            compose(*postgres, 'pg_restore', '--single-transaction', '--no-owner', '--no-privileges',
                    '-U', 'gallery', '-d', 'gallery', stdin=source)


if __name__ == '__main__':
    main()
