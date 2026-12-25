from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Computed, Date, DateTime, Double, ForeignKey, ForeignKeyConstraint, Identity,
    Index, Integer, JSON, LargeBinary, Text, TypeDecorator, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


metadata = Base.metadata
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


class Account(Base):
    __tablename__ = 'accounts'
    __table_args__ = (
        UniqueConstraint('person_id', 'platform', 'username'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    person_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='CASCADE'))
    platform: Mapped[str] = mapped_column(Text)
    username: Mapped[str] = mapped_column(Text)


class Announcement(Base):
    __tablename__ = 'announcements'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text(NOW))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyPick(Base):
    __tablename__ = 'daily_picks'

    filter_key: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date)
    group_id: Mapped[int] = mapped_column(BigInteger)


class DirectoryItem(Base):
    __tablename__ = 'directory_items'

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False)


class DirtyGroup(Base):
    __tablename__ = 'dirty_groups'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class DownloadAccount(Base):
    __tablename__ = 'download_accounts'
    __table_args__ = (
        UniqueConstraint('platform', 'legacy'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    platform: Mapped[str] = mapped_column(Text)
    alias: Mapped[str] = mapped_column(Text)
    cookies: Mapped[bytes] = mapped_column(LargeBinary)
    proxy_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('download_proxies.id'))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    legacy: Mapped[int | None] = mapped_column(BigInteger)
    hint: Mapped[str | None] = mapped_column(Text)
    test_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='SET NULL'))
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    test_result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    round_pause_minutes: Mapped[int] = mapped_column(BigInteger, server_default=text('1'))
    rate_limit_pause_minutes: Mapped[int] = mapped_column(BigInteger, server_default=text('15'))
    paused_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DownloadBinding(Base):
    __tablename__ = 'download_bindings'

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(BigInteger)
    reassign: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))


class DownloadCursor(Base):
    __tablename__ = 'download_cursors'

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    cursor: Mapped[str] = mapped_column(Text)


class DownloadItemError(Base):
    __tablename__ = 'download_item_errors'

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    post_key: Mapped[str] = mapped_column(Text, primary_key=True)
    media: Mapped[str] = mapped_column(Text, primary_key=True)
    reason: Mapped[str] = mapped_column(Text)


class DownloadItem(Base):
    __tablename__ = 'download_items'

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    post_key: Mapped[str] = mapped_column(Text, primary_key=True)
    media: Mapped[str] = mapped_column(Text, primary_key=True)
    image_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('images.id'))


class DownloadPart(Base):
    __tablename__ = 'download_parts'
    __table_args__ = (
        UniqueConstraint('filename'),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    media: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    validator: Mapped[str | None] = mapped_column(Text)
    resume_offset: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))


class DownloadProxy(Base):
    __tablename__ = 'download_proxies'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    alias: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    hint: Mapped[str] = mapped_column(Text)
    test_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='SET NULL'))
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    test_result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class DownloadReady(Base):
    __tablename__ = 'download_ready'
    __table_args__ = (
        UniqueConstraint('filename'),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    filename: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON)


class DownloadRotation(Base):
    __tablename__ = 'download_rotation'

    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    last_id: Mapped[int] = mapped_column(BigInteger)


class DuplicateBackfill(Base):
    __tablename__ = 'duplicate_backfill'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    phase: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DuplicateCheck(Base):
    __tablename__ = 'duplicate_checks'

    a: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    b: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(BigInteger)
    rects: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    outcome: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
    ssim: Mapped[float | None] = mapped_column(Double)


class DuplicateAlignment(Base):
    __tablename__ = 'duplicate_alignments'
    __table_args__ = (Index('duplicate_alignment_ready', 'retry_at', 'a', 'b',
                            postgresql_where=text('retry_at IS NOT NULL')),)

    a: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    b: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    matrix: Mapped[list[float] | None] = mapped_column(ARRAY(Double))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text('statement_timestamp()'))


