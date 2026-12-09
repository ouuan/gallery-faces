"""Initial PostgreSQL schema."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0001'
down_revision = None


def upgrade():
    op.create_table('announcements',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()'), nullable=False),
        sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('daily_picks',
        sa.Column('filter_key', sa.Text(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('group_id', sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint('filter_key')
    )
    op.create_table('dirty_groups',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint('group_id')
    )
    op.create_table('download_rotation',
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('last_id', sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint('platform')
    )
    op.create_table('duplicate_groups',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('feedback_submissions',
        sa.Column('ip_hash', sa.Text(), nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('feedback_submission_ip', 'feedback_submissions', ['ip_hash', 'submitted_at'], unique=False)
    op.create_index('feedback_submission_time', 'feedback_submissions', ['submitted_at'], unique=False)
    op.create_table('game_boards',
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('game', sa.Text(), nullable=False),
        sa.Column('settings', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('filters', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('game_board_scope', 'game_boards', ['game', 'filters'], unique=False)
    op.create_table('game_matches',
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('code', sa.Text(), nullable=False),
        sa.Column('game', sa.Text(), nullable=False),
        sa.Column('solo', sa.Boolean(), nullable=False),
        sa.Column('phase', sa.Text(), nullable=False),
        sa.Column('touched', sa.Double(), nullable=False),
        sa.Column('state', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('insertion_order', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('insertion_order')
    )
    op.create_index('game_match_activity', 'game_matches', [sa.literal_column('touched DESC')], unique=False)
    op.create_index('game_room_current', 'game_matches', ['code'], unique=False)
    op.create_table('groups',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('name_ja', sa.Text(), nullable=True),
        sa.Column('color', sa.Text(), nullable=True),
        sa.CheckConstraint('length(trim(name))>0'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name')
    )
    op.create_table('media_cache_activity',
        sa.Column('minute', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('variant', sa.Text(), nullable=False),
        sa.Column('hits', sa.BigInteger(), nullable=False),
        sa.Column('misses', sa.BigInteger(), nullable=False),
        sa.Column('recoveries', sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint('minute', 'variant')
    )
    op.create_table('monitors',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=False),
        sa.Column('interval_minutes', sa.BigInteger(), server_default=sa.text('60'), nullable=False),
        sa.Column('paused', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('progress_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_check_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_task_id', sa.BigInteger(), nullable=True),
        sa.Column('generation', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('hashtags', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('scope', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('list_title', sa.Text(), nullable=True),
        sa.CheckConstraint('interval_minutes>=5'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('platform', 'username')
    )
    op.create_table('pending_file_deletions',
        sa.Column('path', sa.Text(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('path')
    )
    op.create_table('people',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('name_ja', sa.Text(), nullable=True),
        sa.CheckConstraint('length(trim(name))>0'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('posts',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('post_key', sa.Text(), nullable=False),
        sa.Column('author', sa.Text(), nullable=True),
        sa.Column('author_name', sa.Text(), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('url', sa.Text(), nullable=True),
        sa.Column('post_text', sa.Text(), nullable=True),
        sa.Column('collected_account', sa.Text(), nullable=True),
        sa.Column('coauthors', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column('embed_id', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('platform', 'post_key')
    )
    op.create_index('post_account', 'posts', ['platform', sa.literal_column('lower(author)')], unique=False)
    op.create_index('post_date', 'posts', ['published_at', 'id'], unique=False)
    op.create_index('post_embed', 'posts', ['platform', 'embed_id', 'id'], unique=False, postgresql_where=sa.text('embed_id IS NOT NULL'))
    op.create_index('post_publisher', 'posts', ['platform', sa.literal_column('lower(author)'), 'author_name'], unique=False, postgresql_where=sa.text("author IS NOT NULL AND TRIM(author) <> ''"))
    op.create_index('publisher_date', 'posts', ['platform', sa.literal_column('lower(author)'), 'published_at', 'id'], unique=False)
    op.create_table('private_config',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('key')
    )
    op.create_table('public_group_people',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('person_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('game_score', sa.Double(), nullable=True),
        sa.PrimaryKeyConstraint('group_id', 'person_id')
    )
    op.create_index('public_game_people', 'public_group_people', ['person_id', 'game_score', 'group_id'], unique=False, postgresql_where=sa.text('game_score IS NOT NULL'))
    op.create_index('public_group_people_reverse', 'public_group_people', ['person_id', 'group_id'], unique=False)
    op.create_table('public_group_posts',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('post_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint('group_id', 'post_id')
    )
    op.create_index('public_group_posts_reverse', 'public_group_posts', ['post_id', 'group_id'], unique=False)
    op.create_table('public_groups',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('representative', sa.BigInteger(), nullable=False),
        sa.Column('has_face', sa.Boolean(), nullable=False),
        sa.Column('first_post', sa.BigInteger(), nullable=False),
        sa.Column('stamp', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('group_id')
    )
    op.create_index('public_face_date', 'public_groups', ['stamp', 'group_id'], unique=False, postgresql_where=sa.text('has_face'))
    op.create_index('public_group_date', 'public_groups', ['stamp', 'group_id'], unique=False)
    op.create_table('publisher_avatars',
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=False),
        sa.Column('digest', sa.Text(), nullable=True),
        sa.Column('image', sa.LargeBinary(), nullable=True),
        sa.Column('next_check', sa.DateTime(timezone=True), nullable=True),
        sa.Column('failures', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.PrimaryKeyConstraint('platform', 'username')
    )
    op.create_index('avatar_digest', 'publisher_avatars', ['digest'], unique=False)
    op.create_table('publisher_rules',
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=False),
        sa.Column('label', sa.Text(), nullable=False),
        sa.Column('blocked', sa.JSON(), nullable=False),
        sa.CheckConstraint('username=lower(username)'),
        sa.PrimaryKeyConstraint('platform', 'username')
    )
    op.create_table('review_attachments',
        sa.Column('digest', sa.Text(), nullable=False),
        sa.Column('jpeg', sa.LargeBinary(), nullable=False),
        sa.Column('width', sa.BigInteger(), nullable=False),
        sa.Column('height', sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint('digest')
    )
    op.create_table('review_batches',
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('total', sa.BigInteger(), nullable=False),
        sa.Column('done', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('expires', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('review_group_people',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('person_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint('group_id', 'person_id')
    )
    op.create_index('review_group_people_reverse', 'review_group_people', ['person_id', 'group_id'], unique=False)
    op.create_table('review_group_posts',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('post_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint('group_id', 'post_id')
    )
    op.create_index('review_group_posts_reverse', 'review_group_posts', ['post_id', 'group_id'], unique=False)
    op.create_table('review_groups',
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('representative', sa.BigInteger(), nullable=False),
        sa.Column('review', sa.Boolean(), nullable=False),
        sa.Column('unknown', sa.Boolean(), nullable=False),
        sa.Column('no_faces', sa.Boolean(), nullable=False),
        sa.Column('failed', sa.Boolean(), nullable=False),
        sa.Column('pending', sa.Boolean(), nullable=False),
        sa.Column('incomplete', sa.Boolean(), nullable=False),
        sa.Column('feedback', sa.Boolean(), nullable=False),
        sa.Column('repeated_person', sa.Boolean(), nullable=False),
        sa.Column('min_game_score', sa.Double(), nullable=True),
        sa.PrimaryKeyConstraint('group_id')
    )
    op.create_index('review_game_score', 'review_groups', ['min_game_score'], unique=False, postgresql_where=sa.text('min_game_score IS NOT NULL'))
    op.create_index('review_group_failed', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('failed'))
    op.create_index('review_group_feedback', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('feedback'))
    op.create_index('review_group_incomplete', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('incomplete'))
    op.create_index('review_group_no_faces', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('no_faces'))
    op.create_index('review_group_pending', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('pending'))
    op.create_index('review_group_repeated_person', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('repeated_person'))
    op.create_index('review_group_review', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('review'))
    op.create_index('review_group_unknown', 'review_groups', ['group_id'], unique=False, postgresql_where=sa.text('unknown'))
    op.create_table('review_imports',
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('extension', sa.Text(), nullable=False),
        sa.Column('upload', sa.LargeBinary(), nullable=True),
        sa.Column('added', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('recorded', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('duplicates', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('insertion_order', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('sessions',
        sa.Column('token_hash', sa.Text(), nullable=False),
        sa.Column('expires', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('token_hash')
    )
    op.create_table('settings',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('key')
    )
    op.create_table('accounts',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('person_id', sa.BigInteger(), nullable=True),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('person_id', 'platform', 'username')
    )
    op.create_table('game_records',
        sa.Column('board', sa.Text(), nullable=False),
        sa.Column('nickname', sa.Text(), nullable=False),
        sa.Column('correct', sa.BigInteger(), nullable=False),
        sa.Column('cells', sa.BigInteger(), nullable=False),
        sa.Column('deviation', sa.Double(), nullable=False),
        sa.Column('rounds', sa.BigInteger(), nullable=False),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['board'], ['game_boards.id'], ),
        sa.PrimaryKeyConstraint('board', 'nickname')
    )
    op.create_table('game_uploads',
        sa.Column('match_id', sa.Text(), nullable=False),
        sa.Column('player', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('nickname', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['match_id'], ['game_matches.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('match_id', 'player')
    )
    op.create_table('images',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.Column('width', sa.BigInteger(), nullable=False),
        sa.Column('height', sa.BigInteger(), nullable=False),
        sa.Column('phash', sa.Text(), nullable=True),
        sa.Column('group_id', sa.BigInteger(), nullable=False),
        sa.Column('detection', sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('hidden', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()'), nullable=True),
        sa.Column('file_size', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('image_used', sa.Double(), nullable=True),
        sa.Column('image_evicted', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('original_used', sa.Double(), nullable=True),
        sa.Column('original_evicted', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('cache_retry_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('original_failures', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('original_lost', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('image_sha256', sa.Text(), nullable=True),
        sa.Column('thumbnail_sha256', sa.Text(), nullable=True),
        sa.Column('original_filename', sa.Text(), nullable=True),
        sa.Column('trashed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('thumbnail_format', sa.Text(), server_default=sa.text("'jpeg'"), nullable=False),
        sa.Column('display_mode', sa.Text(), server_default=sa.text("'legacy'"), nullable=False),
        sa.ForeignKeyConstraint(['group_id'], ['duplicate_groups.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('sha256')
    )
    op.create_index('duplicate_phash_0', 'images', [sa.literal_column("substr(right('0000000000000000'||phash,16),1,4)")], unique=False, postgresql_where=sa.text('phash IS NOT NULL'))
    op.create_index('duplicate_phash_1', 'images', [sa.literal_column("substr(right('0000000000000000'||phash,16),5,4)")], unique=False, postgresql_where=sa.text('phash IS NOT NULL'))
    op.create_index('duplicate_phash_2', 'images', [sa.literal_column("substr(right('0000000000000000'||phash,16),9,4)")], unique=False, postgresql_where=sa.text('phash IS NOT NULL'))
    op.create_index('duplicate_phash_3', 'images', [sa.literal_column("substr(right('0000000000000000'||phash,16),13,4)")], unique=False, postgresql_where=sa.text('phash IS NOT NULL'))
    op.create_index('image_filename', 'images', ['filename'], unique=False)
    op.create_index('image_group', 'images', ['group_id'], unique=False)
    op.create_index('image_image_sha256', 'images', ['image_sha256'], unique=False)
    op.create_index('image_jpeg_thumbnail', 'images', ['id'], unique=False, postgresql_where=sa.text("thumbnail_format='jpeg'"))
    op.create_index('image_pending_backfill', 'images', ['id'], unique=False, postgresql_where=sa.text('hidden=false AND (image_sha256 IS NULL OR thumbnail_sha256 IS NULL OR original_filename IS NULL)'))
    op.create_index('image_public_group', 'images', ['group_id', sa.literal_column('file_size DESC'), 'id'], unique=False, postgresql_where=sa.text("hidden=false AND detection='done'"))
    op.create_index('image_review_group', 'images', ['group_id', sa.literal_column('file_size DESC'), 'id'], unique=False, postgresql_where=sa.text('hidden=false'))
    op.create_index('image_thumbnail_sha256', 'images', ['thumbnail_sha256'], unique=False)
    op.create_index('image_trash', 'images', ['hidden', 'trashed_at', 'id'], unique=False)
    op.create_index('legacy_display', 'images', ['id'], unique=False, postgresql_where=sa.text("display_mode='legacy' AND hidden=false"))
    op.create_table('person_groups',
        sa.Column('person_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('group_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(['group_id'], ['groups.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('person_id', 'group_id')
    )
    op.create_table('review_detections',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('attachment', sa.Text(), nullable=False),
        sa.Column('model', sa.Text(), nullable=False),
        sa.Column('threshold', sa.Double(), nullable=True),
        sa.Column('detections', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(['attachment'], ['review_attachments.digest'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('attachment', 'model', 'threshold')
    )
    op.create_table('review_group_roster',
        sa.Column('batch', sa.Text(), nullable=False),
        sa.Column('exported_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('group_id', sa.BigInteger(), nullable=True),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('name_ja', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['batch'], ['review_batches.id'], ),
        sa.ForeignKeyConstraint(['group_id'], ['groups.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('batch', 'exported_id')
    )
    op.create_table('review_roster',
        sa.Column('batch', sa.Text(), nullable=False),
        sa.Column('exported_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('person_id', sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(['batch'], ['review_batches.id'], ),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('batch', 'exported_id')
    )
    op.create_table('review_snapshots',
        sa.Column('batch', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['batch'], ['review_batches.id'], ),
        sa.PrimaryKeyConstraint('batch', 'image_id')
    )
    op.create_table('duplicate_backfill',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('phase', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('retry_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id')
    )
    op.create_index('duplicate_work_order', 'duplicate_backfill', ['phase', 'retry_at', 'image_id'], unique=False)
    op.create_table('duplicate_checks',
        sa.Column('a', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('b', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('version', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('rects', sa.JSON(none_as_null=True), nullable=True),
        sa.Column('outcome', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['a'], ['images.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['b'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('a', 'b')
    )
    op.create_index('duplicate_checks_right', 'duplicate_checks', ['b', 'a'], unique=False)
    op.create_table('duplicate_decisions',
        sa.Column('a', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('b', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('decision', sa.Text(), nullable=False),
        sa.Column('score', sa.Double(), nullable=True),
        sa.ForeignKeyConstraint(['a'], ['images.id'], ),
        sa.ForeignKeyConstraint(['b'], ['images.id'], ),
        sa.PrimaryKeyConstraint('a', 'b')
    )
    op.create_index('decision_pairs', 'duplicate_decisions', ['decision', 'a', 'b', 'score'], unique=False)
    op.create_index('decision_right_image', 'duplicate_decisions', ['b', 'a'], unique=False)
    op.create_table('duplicate_features',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('version', sa.BigInteger(), nullable=False),
        sa.Column('rect', postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column('trimmed_hash', sa.Text(), nullable=True),
        sa.Column('points', sa.LargeBinary(), nullable=False),
        sa.Column('descriptors', sa.LargeBinary(), nullable=False),
        sa.Column('compressed', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id')
    )
    op.create_index('duplicate_trimmed_hash_0', 'duplicate_features', [sa.literal_column("substr(right('0000000000000000'||trimmed_hash,16),1,4)")], unique=False, postgresql_where=sa.text('trimmed_hash IS NOT NULL'))
    op.create_index('duplicate_trimmed_hash_1', 'duplicate_features', [sa.literal_column("substr(right('0000000000000000'||trimmed_hash,16),5,4)")], unique=False, postgresql_where=sa.text('trimmed_hash IS NOT NULL'))
    op.create_index('duplicate_trimmed_hash_2', 'duplicate_features', [sa.literal_column("substr(right('0000000000000000'||trimmed_hash,16),9,4)")], unique=False, postgresql_where=sa.text('trimmed_hash IS NOT NULL'))
    op.create_index('duplicate_trimmed_hash_3', 'duplicate_features', [sa.literal_column("substr(right('0000000000000000'||trimmed_hash,16),13,4)")], unique=False, postgresql_where=sa.text('trimmed_hash IS NOT NULL'))
    op.create_index('duplicate_uncompacted', 'duplicate_features', ['image_id'], unique=False, postgresql_where=sa.text('compressed=false'))
    op.create_table('duplicate_word_lists',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('packed', sa.LargeBinary(), nullable=False),
        sa.Column('words', postgresql.ARRAY(sa.BigInteger()), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id')
    )
    op.create_index('duplicate_visual_words', 'duplicate_word_lists', ['words'], unique=False, postgresql_using='gin')
    op.create_table('faces',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=False),
        sa.Column('box', postgresql.ARRAY(sa.Double()), nullable=False),
        sa.Column('embedding', sa.LargeBinary(), nullable=True),
        sa.Column('model_version', sa.Text(), nullable=True),
        sa.Column('person_id', sa.BigInteger(), nullable=True),
        sa.Column('locked', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('ignored', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('candidates', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('revision', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('face_image', 'faces', ['image_id'], unique=False)
    op.create_table('import_locations',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('path', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id', 'path')
    )
    op.create_table('pending_deduplications',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id')
    )
    op.create_table('pending_restore_checks',
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('image_id')
    )
    op.create_table('review_suggestions',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('batch', sa.Text(), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('fingerprint', sa.Text(), nullable=False),
        sa.Column('attachment', sa.Text(), nullable=True),
        sa.Column('detection_id', sa.BigInteger(), nullable=True),
        sa.Column('chosen_face', sa.BigInteger(), nullable=True),
        sa.Column('status', sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('created_person', sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(['attachment'], ['review_attachments.digest'], ),
        sa.ForeignKeyConstraint(['batch', 'image_id'], ['review_snapshots.batch', 'review_snapshots.image_id'], ),
        sa.ForeignKeyConstraint(['created_person'], ['people.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['detection_id'], ['review_detections.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('batch', 'fingerprint'),
        sa.UniqueConstraint('batch', 'key')
    )
    op.create_index('review_outcomes', 'review_suggestions', ['status', 'batch', 'image_id'], unique=False, postgresql_where=sa.text("payload->>'kind'='review_outcome'"))
    op.create_index('review_person_keys', 'review_suggestions', ['batch', sa.literal_column("(payload->>'person_id')")], unique=True, postgresql_where=sa.text("payload->>'kind'='create_person'"))
    op.create_index('review_queue_page', 'review_suggestions', ['image_id', 'id'], unique=False, postgresql_where=sa.text("status IN ('pending','recorded')"))
    op.create_index('review_suggestions_page', 'review_suggestions', ['status', 'image_id', 'id'], unique=False)
    op.create_table('sources',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=False),
        sa.Column('post_id', sa.BigInteger(), nullable=False),
        sa.Column('media_key', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.ForeignKeyConstraint(['post_id'], ['posts.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('post_id', 'media_key')
    )
    op.create_index('source_image', 'sources', ['image_id'], unique=False)
    op.create_index('source_image_post', 'sources', ['image_id', 'post_id'], unique=False)
    op.create_index('source_post_image', 'sources', ['post_id', 'image_id'], unique=False)
    op.create_table('tasks',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=True),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('status', sa.Text(), server_default=sa.text("'queued'"), nullable=False),
        sa.Column('stage', sa.Text(), server_default=sa.text("'等待处理'"), nullable=False),
        sa.Column('target_version', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('processed_version', sa.BigInteger(), server_default=sa.text('-1'), nullable=False),
        sa.Column('done', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('total', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('speed', sa.Double(), server_default=sa.text('0'), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('cancel_requested', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()'), nullable=True),
        sa.Column('retry_info', sa.JSON(none_as_null=True), nullable=True),
        sa.Column('download_after', sa.DateTime(timezone=True), nullable=True),
        sa.Column('rounds', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('queue_rank_at', sa.BigInteger(), nullable=True),
        sa.Column('subtype', sa.Text(), sa.Computed("CASE kind\n    WHEN 'download' THEN CASE\n        WHEN payload->>'url' LIKE '%/i/lists/%' THEN 'list'\n        WHEN payload->>'url' LIKE ANY (ARRAY['%x.com/%/status/%', '%twitter.com/%/status/%',\n            '%instagram.com/p/%', '%instagram.com/reel/%', '%instagram.com/tv/%']) THEN 'post' ELSE 'account' END\n    WHEN 'monitor' THEN CASE WHEN payload->>'mode'='backfill' THEN 'monitor_backfill'\n        ELSE coalesce(payload->>'trigger','monitor') END\n    WHEN 'detect' THEN CASE WHEN payload->>'mode'='highres' THEN 'highres' ELSE 'auto' END\n    WHEN 'rematch' THEN CASE WHEN (payload->>'refresh_all')::boolean THEN 'all_faces' ELSE 'unknown' END\n    WHEN 'restore' THEN CASE WHEN payload->>'mode'='cache_restore' THEN 'cache_restore' ELSE 'trash_restore' END\n    ELSE kind END", persisted=True), nullable=True),
        sa.Column('tier', sa.Text(), nullable=True),
        sa.Column('stalled_rounds', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('round_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('runtime_seconds', sa.BigInteger(), nullable=True),
        sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('download_platform', sa.Text(), sa.Computed("CASE\n    WHEN kind='restore' AND payload->>'mode'='cache_restore'\n        AND payload->>'source' IN ('x','instagram') THEN payload->>'source'\n    WHEN kind IN ('download','monitor') THEN CASE\n        WHEN replace(lower(payload->>'url'),'https://www.','https://') LIKE 'https://instagram.com/%' THEN 'instagram'\n        WHEN replace(lower(payload->>'url'),'https://www.','https://') LIKE ANY\n            (ARRAY['https://x.com/%','https://twitter.com/%']) THEN 'x' END END", persisted=True), nullable=True),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('active_avatar', 'tasks', ['payload'], unique=True, postgresql_where=sa.text("kind='avatar' AND status IN ('queued','running')"))
    op.create_index('one_active_monitor', 'tasks', [sa.literal_column("((payload->>'monitor_id')::bigint)")], unique=True, postgresql_where=sa.text("kind='monitor' AND status IN ('queued','running')"))
    op.create_index('one_active_rematch', 'tasks', ['image_id'], unique=True, postgresql_where=sa.text("kind='rematch' AND status IN ('queued','running')"))
    op.create_index('one_active_restore', 'tasks', ['image_id'], unique=True, postgresql_where=sa.text("kind='restore' AND status IN ('queued','running')"))
    op.create_index('task_active_queue_tail', 'tasks', ['queue_rank_at'], unique=False, postgresql_where=sa.text("status IN ('queued','running')"))
    op.create_index('task_compute_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), sa.literal_column("(kind='rematch') DESC"), 'id'], unique=False, postgresql_where=sa.text("status='queued' AND kind IN ('detect','rematch')"))
    op.create_index('task_image_queue', 'tasks', ['image_id', 'id'], unique=False, postgresql_where=sa.text("status IN ('queued','running')"))
    op.create_index('task_image_status', 'tasks', ['image_id', 'status', 'kind', 'id'], unique=False)
    op.create_index('task_io_queue', 'tasks', [sa.literal_column("(CASE tier WHEN 'avatar' THEN 0 WHEN 'single' THEN 1 WHEN 'scheduled' THEN 2 WHEN 'bulk' THEN 3 WHEN 'maintenance' THEN 4 END)"), 'queue_rank_at', 'id'], unique=False, postgresql_where=sa.text("status='queued' AND NOT (kind IN ('detect','rematch'))"))
    op.create_index('task_single_redetect', 'tasks', ['image_id', 'id'], unique=False, postgresql_where=sa.text("status='queued' AND kind='detect' AND tier='single' AND subtype='highres'"))
    op.create_table('directory_items',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('path', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id', 'path', 'image_id')
    )
    op.create_table('download_bindings',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('account_id', sa.BigInteger(), nullable=True),
        sa.Column('reassign', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id', 'platform')
    )
    op.create_table('download_cursors',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('cursor', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id')
    )
    op.create_table('download_item_errors',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('post_key', sa.Text(), nullable=False),
        sa.Column('media', sa.Text(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id', 'platform', 'post_key', 'media')
    )
    op.create_table('download_items',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('post_key', sa.Text(), nullable=False),
        sa.Column('media', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id', 'platform', 'post_key', 'media')
    )
    op.create_table('download_parts',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('media', sa.Text(), nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.Column('validator', sa.Text(), nullable=True),
        sa.Column('resume_offset', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id'),
        sa.UniqueConstraint('filename')
    )
    op.create_table('download_proxies',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('alias', sa.Text(), nullable=False),
        sa.Column('url', sa.Text(), nullable=False),
        sa.Column('hint', sa.Text(), nullable=False),
        sa.Column('test_id', sa.BigInteger(), nullable=True),
        sa.Column('tested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('test_result', sa.JSON(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(['test_id'], ['tasks.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('download_ready',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.Column('meta', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('task_id'),
        sa.UniqueConstraint('filename')
    )
    op.create_table('feedback',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()'), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('face_id', sa.BigInteger(), nullable=True),
        sa.Column('face_revision', sa.BigInteger(), nullable=True),
        sa.Column('original_name', sa.Text(), nullable=True),
        sa.Column('suggested_person_id', sa.BigInteger(), nullable=True),
        sa.Column('suggested_name', sa.Text(), nullable=True),
        sa.Column('not_face', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.CheckConstraint("status IN ('pending','resolved')"),
        sa.ForeignKeyConstraint(['face_id'], ['faces.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['suggested_person_id'], ['people.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('feedback_image_status', 'feedback', ['image_id', 'status', 'id'], unique=False)
    op.create_table('reference_images',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('person_id', sa.BigInteger(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), nullable=True),
        sa.Column('face_id', sa.BigInteger(), nullable=True),
        sa.Column('filename', sa.Text(), nullable=True),
        sa.Column('box', postgresql.ARRAY(sa.Double()), nullable=True),
        sa.Column('embedding', sa.LargeBinary(), nullable=False),
        sa.Column('model_version', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['face_id'], ['faces.id'], ),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('restore_batches',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('last_id', sa.BigInteger(), nullable=False),
        sa.Column('legacy_task', sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(['legacy_task'], ['tasks.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('review_face_identity',
        sa.Column('face_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('token', sa.Text(), server_default=sa.text("replace(gen_random_uuid()::text,'-','')"), nullable=False),
        sa.ForeignKeyConstraint(['face_id'], ['faces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('face_id')
    )
    op.create_table('review_history',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('face_id', sa.BigInteger(), nullable=True),
        sa.Column('before_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('after_revision', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('statement_timestamp()'), nullable=True),
        sa.ForeignKeyConstraint(['face_id'], ['faces.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('review_result_keys',
        sa.Column('batch', sa.Text(), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('suggestion', sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(['suggestion'], ['review_suggestions.id'], ),
        sa.PrimaryKeyConstraint('batch', 'key')
    )
    op.create_table('download_accounts',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('platform', sa.Text(), nullable=False),
        sa.Column('alias', sa.Text(), nullable=False),
        sa.Column('cookies', sa.LargeBinary(), nullable=False),
        sa.Column('proxy_id', sa.BigInteger(), nullable=True),
        sa.Column('enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('legacy', sa.BigInteger(), nullable=True),
        sa.Column('hint', sa.Text(), nullable=True),
        sa.Column('test_id', sa.BigInteger(), nullable=True),
        sa.Column('tested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('test_result', sa.JSON(none_as_null=True), nullable=True),
        sa.Column('round_pause_minutes', sa.BigInteger(), server_default=sa.text('1'), nullable=False),
        sa.Column('rate_limit_pause_minutes', sa.BigInteger(), server_default=sa.text('15'), nullable=False),
        sa.Column('paused_until', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['proxy_id'], ['download_proxies.id'], ),
        sa.ForeignKeyConstraint(['test_id'], ['tasks.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('platform', 'legacy')
    )
    op.create_table('restore_pending',
        sa.Column('batch_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('image_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(['batch_id'], ['restore_batches.id'], ),
        sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('batch_id', 'source', 'image_id')
    )
    op.create_index('restore_pending_image', 'restore_pending', ['batch_id', 'image_id'], unique=False)
    op.create_table('restore_sources',
        sa.Column('task_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('batch_id', sa.BigInteger(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['batch_id'], ['restore_batches.id'], ),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ),
        sa.PrimaryKeyConstraint('task_id'),
        sa.UniqueConstraint('batch_id', 'source')
    )

    install_triggers()
    settings = sa.table('settings', sa.column('key', sa.Text), sa.column('value', sa.Text))
    op.bulk_insert(settings, [
        {'key': 'reference_version', 'value': '0'},
        {'key': 'threshold', 'value': '0.5'},
        {'key': 'margin', 'value': '0.1'},
        {'key': 'phash_distance', 'value': '4'},
        {'key': 'aspect_tolerance', 'value': '0.01'},
        {'key': 'ssim_threshold', 'value': '0.98'},
        {'key': 'site_title', 'value': 'Gallery Faces'},
        {'key': 'agent_review_rules', 'value': ''},
        {'key': 'detection_threshold', 'value': '0.5'},
        {'key': 'face_game_threshold', 'value': '0.3'},
        {'key': 'og_title', 'value': ''},
        {'key': 'og_title_ja', 'value': ''},
        {'key': 'og_description', 'value': ''},
        {'key': 'og_description_ja', 'value': ''},
        {'key': 'og_image', 'value': ''},
        {'key': 'og_image_ja', 'value': ''},
        {'key': 'og_url', 'value': ''},
        {'key': 'og_url_ja', 'value': ''},
    ])


def install_triggers():
    connection = op.get_bind()

    def trigger(name, table, event, body):
        connection.exec_driver_sql(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN {body} END
            $$""")
        connection.exec_driver_sql(f'CREATE TRIGGER {name} {event} ON {table} FOR EACH ROW EXECUTE FUNCTION {name}()')

    trigger('task_rank', 'tasks', 'BEFORE INSERT', """
        IF NEW.queue_rank_at IS NULL AND NEW.status='queued' THEN NEW.queue_rank_at := (SELECT coalesce(max(queue_rank_at),0)+1 FROM tasks WHERE status IN ('queued','running')); END IF;
        RETURN NEW;""")
    trigger('task_tier', 'tasks', 'AFTER INSERT', """
        IF NEW.tier IS NULL THEN
            UPDATE tasks SET tier=CASE NEW.subtype WHEN 'avatar' THEN 'avatar' WHEN 'post' THEN 'single'
                WHEN 'trash_restore' THEN 'single' WHEN 'cache_restore' THEN 'maintenance'
                WHEN 'highres' THEN 'single' WHEN 'all_faces' THEN 'single' WHEN 'unknown' THEN 'maintenance'
                WHEN 'monitor_scheduled' THEN 'scheduled' WHEN 'monitor_now' THEN 'scheduled' ELSE 'bulk' END
            WHERE id=NEW.id;
        END IF;
        RETURN NULL;""")
    trigger('task_runtime', 'tasks', 'BEFORE UPDATE OF status', """
        IF OLD.status='running' AND NEW.status!='running' AND OLD.runtime_seconds IS NOT NULL THEN
            NEW.runtime_seconds := OLD.runtime_seconds + greatest(0, trunc(extract(epoch FROM statement_timestamp()
                - coalesce(OLD.round_started_at,OLD.started_at)::timestamptz)));
        END IF;
        RETURN NEW;""")
    trigger('task_cleanup', 'tasks', 'AFTER UPDATE OF status', """
        IF (NEW.kind IN ('download','monitor') OR NEW.subtype='cache_restore') AND NEW.status IN ('done','cancelled','failed') THEN
            DELETE FROM download_ready WHERE task_id=NEW.id;
            DELETE FROM download_parts WHERE task_id=NEW.id;
            DELETE FROM download_cursors WHERE task_id=NEW.id;
            DELETE FROM download_item_errors WHERE task_id=NEW.id;
            DELETE FROM download_items WHERE task_id=NEW.id AND (NEW.status='done' OR NEW.kind='monitor');
        END IF;
        IF NEW.kind='import' AND NEW.status='done' THEN DELETE FROM directory_items WHERE task_id=NEW.id; END IF;
        RETURN NULL;""")
    trigger('duplicate_visibility', 'images', 'AFTER INSERT OR UPDATE OF hidden', """
        IF TG_OP='INSERT' THEN
            IF NEW.hidden=false AND EXISTS(SELECT 1 FROM duplicate_backfill) THEN
                INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
            END IF;
        ELSIF NEW.hidden!=OLD.hidden THEN
            DELETE FROM duplicate_backfill WHERE image_id=NEW.id;
            IF NEW.hidden=false THEN INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id); END IF;
        END IF;
        RETURN NULL;""")
    trigger('hidden_restore_check', 'images', 'AFTER UPDATE OF hidden', """
        IF OLD.hidden=false AND NEW.hidden=true THEN
            INSERT INTO pending_restore_checks(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
        END IF;
        RETURN NULL;""")
    trigger('expire_media_cache_activity', 'media_cache_activity', 'AFTER INSERT', """
        DELETE FROM media_cache_activity WHERE minute<=NEW.minute-1440;
        RETURN NULL;""")
    trigger('post_embed', 'posts', 'BEFORE INSERT OR UPDATE OF platform,url', """
        NEW.embed_id := CASE NEW.platform
            WHEN 'x' THEN substring(NEW.url FROM '(?i)^https://(?:www\\.)?(?:x|twitter)\\.com(?::0)?/(?:[^/?#]+/status|i/web/status)/([0-9]+)(?:[/?#].*|$)')
            WHEN 'instagram' THEN substring(NEW.url FROM '(?i)^https://(?:www\\.)?instagram\\.com(?::0)?/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?:[/?#].*|$)')
        END;
        RETURN NEW;""")

    for table, columns, groups in (
        ('images', ('group_id', 'file_size', 'hidden', 'detection'), 'SELECT {row}.group_id'),
        ('sources', ('image_id', 'post_id'), 'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('faces', ('image_id', 'person_id', 'ignored', 'locked', 'embedding', 'candidates'),
         'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('feedback', ('image_id', 'status'), 'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('posts', ('author', 'published_at', 'url'),
         'SELECT i.group_id FROM sources s JOIN images i ON i.id=s.image_id WHERE s.post_id={row}.id'),
    ):
        def mark(row):
            return f'INSERT INTO dirty_groups {groups.format(row=row)} ON CONFLICT DO NOTHING;'

        trigger(f'dirty_{table}_insert', table, 'AFTER INSERT', mark('NEW') + ' RETURN NULL;')
        trigger(f'dirty_{table}_delete', table, 'BEFORE DELETE', mark('OLD') + ' RETURN OLD;')
        changes = ' OR '.join(f'OLD.{column} IS DISTINCT FROM NEW.{column}' for column in columns)
        trigger(f'dirty_{table}_update', table, f'AFTER UPDATE OF {",".join(columns)}',
                f'IF {changes} THEN {mark("OLD")} {mark("NEW")} END IF; RETURN NULL;')


def downgrade():
    raise RuntimeError('Restore the previous backup to downgrade the database')
