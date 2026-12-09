from collections import Counter, defaultdict
from itertools import combinations

from pydantic import BaseModel

import sqlalchemy as sa

from . import schema as model
from .list_queries import gallery_matches


class PersonNode(BaseModel):
    id: int
    name: str
    photos: int


class Relationship(BaseModel):
    first: int
    second: int
    photos: int
    duos: int
    posts: int
    score: float


class RelationshipGraph(BaseModel):
    nodes: list[PersonNode]
    edges: list[Relationship]


def graph(db, people, match, source, include_no_faces):
    matches = gallery_matches(people, match, source, include_no_faces).subquery()
    # Match any eligible source, but credit every representative to its canonical post.
    rows = db.execute(sa.select(model.PublicGroup.first_post, sa.func.array_agg(model.PublicGroupPerson.person_id))
                      .join(matches, matches.c.group_id == model.PublicGroup.group_id)
                      .join(model.PublicGroupPerson, model.PublicGroupPerson.group_id == model.PublicGroup.group_id)
                      .group_by(model.PublicGroup.group_id))
    people_counts = Counter()
    rosters = defaultdict(Counter)
    for post, roster in rows:
        rosters[tuple(sorted(roster))][post] += 1
    photo_counts, duo_counts = Counter(), Counter()
    best = defaultdict(dict)
    selected = set(people)
    for roster, post_counts in rosters.items():
        members = roster
        size = len(members)
        if selected:
            members = [person for person in members if person in selected]
        count = sum(post_counts.values())
        for person in members:
            people_counts[person] += count
        for pair in combinations(members, 2):
            photo_counts[pair] += count
            if size == 2:
                duo_counts[pair] += count
            posts = best[pair]
            for post in post_counts:
                posts[post] = min(size, posts.get(post, size))
    edges = []
    for pair, posts in sorted(best.items()):
        first, second = pair
        score = sum(count * 2 / (size * (size - 1)) for size, count in Counter(posts.values()).items())
        edges.append(dict(first=first, second=second, photos=photo_counts[pair], duos=duo_counts[pair],
                          posts=len(posts), score=score))
    nodes = [dict(id=person, name=name, photos=people_counts[person])
             for person, name in db.execute(sa.select(model.Person.id, model.Person.name).order_by(model.Person.id)) if person in people_counts]
    return dict(nodes=nodes, edges=edges)
