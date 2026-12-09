import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

import sqlalchemy as sa

from . import schema as model
from . import db as storage
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import aliased


Platform = Literal['x', 'instagram']
Source = Literal['all', 'retweets', 'quoted', 'tagged', 'reposts']
View = Literal['posts', 'rules']


class BlockRule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    blocked: list[Source]


class PurgeRequest(BlockRule):
    scope_token: str


class PublisherSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    usernames: list[str] = Field(min_length=1, max_length=100)


class BatchRule(PublisherSelection, BlockRule):
    pass


class BatchPurge(PublisherSelection):
    scope_token: str
    blocked: list[Source] | None = None


class PurgeResult(BaseModel):
    posts: int
    cleanup_pending: int


class Publisher(BlockRule):
    username: str
    label: str
    posts: int
    linked: bool


class PublisherPage(BaseModel):
    items: list[Publisher]
    posts_count: int
    rules_count: int
    page: int
    page_size: int


class Reference(BaseModel):
    image_id: int
    reference_id: int
    person: str


class PurgePreview(BlockRule):
    posts: int
    exclusive: int
    shared: int
    references: list[Reference]
    scope_token: str


def visible_publishers(platform, search):
    post = model.Post
    rule = model.PublisherRule
    account = sa.func.lower(post.author)
    latest = sa.func.coalesce(sa.func.max(post.id).filter(sa.func.trim(post.author_name) != ''), sa.func.max(post.id))
    counts = (sa.select(account.label('account'), sa.func.count().label('posts'), latest.label('latest'))
              .where(post.platform == platform, post.author.is_not(None), sa.func.trim(post.author) != '').group_by(account).cte('counts'))
    known = (sa.select(post.author.label('username'), sa.func.coalesce(sa.func.nullif(sa.func.trim(post.author_name), ''), post.author).label('label'),
                       counts.c.posts, rule.blocked).select_from(counts).join(post, post.id == counts.c.latest)
             .outerjoin(rule, sa.and_(rule.platform == platform, rule.username == counts.c.account)))
    rules_only = sa.select(rule.username, rule.label, sa.literal(0), rule.blocked).where(
        rule.platform == platform, ~sa.select(counts.c.account).where(counts.c.account == rule.username).exists())
    publishers = known.union_all(rules_only).subquery()
    linked = sa.select(model.Account.id).where(model.Account.platform == platform,
                                               sa.func.lower(model.Account.username) == sa.func.lower(publishers.c.username)).exists()
    query = sa.select(publishers, linked.label('linked')).where(sa.or_(~linked, publishers.c.blocked.is_not(None)))
    if search:
        query = query.where(sa.or_(sa.func.strpos(sa.func.lower(publishers.c.username), sa.func.lower(search)) > 0,
                                   sa.func.strpos(sa.func.lower(publishers.c.label), sa.func.lower(search)) > 0))
    return query.subquery('visible')


def temporary_table(name, *columns):
    return sa.Table(name, sa.MetaData(), *columns, prefixes=['TEMPORARY'], postgresql_on_commit='DROP')


target_posts = temporary_table('target_posts', sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=False), sa.Column('post_key', sa.Text))
target_images = temporary_table('target_images', sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=False), sa.Column('exclusive', sa.Boolean))
affected_snapshots = temporary_table('affected_snapshots', sa.Column('batch', sa.Text), sa.Column('image_id', sa.BigInteger))
target_suggestions = temporary_table('target_suggestions', sa.Column('id', sa.BigInteger), sa.Column('attachment', sa.Text))
exclusive_images = sa.select(target_images.c.id).where(target_images.c.exclusive)
purged_posts = sa.select(target_posts.c.id)
purged_keys = sa.select(target_posts.c.post_key)


def account(db, platform, username):
    row = db.execute(
        sa.select(
            model.Post.author.label('username'),
            sa.func.coalesce(sa.func.nullif(sa.func.trim(model.Post.author_name), ''), model.Post.author).label('label'),
        )
        .where(
            model.Post.platform == platform,
            sa.func.lower(model.Post.author) == sa.func.lower(username),
            sa.func.trim(model.Post.author) != '',
        )
        .order_by(sa.func.nullif(sa.func.trim(model.Post.author_name), '').is_not(None).desc(), model.Post.id.desc())
        .limit(1)
    ).fetchone()
    rule = db.execute(sa.select(model.PublisherRule).where(model.PublisherRule.platform == platform, model.PublisherRule.username == username)).fetchone()
    if not row and not rule:
        raise HTTPException(404, '发布者不存在，请刷新列表')
    linked = db.execute(
        sa.select(sa.literal(1))
        .select_from(model.Account)
        .where(model.Account.platform == platform, sa.func.lower(model.Account.username) == sa.func.lower(username))
        .limit(1)
    ).fetchone()
    return row or rule, rule['blocked'] if rule else [], bool(linked)


