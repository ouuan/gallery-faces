"""Index-backed gallery, post and activity queries."""

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import aliased

from .schema import Account, Post, PublicGroup, PublicGroupPerson, PublicGroupPost


SPARSE_LIMIT = 512
POST_PLATFORMS = ('x', 'instagram')


@dataclass(frozen=True)
class SourceFilter:
    publishers: list[tuple[str, str]]
    start: datetime | None
    end: datetime | None

    def __bool__(self):
        return bool(self.publishers or self.start or self.end)

    def conditions(self, post=Post):
        if self.start:
            yield post.published_at >= self.start
        if self.end:
            yield post.published_at < self.end
        accounts = [(platform, author.lower()) for platform, author in self.publishers if platform != 'person']
        people = [int(author) for platform, author in self.publishers if platform == 'person']
        identity = sa.tuple_(post.platform, sa.func.lower(post.author))
        matches = []
        if accounts:
            matches.append(identity.in_(accounts))
        if people:
            matches.append(identity.in_(sa.select(Account.platform, sa.func.lower(Account.username)).where(Account.person_id.in_(people))))
        if matches:
            yield sa.or_(*matches)


def canonical_people_match(count, match):
    if count == 0:
        return 'any'
    if count == 1:
        return {'all': 'any', 'exact': 'subset'}.get(match, match)
    return match


def matching_groups(member, people, match, *, group_id=None):
    base = sa.select(member.group_id)
    if group_id is None and match in ('all', 'exact') and 1 < len(people) <= 8:
        chosen = sa.intersect(*(base.where(member.person_id == person) for person in people))
    else:
        chosen = base.where(member.person_id.in_(people))
        if group_id is not None:
            chosen = chosen.where(member.group_id == group_id)
        if match in ('all', 'exact'):
            chosen = chosen.group_by(member.group_id).having(sa.func.count() == len(people))
        else:
            chosen = chosen.distinct()
    if match in ('exact', 'subset'):
        hit = chosen.subquery()
        outsiders = base.where(member.group_id == hit.c.group_id, member.person_id.not_in(people))
        chosen = sa.select(hit.c.group_id).where(~outsiders.exists())
    return chosen


def gallery_matches(people, match, source, include_no_faces, group_id=None, *, first_source=False,
                    required=(), required_exact=False):
    conditions = []
    if people:
        conditions.append(PublicGroup.group_id.in_(matching_groups(PublicGroupPerson, people, match)))
    elif not include_no_faces:
        conditions.append(PublicGroup.has_face)
    if required:
        conditions.append(PublicGroup.group_id.in_(matching_groups(PublicGroupPerson, required, 'exact' if required_exact else 'all')))
    if group_id is not None:
        conditions.append(PublicGroup.group_id == group_id)
    base = sa.select(PublicGroup.group_id, PublicGroup.first_post, PublicGroup.stamp).where(*conditions)
    if not source:
        return base
    if first_source:
        return base.join(Post, Post.id == PublicGroup.first_post).where(*source.conditions())
    rank = sa.func.row_number().over(partition_by=PublicGroup.group_id, order_by=(Post.published_at, Post.id))
    ranked = (sa.select(PublicGroup.group_id, Post.id.label('first_post'), Post.published_at.label('stamp'), rank.label('rank'))
              .join(PublicGroupPost, PublicGroupPost.group_id == PublicGroup.group_id)
              .join(Post, Post.id == PublicGroupPost.post_id).where(*conditions, *source.conditions()).subquery())
    return sa.select(ranked.c.group_id, ranked.c.first_post, ranked.c.stamp).where(ranked.c.rank == 1)


def page_order(order, *columns):
    return [column.desc() if order == 'newest' else column for column in columns]


def page_query(query, order, edge, limit, stamp, identifier):
    if edge:
        key = sa.tuple_(stamp, identifier)
        query = query.where(key < edge if order == 'newest' else key > edge)
    return query.order_by(*page_order(order, stamp, identifier)).limit(limit + 1)


def gallery_rows(db, people, match, source, include_no_faces, order, edge, limit, total, *, required=(), required_exact=False):
    matches = gallery_matches(people, match, source, include_no_faces, required=required, required_exact=required_exact).cte('matches')
    matches = matches.prefix_with('MATERIALIZED' if total and (people or required or source) else 'NOT MATERIALIZED', dialect='postgresql')
    page = page_query(sa.select(matches), order, edge, limit, matches.c.stamp, matches.c.group_id).cte('page')
    count = sa.select(sa.func.count()).select_from(matches).scalar_subquery() if total else sa.null()
    tally = sa.select(count.label('total')).subquery()
    rows = db.execute(sa.select(tally.c.total, page.c.group_id, page.c.stamp, Post.id.label('post_id'), Post.platform,
                                Post.author, Post.author_name, Post.published_at, Post.url)
                      .select_from(tally).outerjoin(page, sa.true()).outerjoin(Post, Post.id == page.c.first_post)
                      .order_by(*page_order(order, page.c.stamp, page.c.group_id)))
    items, total_count = [], None
    for row in rows:
        item = dict(row)
        total_count = item.pop('total')
        if item['group_id'] is not None:
            items.append(item)
    return items, total_count


