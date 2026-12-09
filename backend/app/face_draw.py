"""Person-first sampling over the public representatives used by the face game."""

from collections import defaultdict
import random

import sqlalchemy as sa

from . import schema as model
from .db import connect
from .list_queries import matching_groups
from .schema import Face, Person, Post, PublicGroup, PublicGroupPerson, PublicGroupPost, Setting
from sqlalchemy.dialects.postgresql import JSONB

threshold = sa.select(sa.cast(Setting.value, sa.Double)).where(Setting.key == 'face_game_threshold').scalar_subquery()
candidate = sa.func.jsonb_array_elements(Face.candidates).table_valued(sa.column('value', JSONB))
face_score = (sa.select(candidate.c.value['score'].as_float()).where(candidate.c.value['person_id'].as_integer() == Face.person_id)
              .correlate(Face).scalar_subquery())
eligible_face = sa.and_(~Face.ignored, sa.func.length(Face.embedding) > 0, face_score >= threshold)


def group_query(filters, group_id=None):
    selected, match, source, _ = filters
    if selected:
        groups = matching_groups(PublicGroupPerson, selected, match, group_id=group_id)
    else:
        groups = sa.select(PublicGroup.group_id)
        if group_id is not None:
            groups = groups.where(PublicGroup.group_id == group_id)
    if source:
        links = sa.select(PublicGroupPost.group_id).join(Post, Post.id == PublicGroupPost.post_id).where(*source.conditions())
        if selected or group_id is not None:
            links = links.where(PublicGroupPost.group_id.in_(groups))
        groups = links.distinct()
    return groups


def pair_query(filters, last_group):
    groups = group_query(filters).cte('hits').prefix_with('MATERIALIZED', dialect='postgresql')
    selected, match = filters[:2]
    pairs = (sa.select(PublicGroupPerson.person_id, groups.c.group_id).join(groups, groups.c.group_id == PublicGroupPerson.group_id)
             .where(groups.c.group_id.is_distinct_from(last_group), PublicGroupPerson.game_score >= threshold))
    if selected and match in ('any', 'all'):
        pairs = pairs.where(PublicGroupPerson.person_id.in_(selected))
    return pairs


def first_candidate(db, filters, last_group):
    selected, match, source = filters[:3]
    if not source and (not selected or match == 'any'):
        groups = sa.select(PublicGroupPerson.group_id).where(PublicGroupPerson.group_id.is_distinct_from(last_group),
                                                           PublicGroupPerson.game_score >= threshold)
        people = sa.select(Person.id).where(groups.where(PublicGroupPerson.person_id == Person.id).exists())
        if selected:
            people = people.where(Person.id.in_(selected))
        person = db.connection.scalar(people.order_by(sa.func.random()).limit(1))
        if person is None:
            return None
        picks = groups.add_columns(sa.literal(person).label('person_id')).where(PublicGroupPerson.person_id == person)
    else:
        pool = pair_query(filters, last_group).cte('pool')
        chosen = sa.select(pool.c.person_id).group_by(pool.c.person_id).order_by(sa.func.random()).limit(1).scalar_subquery()
        picks = sa.select(pool).where(pool.c.person_id == chosen)
    picked = picks.order_by(sa.func.random()).limit(1).subquery()
    return db.execute(sa.select(picked.c.person_id, picked.c.group_id, PublicGroup.representative)
                      .join(PublicGroup, PublicGroup.group_id == picked.c.group_id)).fetchone()


def remaining_candidates(db, filters, last_group, first):
    pairs = pair_query(filters, last_group).subquery()
    by_person = defaultdict(list)
    for person, group, rep in db.execute(sa.select(pairs, PublicGroup.representative).join(PublicGroup, PublicGroup.group_id == pairs.c.group_id)):
        if (person, group, rep) != first:
            by_person[person].append((person, group, rep))
    ordered = by_person.pop(first[0], [])
    random.shuffle(ordered)
    remaining = list(by_person.values())
    random.shuffle(remaining)
    for photos in remaining:
        random.shuffle(photos)
        ordered.extend(photos)
    return ordered


def candidates(filters, last_group, last_face):
    with connect(snapshot=True) as db:
        if last_group is None and last_face is not None:
            row = db.execute(
                sa.select(model.Image.group_id)
                .select_from(model.Face)
                .join(model.Image, model.Image.id == model.Face.image_id)
                .where(model.Face.id == last_face)
            ).fetchone()
            last_group = row[0] if row else None
        first = first_candidate(db, filters, last_group)
    if first:
        first = tuple(first)
        yield first
        with connect() as db:
            others = remaining_candidates(db, filters, last_group, first)
        yield from others
    if last_group is not None:
        groups = group_query(filters, last_group)
        selected = filters[0]
        query = (sa.select(Face.person_id, PublicGroup.group_id, PublicGroup.representative).join(PublicGroup, PublicGroup.representative == Face.image_id)
                 .where(PublicGroup.group_id.in_(groups), eligible_face, Face.person_id.is_not(None))
                 .group_by(Face.person_id, PublicGroup.group_id, PublicGroup.representative)
                 .order_by(sa.func.bool_or(Face.id.is_not_distinct_from(last_face)), sa.func.random()))
        if selected:
            query = query.where(Face.person_id.in_(selected))
        with connect() as db:
            previous = db.execute(query).fetchall()
        yield from previous