class DuplicateRecheck(Base):
    __tablename__ = 'duplicate_rechecks'
    __table_args__ = (Index('duplicate_recheck_ready', 'version', 'retry_at', 'a', 'b'),)

    a: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    b: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DuplicateRecheckProgress(Base):
    __tablename__ = 'duplicate_recheck_progress'

    version: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    completed: Mapped[int] = mapped_column(BigInteger)


class DuplicateDecision(Base):
    __tablename__ = 'duplicate_decisions'

    a: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False)
    b: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id'), primary_key=True, autoincrement=False)
    decision: Mapped[str] = mapped_column(Text)
    score: Mapped[float | None] = mapped_column(Double)


class DuplicateFeature(Base):
    __tablename__ = 'duplicate_features'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(BigInteger)
    rect: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    trimmed_hash: Mapped[str | None] = mapped_column(Text)
    points: Mapped[bytes] = mapped_column(LargeBinary)
    descriptors: Mapped[bytes] = mapped_column(LargeBinary)
    compressed: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))


class DuplicateGroup(Base):
    __tablename__ = 'duplicate_groups'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)


class DuplicateWordList(Base):
    __tablename__ = 'duplicate_word_lists'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    words: Mapped[list[int]] = mapped_column(ARRAY(Integer))


class DuplicateWordFrequency(Base):
    __tablename__ = 'duplicate_word_frequencies'

    word: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    frequency: Mapped[int] = mapped_column(Integer)


class Face(Base):
    __tablename__ = 'faces'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id'))
    box: Mapped[list[float]] = mapped_column(ARRAY(Double))
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)
    model_version: Mapped[str | None] = mapped_column(Text)
    person_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='SET NULL'))
    locked: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    ignored: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    candidates: Mapped[list[dict]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))


class Feedback(Base):
    __tablename__ = 'feedback'
    __table_args__ = (
        CheckConstraint("status IN ('pending','resolved')"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text(NOW))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    face_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('faces.id', ondelete='SET NULL'))
    face_revision: Mapped[int | None] = mapped_column(BigInteger)
    original_name: Mapped[str | None] = mapped_column(Text)
    suggested_person_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='SET NULL'))
    suggested_name: Mapped[str | None] = mapped_column(Text)
    not_face: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))


class FeedbackSubmission(Base):
    __tablename__ = 'feedback_submissions'

    ip_hash: Mapped[str] = mapped_column(Text)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)


class GameBoard(Base):
    __tablename__ = 'game_boards'

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    game: Mapped[str] = mapped_column(Text)
    settings: Mapped[dict] = mapped_column(JSONB)
    filters: Mapped[dict] = mapped_column(JSONB)