def save_rule(db, platform, row, blocked):
    choices = ('retweets', 'quoted') if platform == 'x' else ('tagged', 'reposts')
    if blocked != ['all'] and (set(blocked).difference(choices) or len(set(blocked)) != len(blocked)):
        raise HTTPException(422, '请选择当前平台的来源；全部来源不能与其他来源同时选择')
    if blocked:
        rule = insert(model.PublisherRule).values(platform=platform, username=row['username'].lower(), label=row['label'],
                                                  blocked=[key for key in ('all', *choices) if key in blocked])
        db.execute(rule.on_conflict_do_update(index_elements=[model.PublisherRule.platform, model.PublisherRule.username],
                                              set_=dict(label=rule.excluded.label, blocked=rule.excluded.blocked)))
    else:
        db.execute(sa.delete(model.PublisherRule).where(model.PublisherRule.platform == platform, model.PublisherRule.username == row['username'].lower()))


def scope(db, platform, usernames):
    rows = []
    rules = {}
    target_posts.create(db.connection)
    for username in sorted({name.lower() for name in usernames}):
        row, blocked, linked = account(db, platform, username)
        if linked:
            raise HTTPException(409, f'@{username} 已关联人物，不能删除帖子')
        matches = sa.select(model.Post.id, model.Post.post_key).where(model.Post.platform == platform, sa.func.lower(model.Post.author) == username)
        inserted = db.connection.execute(target_posts.insert().from_select(['id', 'post_key'], matches).execution_options(preserve_rowcount=True))
        if inserted.rowcount == 0:
            raise HTTPException(409, f'@{username} 已没有帖子')
        rows.append(row)
        rules[username] = blocked
    posts = db.connection.scalar(sa.select(sa.func.count()).select_from(target_posts))
    target_images.create(db.connection)
    other = aliased(model.Source)
    shared_source = sa.select(other.id).where(other.image_id == model.Source.image_id, other.post_id.not_in(purged_posts))
    matches = sa.select(model.Source.image_id, ~shared_source.exists()).where(model.Source.post_id.in_(purged_posts)).distinct()
    db.execute(target_images.insert().from_select(['id', 'exclusive'], matches))
    exclusive, shared = db.execute(sa.select(sa.func.count().filter(target_images.c.exclusive), sa.func.count().filter(~target_images.c.exclusive))).fetchone()
    reference = model.ReferenceImage
    image = sa.func.coalesce(reference.image_id, model.Face.image_id).label('image_id')
    references = [dict(row) for row in db.execute(sa.select(image, reference.id.label('reference_id'), model.Person.name.label('person'))
                  .select_from(reference).join(model.Person, model.Person.id == reference.person_id)
                  .outerjoin(model.Face, model.Face.id == reference.face_id).where(image.in_(exclusive_images)).order_by(image, reference.id))]
    digest = hashlib.sha256(json.dumps([platform, rules, references]).encode())
    for query in (sa.select(target_posts).order_by(target_posts.c.id), sa.select(target_images).order_by(target_images.c.id),
                  sa.select(model.Source.id, model.Source.image_id, model.Source.post_id, model.Source.media_key)
                  .where(model.Source.post_id.in_(purged_posts)).order_by(model.Source.id)):
        for record in db.execute(query):
            digest.update(json.dumps(list(record)).encode())
    common = next(iter(rules.values()))
    return rows, PurgePreview(posts=posts, exclusive=exclusive, shared=shared, blocked=common if all(rule == common for rule in rules.values()) else [],
                             references=references, scope_token=digest.hexdigest())