def post_matches(db, people, match, source, include_no_faces):
    def probe(query):
        rows = db.connection.scalars(query.limit(SPARSE_LIMIT + 1)).all()
        return rows if len(rows) <= SPARSE_LIMIT else None

    def eligible(post):
        links = sa.select(PublicGroupPost.group_id).where(PublicGroupPost.post_id == post.id)
        if people:
            member = sa.select(PublicGroupPerson.person_id).where(PublicGroupPerson.group_id == PublicGroupPost.group_id)
            inside = member.where(PublicGroupPerson.person_id.in_(people))
            if match in ('all', 'exact'):
                links = links.where(inside.with_only_columns(sa.func.count()).scalar_subquery() == len(people))
            else:
                links = links.where(inside.exists())
            if match in ('exact', 'subset'):
                links = links.where(~member.where(PublicGroupPerson.person_id.not_in(people)).exists())
        elif not include_no_faces:
            links = links.where(sa.select(PublicGroup.group_id).where(PublicGroup.group_id == PublicGroupPost.group_id,
                                                                      PublicGroup.has_face).exists())
        return links.exists()

    posts = probe(sa.select(Post.id).where(*source.conditions())) if source else None
    groups = probe(matching_groups(PublicGroupPerson, people, match)) if people and (posts is None or len(posts) > 32) else None
    supported = Post.platform.in_(POST_PLATFORMS)
    if posts is not None and (groups is None or len(posts) <= len(groups)):
        chosen = sa.select(Post).where(supported, Post.id.in_(posts), eligible(Post))
    elif groups is not None:
        chosen = sa.select(Post).where(supported, *source.conditions(), Post.id.in_(
            sa.select(PublicGroupPost.post_id).where(PublicGroupPost.group_id.in_(groups))))
    else:
        other = aliased(Post)
        earlier = sa.select(other.id).where(other.platform == Post.platform, other.embed_id == Post.embed_id,
                                            other.id < Post.id, eligible(other), *source.conditions(other))
        chosen = sa.select(Post).where(supported, eligible(Post), *source.conditions(), sa.or_(Post.embed_id.is_(None), ~earlier.exists()))
        return chosen
    rank = sa.func.row_number().over(partition_by=(Post.platform, Post.embed_id, sa.case((Post.embed_id.is_(None), Post.id))), order_by=Post.id)
    ranked = chosen.add_columns(rank.label('rank')).subquery()
    return sa.select(aliased(Post, ranked)).where(ranked.c.rank == 1)


def post_rows(db, people, match, source, include_no_faces, order, edge, limit):
    hit = post_matches(db, people, match, source, include_no_faces).subquery()
    key = hit.c.platform + ':' + sa.func.coalesce(hit.c.embed_id, 'record:' + sa.cast(hit.c.id, sa.Text))
    query = sa.select(hit.c.id, key.label('key'), hit.c.platform, hit.c.url, hit.c.embed_id, hit.c.author, hit.c.author_name, hit.c.published_at)
    return db.execute(page_query(query, order, edge, limit, hit.c.published_at, hit.c.id))


def heatmap_days(db, people, match, source, include_no_faces, zone):
    eligible = gallery_matches(people, match, None, include_no_faces)
    # Share expensive person matching when both counts read the group index.
    groups = eligible.cte('eligible') if people and not source else eligible.subquery()
    links = (sa.select(PublicGroupPost.group_id, Post.id, Post.published_at, Post.platform, Post.embed_id)
             .select_from(groups).join(PublicGroupPost, PublicGroupPost.group_id == groups.c.group_id)
             .join(Post, Post.id == PublicGroupPost.post_id).where(*source.conditions()).cte('links'))

    # A source filter can change which post first introduced a photo.
    if source:
        photos = sa.select(sa.func.min(links.c.published_at).label('stamp')).group_by(links.c.group_id)
    else:
        photos = sa.select(groups.c.stamp)
    # Match post_matches, sorting the high-cardinality ASCII embed IDs bytewise first.
    identity = (links.c.embed_id.collate('C'), links.c.platform, sa.case((links.c.embed_id.is_(None), links.c.id)))
    posts = (sa.select(links.c.published_at).where(links.c.platform.in_(POST_PLATFORMS))
             .ext(distinct_on(*identity)).order_by(*identity, links.c.id).subquery())
    activity = sa.union_all(photos.add_columns(sa.literal(1).label('photos'), sa.literal(0).label('posts')),
                            sa.select(posts.c.published_at, sa.literal(0), sa.literal(1))).subquery()
    day = sa.func.date(sa.func.timezone(zone.key, activity.c.stamp))
    query = (sa.select(sa.func.to_char(day, 'YYYY-MM-DD').label('date'),
                       sa.func.sum(activity.c.photos).label('new_photos'), sa.func.sum(activity.c.posts).label('posts'))
             .group_by(day).order_by(day))
    return db.connection.execute(query).mappings().all()