class GameMatch(Base):
    __tablename__ = 'game_matches'
    __table_args__ = (
        UniqueConstraint('insertion_order'),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    code: Mapped[str] = mapped_column(Text)
    game: Mapped[str] = mapped_column(Text)
    solo: Mapped[bool] = mapped_column(Boolean)
    phase: Mapped[str] = mapped_column(Text)
    touched: Mapped[float] = mapped_column(Double)
    state: Mapped[dict] = mapped_column(JSONB)
    insertion_order: Mapped[int] = mapped_column(BigInteger, Identity())


class GameRecord(Base):
    __tablename__ = 'game_records'

    board: Mapped[str] = mapped_column(Text, ForeignKey('game_boards.id'), primary_key=True)
    nickname: Mapped[str] = mapped_column(Text, primary_key=True)
    correct: Mapped[int] = mapped_column(BigInteger)
    cells: Mapped[int] = mapped_column(BigInteger)
    deviation: Mapped[float] = mapped_column(Double)
    rounds: Mapped[int] = mapped_column(BigInteger)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GameUpload(Base):
    __tablename__ = 'game_uploads'

    match_id: Mapped[str] = mapped_column(Text, ForeignKey('game_matches.id', ondelete='CASCADE'), primary_key=True)
    player: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    nickname: Mapped[str] = mapped_column(Text)


class Group(Base):
    __tablename__ = 'groups'
    __table_args__ = (
        UniqueConstraint('name'),
        CheckConstraint('length(trim(name))>0'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_ja: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(Text)
    display_order: Mapped[int] = mapped_column(BigInteger, Identity())


class SHA256(TypeDecorator):
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return bytes.fromhex(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return value.hex() if value is not None else None


class Image(Base):
    __tablename__ = 'images'
    __table_args__ = (
        UniqueConstraint('sha256'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    sha256: Mapped[str] = mapped_column(SHA256)
    filename: Mapped[str] = mapped_column(Text, Computed("encode(sha256, 'hex') || '.jpg'", persisted=False))
    width: Mapped[int] = mapped_column(BigInteger)
    height: Mapped[int] = mapped_column(BigInteger)
    phash: Mapped[str | None] = mapped_column(Text)
    group_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('duplicate_groups.id'))
    detection: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    error: Mapped[str | None] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, Computed('trashed_at IS NOT NULL', persisted=False))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text(NOW))
    file_size: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    image_used: Mapped[float | None] = mapped_column(Double)
    image_evicted: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    original_used: Mapped[float | None] = mapped_column(Double)
    original_evicted: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    cache_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    original_failures: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    original_lost: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    display_sha256: Mapped[str | None] = mapped_column(SHA256)
    image_sha256: Mapped[str | None] = mapped_column(SHA256, Computed(
        "CASE WHEN display_mode='original' THEN sha256 ELSE display_sha256 END", persisted=False))
    thumbnail_sha256: Mapped[str | None] = mapped_column(SHA256)
    original_extension: Mapped[str | None] = mapped_column(Text)
    original_filename: Mapped[str | None] = mapped_column(Text, Computed(
        "encode(sha256, 'hex') || original_extension", persisted=False))
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    thumbnail_format: Mapped[str] = mapped_column(Text, server_default=text("'jpeg'"))
    display_mode: Mapped[str] = mapped_column(Text, server_default=text("'legacy'"))


class ImportLocation(Base):
    __tablename__ = 'import_locations'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    path: Mapped[str] = mapped_column(Text, primary_key=True)


class MediaCacheActivity(Base):
    __tablename__ = 'media_cache_activity'

    minute: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    variant: Mapped[str] = mapped_column(Text, primary_key=True)
    hits: Mapped[int] = mapped_column(BigInteger)
    misses: Mapped[int] = mapped_column(BigInteger)
    recoveries: Mapped[int] = mapped_column(BigInteger)


class Monitor(Base):
    __tablename__ = 'monitors'
    __table_args__ = (
        UniqueConstraint('platform', 'username'),
        CheckConstraint('interval_minutes>=5'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    platform: Mapped[str] = mapped_column(Text)
    username: Mapped[str] = mapped_column(Text)
    interval_minutes: Mapped[int] = mapped_column(BigInteger, server_default=text('60'))
    paused: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    progress_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_task_id: Mapped[int | None] = mapped_column(BigInteger)
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    hashtags: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    scope: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    list_title: Mapped[str | None] = mapped_column(Text)


class PendingDeduplication(Base):
    __tablename__ = 'pending_deduplications'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)


class PendingFileDeletion(Base):
    __tablename__ = 'pending_file_deletions'

    path: Mapped[str] = mapped_column(Text, primary_key=True)
    sha256: Mapped[str] = mapped_column(SHA256)


class PendingRestoreCheck(Base):
    __tablename__ = 'pending_restore_checks'

    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)


class Person(Base):
    __tablename__ = 'people'
    __table_args__ = (
        CheckConstraint('length(trim(name))>0'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_ja: Mapped[str | None] = mapped_column(Text)


class PersonGroup(Base):
    __tablename__ = 'person_groups'

    person_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    group_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('groups.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    display_order: Mapped[int] = mapped_column(BigInteger, Identity())


class Post(Base):
    __tablename__ = 'posts'
    __table_args__ = (
        UniqueConstraint('platform', 'post_key'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    platform: Mapped[str] = mapped_column(Text)
    post_key: Mapped[str] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)
    author_name: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    url: Mapped[str | None] = mapped_column(Text)
    post_text: Mapped[str | None] = mapped_column(Text)
    collected_account: Mapped[str | None] = mapped_column(Text)
    coauthors: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    embed_id: Mapped[str | None] = mapped_column(Text)


class PrivateConfig(Base):
    __tablename__ = 'private_config'

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class PublicGroupPerson(Base):
    __tablename__ = 'public_group_people'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    person_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    game_score: Mapped[float | None] = mapped_column(Double)


class PublicGroupPost(Base):
    __tablename__ = 'public_group_posts'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    post_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class PublicGroup(Base):
    __tablename__ = 'public_groups'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    representative: Mapped[int] = mapped_column(BigInteger)
    has_face: Mapped[bool] = mapped_column(Boolean)
    first_post: Mapped[int] = mapped_column(BigInteger)
    stamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PublisherAvatar(Base):
    __tablename__ = 'publisher_avatars'

    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text, primary_key=True)
    digest: Mapped[str | None] = mapped_column(Text)
    image: Mapped[bytes | None] = mapped_column(LargeBinary)
    next_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))


class PublisherRule(Base):
    __tablename__ = 'publisher_rules'
    __table_args__ = (
        CheckConstraint('username=lower(username)'),
    )

    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text, primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    blocked: Mapped[list[str]] = mapped_column(JSON)


class ReferenceImage(Base):
    __tablename__ = 'reference_images'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    person_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='CASCADE'))
    image_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('images.id'))
    face_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('faces.id'))
    filename: Mapped[str | None] = mapped_column(Text)
    box: Mapped[list[float] | None] = mapped_column(ARRAY(Double))
    embedding: Mapped[bytes] = mapped_column(LargeBinary)
    model_version: Mapped[str] = mapped_column(Text)