def clean_reviews(db, platform, images):
    snapshot = model.ReviewSnapshot
    suggestion = model.ReviewSuggestion
    sources = sa.func.jsonb_array_elements(snapshot.snapshot['sources']).table_valued(sa.column('value', JSONB))
    members = sa.func.jsonb_array_elements_text(snapshot.snapshot['member_ids']).column_valued('member')
    affected = sa.or_(sa.select(sources.c.value).where(sources.c.value['platform'].as_string() == platform,
                      sources.c.value['post_key'].as_string().in_(purged_keys)).exists(),
                      sa.select(members).where(sa.cast(members, sa.BigInteger).in_(exclusive_images)).exists())
    affected_snapshots.create(db.connection)
    db.execute(affected_snapshots.insert().from_select(['batch', 'image_id'], sa.select(snapshot.batch, snapshot.image_id).where(affected)))
    batches = model.ReviewBatch.id.in_(sa.select(affected_snapshots.c.batch))
    if db.connection.scalar(sa.select(model.ReviewBatch.id).where(batches, model.ReviewBatch.status == 'building').limit(1)):
        raise HTTPException(409, '相关审核包正在生成，请等待完成后重试')
    db.execute(sa.update(model.ReviewBatch).where(batches, model.ReviewBatch.status == 'ready').values(expires=sa.func.statement_timestamp()))
    snapshots = sa.select(affected_snapshots)
    corrections = sa.and_(sa.tuple_(suggestion.batch, suggestion.image_id).in_(snapshots), suggestion.payload['kind'].as_string() == 'correct_source',
                          suggestion.payload['post_id'].as_integer().in_(purged_posts))
    target_suggestions.create(db.connection)
    db.execute(target_suggestions.insert().from_select(['id', 'attachment'], sa.select(suggestion.id, suggestion.attachment).where(
        sa.or_(suggestion.image_id.in_(exclusive_images), corrections))))
    suggestions = sa.select(target_suggestions.c.id)
    db.execute(sa.delete(model.ReviewResultKey).where(model.ReviewResultKey.suggestion.in_(suggestions)))
    db.execute(sa.delete(suggestion).where(suggestion.id.in_(suggestions)))
    db.execute(sa.delete(snapshot).where(snapshot.image_id.in_(exclusive_images)))
    attachments = sa.select(target_suggestions.c.attachment).where(target_suggestions.c.attachment.is_not(None))
    db.execute(sa.delete(model.ReviewDetection).where(model.ReviewDetection.attachment.in_(attachments),
               model.ReviewDetection.id.not_in(sa.select(suggestion.detection_id).where(suggestion.detection_id.is_not(None)))))
    db.execute(sa.delete(model.ReviewAttachment).where(model.ReviewAttachment.digest.in_(attachments),
               model.ReviewAttachment.digest.not_in(sa.select(suggestion.attachment).where(suggestion.attachment.is_not(None))),
               model.ReviewAttachment.digest.not_in(sa.select(model.ReviewDetection.attachment))))
    removed = {image['id'] for image in images}
    keys = set(db.connection.scalars(purged_keys))
    for batch, image_id, raw in db.execute(sa.select(snapshot.batch, snapshot.image_id, snapshot.snapshot)
                                           .where(sa.tuple_(snapshot.batch, snapshot.image_id).in_(snapshots))):
        snapshot = raw
        snapshot['sources'] = [source for source in snapshot['sources']
                               if source['platform'] != platform or source['post_key'] not in keys]
        for field in ('member_ids', 'incomplete_image_ids'):
            snapshot[field] = [identifier for identifier in snapshot[field] if identifier not in removed]
        snapshot['members'] = [member for member in snapshot['members'] if member['id'] not in removed]
        snapshot['pending_feedback'] = [entry for entry in snapshot['pending_feedback'] if entry['image_id'] not in removed]
        db.execute(sa.update(model.ReviewSnapshot).values(snapshot=snapshot).where(model.ReviewSnapshot.batch == batch, model.ReviewSnapshot.image_id == image_id))


def purge(db, platform):
    faces = sa.select(model.Face.id).where(model.Face.image_id.in_(exclusive_images))
    running = sa.select(model.Task.id).where(model.Task.status == 'running', sa.or_(model.Task.kind.in_(['download', 'monitor', 'import']),
                                                                                   model.Task.image_id.in_(exclusive_images)))
    if db.connection.scalar(running.limit(1)) is not None:
        raise HTTPException(409, '下载、导入或相关图片任务正在运行，请等待完成后重试')
    images = db.execute(sa.select(model.Image).where(model.Image.id.in_(exclusive_images))).fetchall()
    clean_reviews(db, platform, images)
    if images:
        originals = {row['sha256']: [] for row in images}
        for path in (storage.DATA / 'originals').iterdir():
            if path.stem in originals:
                originals[path.stem].append(path)
        for row in images:
            storage.queue_image_cleanup(db, row, originals[row['sha256']], thumbnail=True)
    for table in (model.DirectoryItem, model.Task):
        db.execute(sa.delete(table).where(table.image_id.in_(exclusive_images)))
    item, error = model.DownloadItem, model.DownloadItemError
    db.execute(sa.delete(item).where(sa.or_(item.image_id.in_(exclusive_images), sa.and_(item.platform == platform, item.post_key.in_(purged_keys)))))
    db.execute(sa.delete(error).where(error.platform == platform, error.post_key.in_(purged_keys)))
    db.execute(sa.delete(model.ReviewHistory).where(model.ReviewHistory.face_id.in_(faces)))
    db.execute(sa.delete(model.DuplicateDecision).where(sa.or_(model.DuplicateDecision.a.in_(exclusive_images), model.DuplicateDecision.b.in_(exclusive_images))))
    db.execute(sa.delete(model.Face).where(model.Face.image_id.in_(exclusive_images)))
    db.execute(sa.delete(model.Source).where(model.Source.post_id.in_(purged_posts)))
    db.execute(sa.delete(model.Post).where(model.Post.id.in_(purged_posts)))
    db.execute(sa.delete(model.Image).where(model.Image.id.in_(exclusive_images)))
    db.execute(
        sa.delete(model.DailyPick).where(
            model.DailyPick.group_id.in_(sa.select(model.DirtyGroup.group_id)),
            sa.not_(
                sa.select(sa.literal(1))
                .select_from(model.Image)
                .where(model.Image.group_id == model.DailyPick.group_id)
                .exists()
            ),
        )
    )
    db.execute(
        sa.delete(model.DuplicateGroup).where(
            model.DuplicateGroup.id.in_(sa.select(model.DirtyGroup.group_id)),
            sa.not_(
                sa.select(sa.literal(1))
                .select_from(model.Image)
                .where(model.Image.group_id == model.DuplicateGroup.id)
                .exists()
            ),
        )
    )


