from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Computed, Date, DateTime, Double, ForeignKey, ForeignKeyConstraint, Identity,
    Index, Integer, JSON, LargeBinary, MetaData, Table, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase


metadata = MetaData()
NOW = 'statement_timestamp()'

TASK_SUBTYPE = """CASE kind
    WHEN 'download' THEN CASE
        WHEN payload->>'url' LIKE '%/i/lists/%' THEN 'list'
        WHEN payload->>'url' LIKE ANY (ARRAY['%x.com/%/status/%', '%twitter.com/%/status/%',
            '%instagram.com/p/%', '%instagram.com/reel/%', '%instagram.com/tv/%']) THEN 'post' ELSE 'account' END
    WHEN 'monitor' THEN CASE WHEN payload->>'mode'='backfill' THEN 'monitor_backfill'
        ELSE coalesce(payload->>'trigger','monitor') END
    WHEN 'detect' THEN CASE WHEN payload->>'mode'='highres' THEN 'highres' ELSE 'auto' END
    WHEN 'rematch' THEN CASE WHEN (payload->>'refresh_all')::boolean THEN 'all_faces' ELSE 'unknown' END
    WHEN 'restore' THEN CASE WHEN payload->>'mode'='cache_restore' THEN 'cache_restore' ELSE 'trash_restore' END
    ELSE kind END"""

DOWNLOAD_PLATFORM = """CASE
    WHEN kind='restore' AND payload->>'mode'='cache_restore'
        AND payload->>'source' IN ('x','instagram') THEN payload->>'source'
    WHEN kind IN ('download','monitor') THEN CASE
        WHEN replace(lower(payload->>'url'),'https://www.','https://') LIKE 'https://instagram.com/%' THEN 'instagram'
        WHEN replace(lower(payload->>'url'),'https://www.','https://') LIKE ANY
            (ARRAY['https://x.com/%','https://twitter.com/%']) THEN 'x' END END"""


accounts = Table(
    'accounts', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('person_id', BigInteger, ForeignKey('people.id', ondelete='CASCADE')),
    Column('platform', Text, nullable=False),
    Column('username', Text, nullable=False),
    UniqueConstraint('person_id', 'platform', 'username'),
)

announcements = Table(
    'announcements', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('title', Text, nullable=False),
    Column('content', Text, nullable=False),
    Column('published_at', DateTime(timezone=True), nullable=False, server_default=text(NOW)),
    Column('archived_at', DateTime(timezone=True)),
)

daily_picks = Table(
    'daily_picks', metadata,
    Column('filter_key', Text, primary_key=True),
    Column('day', Date, nullable=False),
    Column('group_id', BigInteger, nullable=False),
)

directory_items = Table(
    'directory_items', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('path', Text, primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False),
)

dirty_groups = Table(
    'dirty_groups', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
)

download_accounts = Table(
    'download_accounts', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('platform', Text, nullable=False),
    Column('alias', Text, nullable=False),
    Column('cookies', LargeBinary, nullable=False),
    Column('proxy_id', BigInteger, ForeignKey('download_proxies.id')),
    Column('enabled', Boolean, nullable=False, server_default=text('false')),
    Column('legacy', BigInteger),
    Column('hint', Text),
    Column('test_id', BigInteger, ForeignKey('tasks.id', ondelete='SET NULL')),
    Column('tested_at', DateTime(timezone=True)),
    Column('test_result', JSON),
    Column('round_pause_minutes', BigInteger, nullable=False, server_default=text('1')),
    Column('rate_limit_pause_minutes', BigInteger, nullable=False, server_default=text('15')),
    Column('paused_until', DateTime(timezone=True)),
    UniqueConstraint('platform', 'legacy'),
)

download_bindings = Table(
    'download_bindings', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('platform', Text, primary_key=True),
    Column('account_id', BigInteger),
    Column('reassign', Boolean, nullable=False, server_default=text('false')),
)

download_cursors = Table(
    'download_cursors', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('cursor', Text, nullable=False),
)

download_item_errors = Table(
    'download_item_errors', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('platform', Text, primary_key=True),
    Column('post_key', Text, primary_key=True),
    Column('media', Text, primary_key=True),
    Column('reason', Text, nullable=False),
)