class RestoreBatch(Base):
    __tablename__ = 'restore_batches'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    last_id: Mapped[int] = mapped_column(BigInteger)
    legacy_task: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('tasks.id'))


class RestorePending(Base):
    __tablename__ = 'restore_pending'

    batch_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('restore_batches.id'), primary_key=True, autoincrement=False)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)


class RestoreSource(Base):
    __tablename__ = 'restore_sources'
    __table_args__ = (
        UniqueConstraint('batch_id', 'source'),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tasks.id'), primary_key=True, autoincrement=False)
    batch_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('restore_batches.id'))
    source: Mapped[str] = mapped_column(Text)


class ReviewAttachment(Base):
    __tablename__ = 'review_attachments'

    digest: Mapped[str] = mapped_column(Text, primary_key=True)
    jpeg: Mapped[bytes] = mapped_column(LargeBinary)
    width: Mapped[int] = mapped_column(BigInteger)
    height: Mapped[int] = mapped_column(BigInteger)


class ReviewBatch(Base):
    __tablename__ = 'review_batches'

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str] = mapped_column(Text)
    total: Mapped[int] = mapped_column(BigInteger)
    done: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class ReviewDetection(Base):
    __tablename__ = 'review_detections'
    __table_args__ = (
        UniqueConstraint('attachment', 'model', 'threshold'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    attachment: Mapped[str] = mapped_column(Text, ForeignKey('review_attachments.digest'))
    model: Mapped[str] = mapped_column(Text)
    threshold: Mapped[float | None] = mapped_column(Double)
    detections: Mapped[list] = mapped_column(JSON)


class ReviewFaceIdentity(Base):
    __tablename__ = 'review_face_identity'

    face_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('faces.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    token: Mapped[str] = mapped_column(Text, server_default=text("replace(gen_random_uuid()::text,'-','')"))


class ReviewGroupPerson(Base):
    __tablename__ = 'review_group_people'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    person_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class ReviewGroupPost(Base):
    __tablename__ = 'review_group_posts'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    post_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class ReviewGroupRoster(Base):
    __tablename__ = 'review_group_roster'

    batch: Mapped[str] = mapped_column(Text, ForeignKey('review_batches.id'), primary_key=True)
    exported_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    group_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('groups.id', ondelete='SET NULL'))
    name: Mapped[str] = mapped_column(Text)
    name_ja: Mapped[str | None] = mapped_column(Text)


class ReviewGroup(Base):
    __tablename__ = 'review_groups'

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    representative: Mapped[int] = mapped_column(BigInteger)
    review: Mapped[bool] = mapped_column(Boolean)
    unknown: Mapped[bool] = mapped_column(Boolean)
    no_faces: Mapped[bool] = mapped_column(Boolean)
    failed: Mapped[bool] = mapped_column(Boolean)
    pending: Mapped[bool] = mapped_column(Boolean)
    incomplete: Mapped[bool] = mapped_column(Boolean)
    feedback: Mapped[bool] = mapped_column(Boolean)
    repeated_person: Mapped[bool] = mapped_column(Boolean)
    min_game_score: Mapped[float | None] = mapped_column(Double)


class ReviewHistory(Base):
    __tablename__ = 'review_history'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    face_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('faces.id'))
    before_json: Mapped[dict] = mapped_column(JSONB)
    after_revision: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text(NOW))


