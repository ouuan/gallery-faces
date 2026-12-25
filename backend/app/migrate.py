"""Upgrade PostgreSQL or import a Gallery Faces SQLite v26 database."""

import argparse
import json
from importlib import import_module
import sqlite3
import zlib
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
from alembic import command
from sqlalchemy import ARRAY, JSON, Boolean, Date, DateTime, func, inspect, select, text
from sqlalchemy.orm import Session

from .database import Database, SCHEMA_LOCK, engine
from .group_index import refresh
from .migration_config import config
from .schema import DirtyGroup, DuplicateGroup, Setting, metadata


GROUP_INDEXES = {
    'dirty_groups', 'public_groups', 'public_group_people', 'public_group_posts',
    'review_groups', 'review_group_people', 'review_group_posts',
}
LEGACY_INTERNAL_TABLES = {'schema_version', 'duplicate_postings', 'duplicate_postings_config',
                          'duplicate_postings_data', 'duplicate_postings_idx'}
INSERTION_ORDER = {'game_matches', 'review_imports'}
ZERO_IS_UNSET = {'paused_until', 'retry_at', 'cache_retry_at', 'download_after', 'next_check'}


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def decode_json(table, column, value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError(f'Invalid JSON in SQLite {table}.{column}') from error


def unpack_words(packed):
    octets = np.frombuffer(zlib.decompress(packed), np.uint8).reshape(4, -1).T.copy()
    return octets.view('<u4').ravel().cumsum().tolist()


def compact_image(record):
    digest = record['sha256']
    display = record.pop('filename')
    original = record.pop('original_filename', None)
    if display != digest + '.jpg' or (original is not None and not original.startswith(digest)):
        raise ValueError(f"Unexpected filename for image {record['id']}")
    record['original_extension'] = original[len(digest):] if original else None
    display_hash = record.pop('image_sha256', None)
    record['display_sha256'] = None if record.get('display_mode') == 'original' else display_hash
    hidden = record.pop('hidden', False)
    record['trashed_at'] = (record.get('trashed_at') or datetime.now(timezone.utc)) if hidden else None


def import_sqlite(source, destination):
    versions = source.execute('SELECT version FROM schema_version').fetchall()
    if versions != [(26,)]:
        raise ValueError(f'Expected SQLite schema version 26, got {versions!r}')
    if source.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
        raise ValueError('SQLite integrity check failed')
    tables = {name for name, in source.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    expected = set(metadata.tables) - GROUP_INDEXES - {
        'duplicate_rechecks', 'duplicate_recheck_progress', 'duplicate_alignments', 'duplicate_word_frequencies'}
    if missing := expected - tables:
        raise ValueError(f'SQLite v26 is missing tables: {", ".join(sorted(missing))}')
    if unknown := tables - set(metadata.tables) - LEGACY_INTERNAL_TABLES:
        raise ValueError(f'Unrecognized SQLite tables: {", ".join(sorted(unknown))}')

    historical_ids = dict(source.execute('SELECT name,seq FROM sqlite_sequence'))
    purged = source.execute("SELECT value FROM private_config WHERE key='purged_image_id'").fetchone()
    if purged:
        historical_ids['images'] = max(int(purged[0]), historical_ids.get('images', 0))
    destination.execute(Setting.__table__.delete())
    copied = {}
    for table in reversed(metadata.sorted_tables):
        destination.exec_driver_sql(f'ALTER TABLE {quote(table.name)} DISABLE TRIGGER USER')
    for table in metadata.sorted_tables:
        name = table.name
        if name not in expected:
            continue
        sqlite_columns = {row[1] for row in source.execute(f'PRAGMA table_info({quote(name)})')}
        columns = [column.name for column in table.columns if column.name in sqlite_columns]
        if name == 'pending_file_deletions':
            sqlite_columns.discard('filename')
        if name == 'duplicate_checks' and 'kind' in sqlite_columns:
            columns.append('kind')
        if name == 'duplicate_word_lists' and 'packed' in sqlite_columns:
            columns.append('packed')
        if set(columns) != sqlite_columns:
            raise ValueError(f'Unrecognized SQLite columns in {name}: {sorted(sqlite_columns - set(columns))}')
        projection = ','.join(map(quote, columns))
        if name in ('groups', 'person_groups') and 'display_order' not in columns:
            order = 'group_id, person_id' if name == 'person_groups' else 'id'
            projection += f',row_number() OVER (ORDER BY {order})'
            columns.append('display_order')
        if name in INSERTION_ORDER:
            projection += ',rowid'
            columns.append('insertion_order')
        rows = source.execute(f'SELECT {projection} FROM {quote(name)}')
        count = 0
        while batch := rows.fetchmany(1000):
            records = [dict(zip(columns, row, strict=True)) for row in batch]
            if name == 'duplicate_checks':
                for record in records:
                    kind = record.pop('kind')
                    record['tags'] = ['legacy_difference' if kind == 'different' else kind]
            if name == 'settings':
                records = [record for record in records if record['key'] != 'review_ssim_threshold']
            if name == 'review_suggestions':
                for record in records:
                    if record['status'] == 'pending' and record['payload']:
                        payload = json.loads(record['payload']) if isinstance(record['payload'], str) else record['payload']
                        if payload.get('kind') == 'review_outcome':
                            record['status'] = 'recorded'
            for column in table.columns:
                if isinstance(column.type, Date) and not isinstance(column.type, DateTime) and column.name in columns:
                    for record in records:
                        if isinstance(record[column.name], str):
                            record[column.name] = date.fromisoformat(record[column.name])
                if isinstance(column.type, DateTime) and column.name in columns:
                    for record in records:
                        if isinstance(record[column.name], str):
                            value = datetime.fromisoformat(record[column.name].replace('Z', '+00:00'))
                            record[column.name] = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
                        elif isinstance(record[column.name], (int, float)):
                            record[column.name] = (None if record[column.name] == 0 and column.name in ZERO_IS_UNSET
                                                   else datetime.fromtimestamp(record[column.name], timezone.utc))
                if isinstance(column.type, Boolean) and column.name in columns:
                    for record in records:
                        record[column.name] = bool(record[column.name])
                if isinstance(column.type, JSON) and column.name in columns:
                    for record in records:
                        record[column.name] = decode_json(name, column.name, record[column.name])
                if isinstance(column.type, ARRAY) and column.name in columns and name != 'duplicate_word_lists':
                    for record in records:
                        if isinstance(record[column.name], str):
                            record[column.name] = json.loads(record[column.name])
            if name == 'images':
                for record in records:
                    compact_image(record)
            if name == 'duplicate_word_lists':
                for record in records:
                    record['words'] = unpack_words(record.pop('packed'))
            if name in ('publisher_rules', 'monitors'):
                for record in records:
                    record['username'] = record['username'].lower()
            if records:
                destination.execute(table.insert(), records)
            count += len(records)
        if count != destination.scalar(select(func.count()).select_from(table)):
            raise RuntimeError(f'Row count mismatch in {name}')
        copied[name] = count
        for column in table.columns:
            if column.identity is None:
                continue
            highest = max(destination.scalar(select(func.max(column))) or 0,
                          historical_ids.get(name, 0) if column.name == 'id' else 0)
            destination.execute(text('SELECT setval(pg_get_serial_sequence(:table_name,:column_name),:value,:used)'),
                                {'table_name': name, 'column_name': column.name, 'value': max(highest, 1), 'used': highest >= 1})
    for table in metadata.sorted_tables:
        destination.exec_driver_sql(f'ALTER TABLE {quote(table.name)} ENABLE TRIGGER USER')
    destination.execute(DirtyGroup.__table__.insert().from_select(['group_id'], select(DuplicateGroup.id)))
    sparse = import_module('.migrations.versions.0005_sparse_duplicate_checks', __package__)
    # Queue eligible v1 exclusions before compaction discards their evidence.
    # The scored-verifier seed below covers pending pairs and retained checks.
    destination.exec_driver_sql(f"""INSERT INTO duplicate_rechecks (a,b,version)
        SELECT c.a,c.b,5 FROM duplicate_checks c
        JOIN images l ON l.id=c.a JOIN images r ON r.id=c.b
        LEFT JOIN duplicate_decisions d USING (a,b)
        WHERE c.version=1 AND NOT l.hidden AND NOT r.hidden AND d.decision IS NULL
          AND c.outcome IN ('excluded','withdrawn')
          AND c.tags && ARRAY['legacy_difference','no_geometry','uncertain']
          AND NOT ('no_geometry'=ANY(c.tags) AND c.outcome='excluded'
                   AND coalesce({sparse.HASH_DISTANCE} > 10,false))""")
    sparse.compact_checks(destination)
    import_module('.migrations.versions.0009_score_uncertain_pairs', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0010_transform_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0011_local_edit_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0012_blur_precision_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0013_duplicate_alignments', __package__).seed_alignments(destination)
    import_module('.migrations.versions.0014_uncertain_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0017_unregistered_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0021_distinct_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0022_registration_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0023_distinct_threshold_rechecks', __package__).seed_rechecks(destination)
    import_module('.migrations.versions.0024_word_frequencies', __package__).seed_frequencies(destination)
    copied['duplicate_checks'] = destination.scalar(select(func.count()).select_from(metadata.tables['duplicate_checks']))
    with Session(bind=destination) as session:
        refresh(Database(session))
    return copied


def upgrade():
    with engine().begin() as connection:
        connection.execute(select(func.pg_advisory_xact_lock(SCHEMA_LOCK)))
        command.upgrade(config(connection), 'head')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('upgrade', help='Apply PostgreSQL schema revisions')
    importer = actions.add_parser('import-sqlite', help='Initialize an empty PostgreSQL database from SQLite v26')
    importer.add_argument('source', type=Path)
    args = parser.parse_args()
    if args.action == 'upgrade':
        upgrade()
        return

    with closing(sqlite3.connect(args.source.resolve().as_uri() + '?mode=ro', uri=True)) as source:
        source.execute('BEGIN')
        with engine().begin() as connection:
            connection.execute(select(func.pg_advisory_xact_lock(SCHEMA_LOCK)))
            if inspect(connection).get_table_names():
                raise SystemExit('PostgreSQL destination must be empty')
            command.upgrade(config(connection), 'head')
            copied = import_sqlite(source, connection)
    print(f'Imported {sum(copied.values())} rows across {len(copied)} tables.')


if __name__ == '__main__':
    main()