download_items = Table(
    'download_items', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('platform', Text, primary_key=True),
    Column('post_key', Text, primary_key=True),
    Column('media', Text, primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id')),
)

download_parts = Table(
    'download_parts', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('media', Text, nullable=False),
    Column('filename', Text, nullable=False),
    Column('validator', Text),
    Column('resume_offset', BigInteger, nullable=False, server_default=text('0')),
    UniqueConstraint('filename'),
)

download_proxies = Table(
    'download_proxies', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('alias', Text, nullable=False),
    Column('url', Text, nullable=False),
    Column('hint', Text, nullable=False),
    Column('test_id', BigInteger, ForeignKey('tasks.id', ondelete='SET NULL')),
    Column('tested_at', DateTime(timezone=True)),
    Column('test_result', JSON),
)

download_ready = Table(
    'download_ready', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('filename', Text, nullable=False),
    Column('meta', JSON, nullable=False),
    UniqueConstraint('filename'),
)

download_rotation = Table(
    'download_rotation', metadata,
    Column('platform', Text, primary_key=True),
    Column('last_id', BigInteger, nullable=False),
)

duplicate_backfill = Table(
    'duplicate_backfill', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('phase', BigInteger, nullable=False, server_default=text('0')),
    Column('retry_at', DateTime(timezone=True)),
)

duplicate_checks = Table(
    'duplicate_checks', metadata,
    Column('a', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('b', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('version', BigInteger, nullable=False),
    Column('kind', Text, nullable=False),
    Column('rects', JSON),
    Column('outcome', Text, nullable=False),
)

duplicate_decisions = Table(
    'duplicate_decisions', metadata,
    Column('a', BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False),
    Column('b', BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False),
    Column('decision', Text, nullable=False),
    Column('score', Double),
)

duplicate_features = Table(
    'duplicate_features', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('version', BigInteger, nullable=False),
    Column('rect', ARRAY(Integer), nullable=False),
    Column('trimmed_hash', Text),
    Column('points', LargeBinary, nullable=False),
    Column('descriptors', LargeBinary, nullable=False),
    Column('compressed', Boolean, nullable=False, server_default=text('false')),
)

duplicate_groups = Table(
    'duplicate_groups', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
)

duplicate_word_lists = Table(
    'duplicate_word_lists', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('packed', LargeBinary, nullable=False),
    Column('words', ARRAY(BigInteger), nullable=False),
)

faces = Table(
    'faces', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id'), nullable=False),
    Column('box', ARRAY(Double), nullable=False),
    Column('embedding', LargeBinary),
    Column('model_version', Text),
    Column('person_id', BigInteger, ForeignKey('people.id', ondelete='SET NULL')),
    Column('locked', Boolean, nullable=False, server_default=text('false')),
    Column('ignored', Boolean, nullable=False, server_default=text('false')),
    Column('candidates', JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column('revision', BigInteger, nullable=False, server_default=text('0')),
)

feedback = Table(
    'feedback', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), nullable=False),
    Column('content', Text, nullable=False),
    Column('status', Text, nullable=False, server_default=text("'pending'")),
    Column('created_at', DateTime(timezone=True), nullable=False, server_default=text(NOW)),
    Column('resolved_at', DateTime(timezone=True)),
    Column('face_id', BigInteger, ForeignKey('faces.id', ondelete='SET NULL')),
    Column('face_revision', BigInteger),
    Column('original_name', Text),
    Column('suggested_person_id', BigInteger, ForeignKey('people.id', ondelete='SET NULL')),
    Column('suggested_name', Text),
    Column('not_face', Boolean, nullable=False, server_default=text('false')),
    CheckConstraint("status IN ('pending','resolved')"),
)

feedback_submissions = Table(
    'feedback_submissions', metadata,
    Column('ip_hash', Text, nullable=False),
    Column('submitted_at', DateTime(timezone=True), nullable=False),
)

game_boards = Table(
    'game_boards', metadata,
    Column('id', Text, primary_key=True),
    Column('game', Text, nullable=False),
    Column('settings', JSONB, nullable=False),
    Column('filters', JSONB, nullable=False),
)

game_matches = Table(
    'game_matches', metadata,
    Column('id', Text, primary_key=True),
    Column('code', Text, nullable=False),
    Column('game', Text, nullable=False),
    Column('solo', Boolean, nullable=False),
    Column('phase', Text, nullable=False),
    Column('touched', Double, nullable=False),
    Column('state', JSONB, nullable=False),
    Column('insertion_order', BigInteger, Identity(), nullable=False),
    UniqueConstraint('insertion_order'),
)

game_records = Table(
    'game_records', metadata,
    Column('board', Text, ForeignKey('game_boards.id'), primary_key=True),
    Column('nickname', Text, primary_key=True),
    Column('correct', BigInteger, nullable=False),
    Column('cells', BigInteger, nullable=False),
    Column('deviation', Double, nullable=False),
    Column('rounds', BigInteger, nullable=False),
    Column('recorded_at', DateTime(timezone=True), nullable=False),
)

game_uploads = Table(
    'game_uploads', metadata,
    Column('match_id', Text, ForeignKey('game_matches.id', ondelete='CASCADE'), primary_key=True),
    Column('player', BigInteger, primary_key=True, autoincrement=False),
    Column('nickname', Text, nullable=False),
)

groups = Table(
    'groups', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('name', Text, nullable=False),
    Column('name_ja', Text),
    Column('color', Text),
    UniqueConstraint('name'),
    CheckConstraint('length(trim(name))>0'),
)

images = Table(
    'images', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('sha256', Text, nullable=False),
    Column('filename', Text, nullable=False),
    Column('width', BigInteger, nullable=False),
    Column('height', BigInteger, nullable=False),
    Column('phash', Text),
    Column('group_id', BigInteger, ForeignKey('duplicate_groups.id'), nullable=False),
    Column('detection', Text, nullable=False, server_default=text("'pending'")),
    Column('error', Text),
    Column('hidden', Boolean, nullable=False, server_default=text('false')),
    Column('created_at', DateTime(timezone=True), server_default=text(NOW)),
    Column('file_size', BigInteger, nullable=False, server_default=text('0')),
    Column('image_used', Double),
    Column('image_evicted', Boolean, nullable=False, server_default=text('false')),
    Column('original_used', Double),
    Column('original_evicted', Boolean, nullable=False, server_default=text('false')),
    Column('cache_retry_at', DateTime(timezone=True)),
    Column('original_failures', BigInteger, nullable=False, server_default=text('0')),
    Column('original_lost', Boolean, nullable=False, server_default=text('false')),
    Column('image_sha256', Text),
    Column('thumbnail_sha256', Text),
    Column('original_filename', Text),
    Column('trashed_at', DateTime(timezone=True)),
    Column('thumbnail_format', Text, nullable=False, server_default=text("'jpeg'")),
    Column('display_mode', Text, nullable=False, server_default=text("'legacy'")),
    UniqueConstraint('sha256'),
)

import_locations = Table(
    'import_locations', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('path', Text, primary_key=True),
)

media_cache_activity = Table(
    'media_cache_activity', metadata,
    Column('minute', BigInteger, primary_key=True, autoincrement=False),
    Column('variant', Text, primary_key=True),
    Column('hits', BigInteger, nullable=False),
    Column('misses', BigInteger, nullable=False),
    Column('recoveries', BigInteger, nullable=False),
)

monitors = Table(
    'monitors', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('platform', Text, nullable=False),
    Column('username', Text, nullable=False),
    Column('interval_minutes', BigInteger, nullable=False, server_default=text('60')),
    Column('paused', BigInteger, nullable=False, server_default=text('0')),
    Column('start_at', DateTime(timezone=True), nullable=False),
    Column('progress_at', DateTime(timezone=True)),
    Column('next_check_at', DateTime(timezone=True), nullable=False),
    Column('last_checked_at', DateTime(timezone=True)),
    Column('last_task_id', BigInteger),
    Column('generation', BigInteger, nullable=False, server_default=text('0')),
    Column('hashtags', JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column('scope', JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column('list_title', Text),
    UniqueConstraint('platform', 'username'),
    CheckConstraint('interval_minutes>=5'),
)

pending_deduplications = Table(
    'pending_deduplications', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
)

pending_file_deletions = Table(
    'pending_file_deletions', metadata,
    Column('path', Text, primary_key=True),
    Column('sha256', Text, nullable=False),
    Column('filename', Text, nullable=False),
)

pending_restore_checks = Table(
    'pending_restore_checks', metadata,
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
)

people = Table(
    'people', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('name', Text, nullable=False),
    Column('name_ja', Text),
    CheckConstraint('length(trim(name))>0'),
)

person_groups = Table(
    'person_groups', metadata,
    Column('person_id', BigInteger, ForeignKey('people.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('group_id', BigInteger, ForeignKey('groups.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
)

posts = Table(
    'posts', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('platform', Text, nullable=False),
    Column('post_key', Text, nullable=False),
    Column('author', Text),
    Column('author_name', Text),
    Column('published_at', DateTime(timezone=True)),
    Column('url', Text),
    Column('post_text', Text),
    Column('collected_account', Text),
    Column('coauthors', JSONB),
    Column('embed_id', Text),
    UniqueConstraint('platform', 'post_key'),
)

private_config = Table(
    'private_config', metadata,
    Column('key', Text, primary_key=True),
    Column('value', Text, nullable=False),
)

public_group_people = Table(
    'public_group_people', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('person_id', BigInteger, primary_key=True, autoincrement=False),
    Column('game_score', Double),
)

public_group_posts = Table(
    'public_group_posts', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('post_id', BigInteger, primary_key=True, autoincrement=False),
)

public_groups = Table(
    'public_groups', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('representative', BigInteger, nullable=False),
    Column('has_face', BigInteger, nullable=False),
    Column('first_post', BigInteger, nullable=False),
    Column('stamp', Text, nullable=False),
)

publisher_avatars = Table(
    'publisher_avatars', metadata,
    Column('platform', Text, primary_key=True),
    Column('username', Text, primary_key=True),
    Column('digest', Text),
    Column('image', LargeBinary),
    Column('next_check', DateTime(timezone=True)),
    Column('failures', BigInteger, nullable=False, server_default=text('0')),
)

publisher_rules = Table(
    'publisher_rules', metadata,
    Column('platform', Text, primary_key=True),
    Column('username', Text, primary_key=True),
    Column('label', Text, nullable=False),
    Column('blocked', JSON, nullable=False),
    CheckConstraint('username=lower(username)'),
)

reference_images = Table(
    'reference_images', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('person_id', BigInteger, ForeignKey('people.id', ondelete='CASCADE'), nullable=False),
    Column('image_id', BigInteger, ForeignKey('images.id')),
    Column('face_id', BigInteger, ForeignKey('faces.id')),
    Column('filename', Text),
    Column('box', ARRAY(Double)),
    Column('embedding', LargeBinary, nullable=False),
    Column('model_version', Text, nullable=False),
)

restore_batches = Table(
    'restore_batches', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('last_id', BigInteger, nullable=False),
    Column('legacy_task', BigInteger, ForeignKey('tasks.id')),
)

restore_pending = Table(
    'restore_pending', metadata,
    Column('batch_id', BigInteger, ForeignKey('restore_batches.id'), primary_key=True, autoincrement=False),
    Column('source', Text, primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
)

restore_sources = Table(
    'restore_sources', metadata,
    Column('task_id', BigInteger, ForeignKey('tasks.id'), primary_key=True, autoincrement=False),
    Column('batch_id', BigInteger, ForeignKey('restore_batches.id'), nullable=False),
    Column('source', Text, nullable=False),
    UniqueConstraint('batch_id', 'source'),
)

review_attachments = Table(
    'review_attachments', metadata,
    Column('digest', Text, primary_key=True),
    Column('jpeg', LargeBinary, nullable=False),
    Column('width', BigInteger, nullable=False),
    Column('height', BigInteger, nullable=False),
)

review_batches = Table(
    'review_batches', metadata,
    Column('id', Text, primary_key=True),
    Column('status', Text, nullable=False),
    Column('instructions', Text, nullable=False),
    Column('total', BigInteger, nullable=False),
    Column('done', BigInteger, nullable=False, server_default=text('0')),
    Column('expires', DateTime(timezone=True)),
    Column('error', Text),
)

review_detections = Table(
    'review_detections', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('attachment', Text, ForeignKey('review_attachments.digest'), nullable=False),
    Column('model', Text, nullable=False),
    Column('threshold', Double),
    Column('detections', JSON, nullable=False),
    UniqueConstraint('attachment', 'model', 'threshold'),
)

review_face_identity = Table(
    'review_face_identity', metadata,
    Column('face_id', BigInteger, ForeignKey('faces.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
    Column('token', Text, nullable=False, server_default=text("replace(gen_random_uuid()::text,'-','')")),
)

review_group_people = Table(
    'review_group_people', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('person_id', BigInteger, primary_key=True, autoincrement=False),
)

review_group_posts = Table(
    'review_group_posts', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('post_id', BigInteger, primary_key=True, autoincrement=False),
)

review_group_roster = Table(
    'review_group_roster', metadata,
    Column('batch', Text, ForeignKey('review_batches.id'), primary_key=True),
    Column('exported_id', BigInteger, primary_key=True, autoincrement=False),
    Column('group_id', BigInteger, ForeignKey('groups.id', ondelete='SET NULL')),
    Column('name', Text, nullable=False),
    Column('name_ja', Text),
)

review_groups = Table(
    'review_groups', metadata,
    Column('group_id', BigInteger, primary_key=True, autoincrement=False),
    Column('representative', BigInteger, nullable=False),
    Column('review', BigInteger, nullable=False),
    Column('unknown', BigInteger, nullable=False),
    Column('no_faces', BigInteger, nullable=False),
    Column('failed', BigInteger, nullable=False),
    Column('pending', BigInteger, nullable=False),
    Column('incomplete', BigInteger, nullable=False),
    Column('feedback', BigInteger, nullable=False),
    Column('repeated_person', BigInteger, nullable=False),
    Column('min_game_score', Double),
)

review_history = Table(
    'review_history', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('face_id', BigInteger, ForeignKey('faces.id')),
    Column('before_json', JSONB, nullable=False),
    Column('after_revision', BigInteger, nullable=False),
    Column('created_at', DateTime(timezone=True), server_default=text(NOW)),
)

review_imports = Table(
    'review_imports', metadata,
    Column('id', Text, primary_key=True),
    Column('status', Text, nullable=False),
    Column('extension', Text, nullable=False),
    Column('upload', LargeBinary),
    Column('added', BigInteger, nullable=False, server_default=text('0')),
    Column('recorded', BigInteger, nullable=False, server_default=text('0')),
    Column('duplicates', BigInteger, nullable=False, server_default=text('0')),
    Column('error', Text),
    Column('insertion_order', BigInteger, Identity(), nullable=False),
)

review_result_keys = Table(
    'review_result_keys', metadata,
    Column('batch', Text, primary_key=True),
    Column('key', Text, primary_key=True),
    Column('content', Text, nullable=False),
    Column('suggestion', BigInteger, ForeignKey('review_suggestions.id'), nullable=False),
)

review_roster = Table(
    'review_roster', metadata,
    Column('batch', Text, ForeignKey('review_batches.id'), primary_key=True),
    Column('exported_id', BigInteger, primary_key=True, autoincrement=False),
    Column('person_id', BigInteger, ForeignKey('people.id', ondelete='SET NULL')),
)

review_snapshots = Table(
    'review_snapshots', metadata,
    Column('batch', Text, ForeignKey('review_batches.id'), primary_key=True),
    Column('image_id', BigInteger, primary_key=True, autoincrement=False),
    Column('snapshot', JSONB, nullable=False),
)

review_suggestions = Table(
    'review_suggestions', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('batch', Text, nullable=False),
    Column('key', Text, nullable=False),
    Column('image_id', BigInteger, nullable=False),
    Column('payload', JSONB, nullable=False),
    Column('fingerprint', Text, nullable=False),
    Column('attachment', Text, ForeignKey('review_attachments.digest')),
    Column('detection_id', BigInteger, ForeignKey('review_detections.id')),
    Column('chosen_face', BigInteger),
    Column('status', Text, nullable=False, server_default=text("'pending'")),
    Column('created_person', BigInteger, ForeignKey('people.id', ondelete='SET NULL')),
    ForeignKeyConstraint(('batch', 'image_id'), ('review_snapshots.batch', 'review_snapshots.image_id')),
    UniqueConstraint('batch', 'fingerprint'),
    UniqueConstraint('batch', 'key'),
)

sessions = Table(
    'sessions', metadata,
    Column('token_hash', Text, primary_key=True),
    Column('expires', DateTime(timezone=True), nullable=False),
)

settings = Table(
    'settings', metadata,
    Column('key', Text, primary_key=True),
    Column('value', Text, nullable=False),
)

sources = Table(
    'sources', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('image_id', BigInteger, ForeignKey('images.id'), nullable=False),
    Column('post_id', BigInteger, ForeignKey('posts.id'), nullable=False),
    Column('media_key', Text, nullable=False),
    UniqueConstraint('post_id', 'media_key'),
)

tasks = Table(
    'tasks', metadata,
    Column('id', BigInteger, Identity(), primary_key=True),
    Column('kind', Text, nullable=False),
    Column('image_id', BigInteger, ForeignKey('images.id')),
    Column('payload', JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column('status', Text, nullable=False, server_default=text("'queued'")),
    Column('stage', Text, nullable=False, server_default=text("'等待处理'")),
    Column('target_version', BigInteger, nullable=False, server_default=text('0')),
    Column('processed_version', BigInteger, nullable=False, server_default=text('-1')),
    Column('done', BigInteger, nullable=False, server_default=text('0')),
    Column('total', BigInteger, nullable=False, server_default=text('0')),
    Column('speed', Double, nullable=False, server_default=text('0')),
    Column('error', Text),
    Column('cancel_requested', Boolean, nullable=False, server_default=text('false')),
    Column('finished_at', DateTime(timezone=True)),
    Column('created_at', DateTime(timezone=True), server_default=text(NOW)),
    Column('retry_info', JSON),
    Column('download_after', DateTime(timezone=True)),
    Column('rounds', BigInteger, nullable=False, server_default=text('0')),
    Column('queue_rank_at', BigInteger),
    Column('subtype', Text, Computed(TASK_SUBTYPE, persisted=True)),
    Column('tier', Text),
    Column('stalled_rounds', BigInteger, nullable=False, server_default=text('0')),
    Column('started_at', DateTime(timezone=True)),
    Column('round_started_at', DateTime(timezone=True)),
    Column('runtime_seconds', BigInteger),
    Column('result', JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column('download_platform', Text, Computed(DOWNLOAD_PLATFORM, persisted=True)),
)

Index('active_avatar', tasks.c.payload, unique=True, postgresql_where=text("kind='avatar' AND status IN ('queued','running')"), _table=tasks)
Index('avatar_digest', publisher_avatars.c.digest, _table=publisher_avatars)
Index('decision_pairs', duplicate_decisions.c.decision, duplicate_decisions.c.a, duplicate_decisions.c.b, duplicate_decisions.c.score, _table=duplicate_decisions)
Index('decision_right_image', duplicate_decisions.c.b, duplicate_decisions.c.a, _table=duplicate_decisions)
Index('duplicate_checks_right', duplicate_checks.c.b, duplicate_checks.c.a, _table=duplicate_checks)
Index('duplicate_phash_0', text("substr(right('0000000000000000'||phash,16),1,4)"), postgresql_where=text('phash IS NOT NULL'), _table=images)
Index('duplicate_phash_1', text("substr(right('0000000000000000'||phash,16),5,4)"), postgresql_where=text('phash IS NOT NULL'), _table=images)
Index('duplicate_phash_2', text("substr(right('0000000000000000'||phash,16),9,4)"), postgresql_where=text('phash IS NOT NULL'), _table=images)
Index('duplicate_phash_3', text("substr(right('0000000000000000'||phash,16),13,4)"), postgresql_where=text('phash IS NOT NULL'), _table=images)
Index('duplicate_trimmed_hash_0', text("substr(right('0000000000000000'||trimmed_hash,16),1,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=duplicate_features)
Index('duplicate_trimmed_hash_1', text("substr(right('0000000000000000'||trimmed_hash,16),5,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=duplicate_features)
Index('duplicate_trimmed_hash_2', text("substr(right('0000000000000000'||trimmed_hash,16),9,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=duplicate_features)
Index('duplicate_trimmed_hash_3', text("substr(right('0000000000000000'||trimmed_hash,16),13,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=duplicate_features)
Index('duplicate_uncompacted', duplicate_features.c.image_id, postgresql_where=text('compressed=false'), _table=duplicate_features)
Index('duplicate_work_order', duplicate_backfill.c.phase, duplicate_backfill.c.retry_at, duplicate_backfill.c.image_id, _table=duplicate_backfill)
Index('face_image', faces.c.image_id, _table=faces)
Index('feedback_image_status', feedback.c.image_id, feedback.c.status, feedback.c.id, _table=feedback)
Index('feedback_submission_ip', feedback_submissions.c.ip_hash, feedback_submissions.c.submitted_at, _table=feedback_submissions)
Index('feedback_submission_time', feedback_submissions.c.submitted_at, _table=feedback_submissions)
Index('game_board_scope', game_boards.c.game, game_boards.c.filters, _table=game_boards)
Index('game_match_activity', text('touched DESC'), _table=game_matches)
Index('game_room_current', game_matches.c.code, _table=game_matches)
Index('image_filename', images.c.filename, _table=images)
Index('image_group', images.c.group_id, _table=images)
Index('image_image_sha256', images.c.image_sha256, _table=images)
Index('image_jpeg_thumbnail', images.c.id, postgresql_where=text("thumbnail_format='jpeg'"), _table=images)
Index('image_pending_backfill', images.c.id, postgresql_where=text('hidden=false AND (image_sha256 IS NULL OR thumbnail_sha256 IS NULL OR original_filename IS NULL)'), _table=images)
Index('image_public_group', images.c.group_id, text('file_size DESC'), images.c.id, postgresql_where=text("hidden=false AND detection='done'"), _table=images)
Index('image_review_group', images.c.group_id, text('file_size DESC'), images.c.id, postgresql_where=text('hidden=false'), _table=images)
Index('image_thumbnail_sha256', images.c.thumbnail_sha256, _table=images)
Index('image_trash', images.c.hidden, images.c.trashed_at, images.c.id, _table=images)
Index('legacy_display', images.c.id, postgresql_where=text("display_mode='legacy' AND hidden=false"), _table=images)
Index('one_active_monitor', text("((payload->>'monitor_id')::bigint)"), unique=True, postgresql_where=text("kind='monitor' AND status IN ('queued','running')"), _table=tasks)
Index('one_active_rematch', tasks.c.image_id, unique=True, postgresql_where=text("kind='rematch' AND status IN ('queued','running')"), _table=tasks)
Index('one_active_restore', tasks.c.image_id, unique=True, postgresql_where=text("kind='restore' AND status IN ('queued','running')"), _table=tasks)
Index('post_account', posts.c.platform, text('lower(author)'), _table=posts)
Index('post_date', posts.c.published_at, posts.c.id, _table=posts)
Index('post_embed', posts.c.platform, posts.c.embed_id, posts.c.id, postgresql_where=text('embed_id IS NOT NULL'), _table=posts)
Index('post_publisher', posts.c.platform, text('lower(author)'), posts.c.author_name, postgresql_where=text("author IS NOT NULL AND TRIM(author) <> ''"), _table=posts)
Index('public_face_date', public_groups.c.stamp, public_groups.c.group_id, postgresql_where=text('has_face=1'), _table=public_groups)
Index('public_game_people', public_group_people.c.person_id, public_group_people.c.game_score, public_group_people.c.group_id, postgresql_where=text('game_score IS NOT NULL'), _table=public_group_people)
Index('public_group_date', public_groups.c.stamp, public_groups.c.group_id, _table=public_groups)
Index('public_group_people_reverse', public_group_people.c.person_id, public_group_people.c.group_id, _table=public_group_people)
Index('public_group_posts_reverse', public_group_posts.c.post_id, public_group_posts.c.group_id, _table=public_group_posts)
Index('publisher_date', posts.c.platform, text('lower(author)'), posts.c.published_at, posts.c.id, _table=posts)
Index('restore_pending_image', restore_pending.c.batch_id, restore_pending.c.image_id, _table=restore_pending)
Index('review_game_score', review_groups.c.min_game_score, postgresql_where=text('min_game_score IS NOT NULL'), _table=review_groups)
Index('review_group_failed', review_groups.c.group_id, postgresql_where=text('failed=1'), _table=review_groups)
Index('review_group_feedback', review_groups.c.group_id, postgresql_where=text('feedback=1'), _table=review_groups)
Index('review_group_incomplete', review_groups.c.group_id, postgresql_where=text('incomplete=1'), _table=review_groups)
Index('review_group_no_faces', review_groups.c.group_id, postgresql_where=text('no_faces=1'), _table=review_groups)
Index('review_group_pending', review_groups.c.group_id, postgresql_where=text('pending=1'), _table=review_groups)
Index('review_group_people_reverse', review_group_people.c.person_id, review_group_people.c.group_id, _table=review_group_people)
Index('review_group_posts_reverse', review_group_posts.c.post_id, review_group_posts.c.group_id, _table=review_group_posts)
Index('review_group_repeated_person', review_groups.c.group_id, postgresql_where=text('repeated_person=1'), _table=review_groups)
Index('review_group_review', review_groups.c.group_id, postgresql_where=text('review=1'), _table=review_groups)
Index('review_group_unknown', review_groups.c.group_id, postgresql_where=text('unknown=1'), _table=review_groups)
Index('review_outcomes', review_suggestions.c.status, review_suggestions.c.batch, review_suggestions.c.image_id, postgresql_where=text("payload->>'kind'='review_outcome'"), _table=review_suggestions)
Index('review_person_keys', review_suggestions.c.batch, text("(payload->>'person_id')"), unique=True, postgresql_where=text("payload->>'kind'='create_person'"), _table=review_suggestions)
Index('review_queue_page', review_suggestions.c.image_id, review_suggestions.c.id, postgresql_where=text("status IN ('pending','recorded')"), _table=review_suggestions)
Index('review_suggestions_page', review_suggestions.c.status, review_suggestions.c.image_id, review_suggestions.c.id, _table=review_suggestions)
Index('source_image', sources.c.image_id, _table=sources)
Index('source_image_post', sources.c.image_id, sources.c.post_id, _table=sources)
Index('source_post_image', sources.c.post_id, sources.c.image_id, _table=sources)
Index('task_active_queue_tail', tasks.c.queue_rank_at, postgresql_where=text("status IN ('queued','running')"), _table=tasks)
Index('task_compute_queue', text("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), text("(kind='rematch') DESC"), tasks.c.id, postgresql_where=text("status='queued' AND kind IN ('detect','rematch')"), _table=tasks)
Index('task_image_queue', tasks.c.image_id, tasks.c.id, postgresql_where=text("status IN ('queued','running')"), _table=tasks)
Index('task_image_status', tasks.c.image_id, tasks.c.status, tasks.c.kind, tasks.c.id, _table=tasks)
Index('task_io_queue', text("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), tasks.c.queue_rank_at, tasks.c.id, postgresql_where=text("status='queued' AND NOT (kind IN ('detect','rematch'))"), _table=tasks)
Index('task_single_redetect', tasks.c.image_id, tasks.c.id, postgresql_where=text("status='queued' AND kind='detect' AND tier='single' AND subtype='highres'"), _table=tasks)

Index('duplicate_visual_words', duplicate_word_lists.c.words, postgresql_using='gin')


class Base(DeclarativeBase):
    metadata = metadata


class Announcement(Base):
    __table__ = announcements