class ReviewImport(Base):
    __tablename__ = 'review_imports'

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text)
    extension: Mapped[str] = mapped_column(Text)
    upload: Mapped[bytes | None] = mapped_column(LargeBinary)
    added: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    recorded: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    duplicates: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    error: Mapped[str | None] = mapped_column(Text)
    insertion_order: Mapped[int] = mapped_column(BigInteger, Identity())


class ReviewResultKey(Base):
    __tablename__ = 'review_result_keys'

    batch: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    content: Mapped[str] = mapped_column(Text)
    suggestion: Mapped[int] = mapped_column(BigInteger, ForeignKey('review_suggestions.id'))


class ReviewRoster(Base):
    __tablename__ = 'review_roster'

    batch: Mapped[str] = mapped_column(Text, ForeignKey('review_batches.id'), primary_key=True)
    exported_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    person_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='SET NULL'))


class ReviewSnapshot(Base):
    __tablename__ = 'review_snapshots'

    batch: Mapped[str] = mapped_column(Text, ForeignKey('review_batches.id'), primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    snapshot: Mapped[dict] = mapped_column(JSONB)


class ReviewSuggestion(Base):
    __tablename__ = 'review_suggestions'
    __table_args__ = (
        ForeignKeyConstraint(('batch', 'image_id'), ('review_snapshots.batch', 'review_snapshots.image_id')),
        UniqueConstraint('batch', 'fingerprint'),
        UniqueConstraint('batch', 'key'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    batch: Mapped[str] = mapped_column(Text)
    key: Mapped[str] = mapped_column(Text)
    image_id: Mapped[int] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(Text)
    attachment: Mapped[str | None] = mapped_column(Text, ForeignKey('review_attachments.digest'))
    detection_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('review_detections.id'))
    chosen_face: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    created_person: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('people.id', ondelete='SET NULL'))


class Session(Base):
    __tablename__ = 'sessions'

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Setting(Base):
    __tablename__ = 'settings'

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Source(Base):
    __tablename__ = 'sources'
    __table_args__ = (
        UniqueConstraint('post_id', 'media_key'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    image_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('images.id'))
    post_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('posts.id'))
    media_key: Mapped[str] = mapped_column(Text)


class RecognitionClaim(Base):
    __tablename__ = 'recognition_claims'
    digest: Mapped[str] = mapped_column(Text, primary_key=True)
    network: Mapped[str] = mapped_column(Text)
    task_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('tasks.id', ondelete='CASCADE'), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text(NOW))
    lease: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Task(Base):
    __tablename__ = 'tasks'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    image_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('images.id'))
    payload: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))
    stage: Mapped[str] = mapped_column(Text, server_default=text("'等待处理'"))
    target_version: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    processed_version: Mapped[int] = mapped_column(BigInteger, server_default=text('-1'))
    done: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    total: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    speed: Mapped[float] = mapped_column(Double, server_default=text('0'))
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, server_default=text('false'))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text(NOW))
    retry_info: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    download_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rounds: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    queue_rank_at: Mapped[int | None] = mapped_column(BigInteger)
    subtype: Mapped[str | None] = mapped_column(Text, Computed(TASK_SUBTYPE, persisted=True))
    tier: Mapped[str | None] = mapped_column(Text)
    stalled_rounds: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    round_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    runtime_seconds: Mapped[int | None] = mapped_column(BigInteger)
    result: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    download_platform: Mapped[str | None] = mapped_column(Text, Computed(DOWNLOAD_PLATFORM, persisted=True))