def install(app, admin):
    router = APIRouter(prefix='/api/v1/admin/publishers', dependencies=[Depends(admin)])

    @router.get('', response_model=PublisherPage)
    def list_publishers(platform: Platform, view: View = 'posts', search: str = '', page: int = Query(1, ge=1),
                        page_size: int = Query(30, ge=1, le=100)):
        visible = visible_publishers(platform, search.strip().removeprefix('@'))
        with storage.connect(snapshot=True) as db:
            posts, rules = db.execute(sa.select(sa.func.count().filter(visible.c.posts > 0), sa.func.count().filter(visible.c.posts == 0))).fetchone()
            total = posts if view == 'posts' else rules
            page = min(page, max(1, (total + page_size - 1) // page_size))
            rows = db.execute(sa.select(visible).where(visible.c.posts > 0 if view == 'posts' else visible.c.posts == 0)
                              .order_by(visible.c.posts.desc(), sa.func.lower(visible.c.label), sa.func.lower(visible.c.username))
                              .limit(page_size).offset((page - 1) * page_size))
            return PublisherPage(items=[Publisher(**dict(row) | {'blocked': row['blocked'] or []}) for row in rows],
                                 posts_count=posts, rules_count=rules, page=page, page_size=page_size)

    def update_rules(platform, usernames, blocked):
        with storage.connect(True) as db:
            for username in sorted({name.lower() for name in usernames}):
                row, previous, linked = account(db, platform, username)
                if linked and not previous:
                    raise HTTPException(409, f'@{username} 已关联人物，请刷新列表')
                save_rule(db, platform, row, blocked)
        return BlockRule(blocked=blocked)

    @router.put('/{platform}/batch-rule', response_model=BlockRule)
    def batch_rule(platform: Platform, body: BatchRule):
        return update_rules(platform, body.usernames, body.blocked)

    @router.put('/{platform}/{username}/rule', response_model=BlockRule)
    def update_rule(platform: Platform, username: str, body: BlockRule):
        return update_rules(platform, [username], body.blocked)

    @router.post('/{platform}/batch-purge-preview', response_model=PurgePreview)
    def batch_preview(platform: Platform, body: PublisherSelection):
        with storage.connect(snapshot=True) as db:
            return scope(db, platform, body.usernames)[1]

    @router.get('/{platform}/{username}/purge-preview', response_model=PurgePreview)
    def purge_preview(platform: Platform, username: str):
        return batch_preview(platform, PublisherSelection(usernames=[username]))

    @router.post('/{platform}/batch-purge', response_model=PurgeResult)
    def batch_purge(platform: Platform, body: BatchPurge):
        with storage.connect(True) as db:
            rows, preview = scope(db, platform, body.usernames)
            if preview.scope_token != body.scope_token:
                raise HTTPException(409, '删除范围或规则已变化，请重新预览')
            if preview.references:
                raise HTTPException(409, '独占图片用作人物参考，请先移除对应参考')
            if body.blocked is not None:
                for row in rows:
                    save_rule(db, platform, row, body.blocked)
            purge(db, platform)
        return {'posts': preview.posts, 'cleanup_pending': storage.cleanup_deleted_files()}

    @router.post('/{platform}/{username}/purge', response_model=PurgeResult)
    def purge_posts(platform: Platform, username: str, body: PurgeRequest):
        return batch_purge(platform, BatchPurge(usernames=[username], **body.model_dump()))

    app.include_router(router)
