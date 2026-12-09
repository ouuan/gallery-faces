from collections import Counter, defaultdict
from itertools import combinations

from pydantic import BaseModel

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


def graph(db, people, match, source, args, include_no_faces):
    matches, values = gallery_matches(people, match, source, args, include_no_faces)
    # Match any eligible source, but credit every representative to its canonical post.
    rows = db.execute(f'''SELECT g.first_post, string_agg(who.person_id::text,',')
        FROM ({matches}) hit JOIN public_groups g ON g.group_id=hit.group_id
        JOIN public_group_people who ON who.group_id=g.group_id GROUP BY g.group_id''', values)
    people_counts = Counter()
    rosters = defaultdict(Counter)
    for post, roster in rows:
        rosters[roster][post] += 1
    photo_counts, duo_counts = Counter(), Counter()
    best = defaultdict(dict)
    selected = set(people)
    for roster, post_counts in rosters.items():
        members = sorted(map(int, roster.split(',')))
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
             for person, name in db.execute('SELECT id,name FROM people ORDER BY id') if person in people_counts]
    return dict(nodes=nodes, edges=edges)