Index('active_avatar', Task.payload, unique=True, postgresql_where=text("kind='avatar' AND status IN ('queued','running')"), _table=Task.__table__)
Index('avatar_digest', PublisherAvatar.digest, _table=PublisherAvatar.__table__)
Index('decision_pairs', DuplicateDecision.decision, DuplicateDecision.a, DuplicateDecision.b, DuplicateDecision.score, _table=DuplicateDecision.__table__)
Index('decision_right_image', DuplicateDecision.b, DuplicateDecision.a, _table=DuplicateDecision.__table__)
Index('duplicate_checks_right', DuplicateCheck.b, DuplicateCheck.a, _table=DuplicateCheck.__table__)
Index('duplicate_phash_0', text("substr(right('0000000000000000'||phash,16),1,4)"), postgresql_where=text('phash IS NOT NULL'), _table=Image.__table__)
Index('duplicate_phash_1', text("substr(right('0000000000000000'||phash,16),5,4)"), postgresql_where=text('phash IS NOT NULL'), _table=Image.__table__)
Index('duplicate_phash_2', text("substr(right('0000000000000000'||phash,16),9,4)"), postgresql_where=text('phash IS NOT NULL'), _table=Image.__table__)
Index('duplicate_phash_3', text("substr(right('0000000000000000'||phash,16),13,4)"), postgresql_where=text('phash IS NOT NULL'), _table=Image.__table__)
Index('duplicate_trimmed_hash_0', text("substr(right('0000000000000000'||trimmed_hash,16),1,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=DuplicateFeature.__table__)
Index('duplicate_trimmed_hash_1', text("substr(right('0000000000000000'||trimmed_hash,16),5,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=DuplicateFeature.__table__)
Index('duplicate_trimmed_hash_2', text("substr(right('0000000000000000'||trimmed_hash,16),9,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=DuplicateFeature.__table__)
Index('duplicate_trimmed_hash_3', text("substr(right('0000000000000000'||trimmed_hash,16),13,4)"), postgresql_where=text('trimmed_hash IS NOT NULL'), _table=DuplicateFeature.__table__)
Index('duplicate_uncompacted', DuplicateFeature.image_id, postgresql_where=text('compressed=false'), _table=DuplicateFeature.__table__)
Index('duplicate_work_order', DuplicateBackfill.phase, DuplicateBackfill.retry_at, DuplicateBackfill.image_id, _table=DuplicateBackfill.__table__)
Index('face_image', Face.image_id, _table=Face.__table__)
Index('feedback_image_status', Feedback.image_id, Feedback.status, Feedback.id, _table=Feedback.__table__)
Index('feedback_submission_ip', FeedbackSubmission.ip_hash, FeedbackSubmission.submitted_at, _table=FeedbackSubmission.__table__)
Index('feedback_submission_time', FeedbackSubmission.submitted_at, _table=FeedbackSubmission.__table__)
Index('game_board_scope', GameBoard.game, GameBoard.filters, _table=GameBoard.__table__)
Index('game_match_activity', text('touched DESC'), _table=GameMatch.__table__)
Index('game_room_current', GameMatch.code, _table=GameMatch.__table__)
Index('image_group', Image.group_id, _table=Image.__table__)
Index('image_display_sha256', Image.display_sha256, postgresql_where=text('display_sha256 IS NOT NULL'), _table=Image.__table__)
Index('image_jpeg_thumbnail', Image.id, postgresql_where=text("thumbnail_format='jpeg'"), _table=Image.__table__)
Index('image_pending_backfill', Image.id, postgresql_where=text("""trashed_at IS NULL AND
    ((display_mode <> 'original' AND display_sha256 IS NULL) OR thumbnail_sha256 IS NULL
     OR original_extension IS NULL)"""), _table=Image.__table__)
Index('image_public_group', Image.group_id, text('file_size DESC'), Image.id, postgresql_where=text("trashed_at IS NULL AND detection='done'"), _table=Image.__table__)
Index('image_review_group', Image.group_id, text('file_size DESC'), Image.id, postgresql_where=text('trashed_at IS NULL'), _table=Image.__table__)
Index('image_thumbnail_sha256', Image.thumbnail_sha256, _table=Image.__table__)
Index('image_trash', Image.trashed_at, Image.id, postgresql_where=text('trashed_at IS NOT NULL'), _table=Image.__table__)
Index('legacy_display', Image.id, postgresql_where=text("display_mode='legacy' AND trashed_at IS NULL"), _table=Image.__table__)
Index('one_active_monitor', text("((payload->>'monitor_id')::bigint)"), unique=True, postgresql_where=text("kind='monitor' AND status IN ('queued','running') AND NOT cancel_requested"), _table=Task.__table__)
Index('one_active_rematch', Task.image_id, unique=True, postgresql_where=text("kind='rematch' AND status IN ('queued','running')"), _table=Task.__table__)
Index('one_active_restore', Task.image_id, unique=True, postgresql_where=text("kind='restore' AND status IN ('queued','running')"), _table=Task.__table__)
Index('post_account', Post.platform, text('lower(author)'), _table=Post.__table__)
Index('post_date', Post.published_at, Post.id, _table=Post.__table__)
Index('post_embed', Post.platform, Post.embed_id, Post.id, postgresql_where=text('embed_id IS NOT NULL'), _table=Post.__table__)
Index('post_publisher', Post.platform, text('lower(author)'), Post.author_name, postgresql_where=text("author IS NOT NULL AND TRIM(author) <> ''"), _table=Post.__table__)
Index('public_face_date', PublicGroup.stamp, PublicGroup.group_id, postgresql_where=PublicGroup.has_face, _table=PublicGroup.__table__)
Index('public_game_people', PublicGroupPerson.person_id, PublicGroupPerson.game_score, PublicGroupPerson.group_id, postgresql_where=text('game_score IS NOT NULL'), _table=PublicGroupPerson.__table__)
Index('public_group_date', PublicGroup.stamp, PublicGroup.group_id, _table=PublicGroup.__table__)
Index('public_group_people_reverse', PublicGroupPerson.person_id, PublicGroupPerson.group_id, _table=PublicGroupPerson.__table__)
Index('public_group_posts_reverse', PublicGroupPost.post_id, PublicGroupPost.group_id, _table=PublicGroupPost.__table__)
Index('publisher_date', Post.platform, text('lower(author)'), Post.published_at, Post.id, _table=Post.__table__)
Index('restore_pending_image', RestorePending.batch_id, RestorePending.image_id, _table=RestorePending.__table__)
Index('review_game_score', ReviewGroup.min_game_score, postgresql_where=text('min_game_score IS NOT NULL'), _table=ReviewGroup.__table__)
Index('review_group_failed', ReviewGroup.group_id, postgresql_where=ReviewGroup.failed, _table=ReviewGroup.__table__)
Index('review_group_feedback', ReviewGroup.group_id, postgresql_where=ReviewGroup.feedback, _table=ReviewGroup.__table__)
Index('review_group_incomplete', ReviewGroup.group_id, postgresql_where=ReviewGroup.incomplete, _table=ReviewGroup.__table__)
Index('review_group_no_faces', ReviewGroup.group_id, postgresql_where=ReviewGroup.no_faces, _table=ReviewGroup.__table__)
Index('review_group_pending', ReviewGroup.group_id, postgresql_where=ReviewGroup.pending, _table=ReviewGroup.__table__)
Index('review_group_people_reverse', ReviewGroupPerson.person_id, ReviewGroupPerson.group_id, _table=ReviewGroupPerson.__table__)
Index('review_group_posts_reverse', ReviewGroupPost.post_id, ReviewGroupPost.group_id, _table=ReviewGroupPost.__table__)
Index('review_group_repeated_person', ReviewGroup.group_id, postgresql_where=ReviewGroup.repeated_person, _table=ReviewGroup.__table__)
Index('review_group_review', ReviewGroup.group_id, postgresql_where=ReviewGroup.review, _table=ReviewGroup.__table__)
Index('review_group_unknown', ReviewGroup.group_id, postgresql_where=ReviewGroup.unknown, _table=ReviewGroup.__table__)
Index('review_outcomes', ReviewSuggestion.status, ReviewSuggestion.batch, ReviewSuggestion.image_id, postgresql_where=text("payload->>'kind'='review_outcome'"), _table=ReviewSuggestion.__table__)
Index('review_person_keys', ReviewSuggestion.batch, text("(payload->>'person_id')"), unique=True, postgresql_where=text("payload->>'kind'='create_person'"), _table=ReviewSuggestion.__table__)
Index('review_queue_page', ReviewSuggestion.image_id, ReviewSuggestion.id, postgresql_where=text("status IN ('pending','recorded')"), _table=ReviewSuggestion.__table__)
Index('review_suggestions_page', ReviewSuggestion.status, ReviewSuggestion.image_id, ReviewSuggestion.id, _table=ReviewSuggestion.__table__)
Index('source_image', Source.image_id, _table=Source.__table__)
Index('source_image_post', Source.image_id, Source.post_id, _table=Source.__table__)
Index('source_post_image', Source.post_id, Source.image_id, _table=Source.__table__)
Index('task_active_queue_tail', Task.queue_rank_at, postgresql_where=text("status IN ('queued','running')"), _table=Task.__table__)
queue_priority = text("""(
CASE tier
    WHEN 'avatar' THEN 0
    WHEN 'single' THEN 1
    WHEN 'scheduled' THEN 2
    WHEN 'bulk' THEN 3
    WHEN 'maintenance' THEN 4
    ELSE NULL
END)""")
Index('task_compute_queue', queue_priority, text("(kind='rematch') DESC"), Task.id, postgresql_where=text("status='queued' AND kind IN ('detect','rematch')"), _table=Task.__table__)
Index('public_recognition_queue', Task.id, postgresql_where=text("kind='recognition' AND status='queued'"), _table=Task.__table__)
Index('task_image_queue', Task.image_id, Task.id, postgresql_where=text("status IN ('queued','running')"), _table=Task.__table__)
Index('task_image_status', Task.image_id, Task.status, Task.kind, Task.id, _table=Task.__table__)
Index('task_io_queue', queue_priority, Task.queue_rank_at, Task.id, postgresql_where=text("status='queued' AND NOT (kind IN ('detect','rematch'))"), _table=Task.__table__)
Index('task_single_redetect', Task.image_id, Task.id, postgresql_where=text("status='queued' AND kind='detect' AND tier='single' AND subtype='highres'"), _table=Task.__table__)

Index('duplicate_visual_words', DuplicateWordList.words, postgresql_using='gin')


DEFAULT_SETTINGS = {
    'reference_version': '0', 'threshold': '0.5', 'publisher_threshold': '0.45', 'margin': '0.1', 'phash_distance': '4',
    'aspect_tolerance': '0.01', 'ssim_threshold': '0.98', 'site_title': 'Gallery Faces',
    'agent_review_rules': '', 'detection_threshold': '0.5', 'face_game_threshold': '0.3',
    **{f'og_{field}{locale}': '' for field in ('title', 'description', 'image', 'url') for locale in ('', '_ja')},
}
