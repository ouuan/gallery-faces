import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on

from .schema import DuplicateCheck, DuplicateDecision, Face, Image, Person, ReviewGroup


def add_merge_previews(db, pairs):
    groups = {image['group_id'] for pair in pairs for image in pair['images']}
    # The largest active image across both groups must be one of their review representatives.
    representatives = {
        group: (-size, image_id) for group, size, image_id in db.execute(
            sa.select(ReviewGroup.group_id, Image.file_size, Image.id)
            .join(Image, Image.id == ReviewGroup.representative)
            .where(ReviewGroup.group_id.in_(groups)))
    }
    people = {group: {} for group in groups}
    on_representative = {group: set() for group in groups}
    for group, person_id, name, present in db.execute(
        sa.select(Image.group_id, Person.id, Person.name, sa.func.bool_or(Image.id == ReviewGroup.representative))
        .select_from(Image).join(ReviewGroup, ReviewGroup.group_id == Image.group_id)
        .join(Face, Face.image_id == Image.id).join(Person, Person.id == Face.person_id)
        .where(Image.group_id.in_(groups), ~Image.hidden, ~Face.ignored)
        .group_by(Image.group_id, Person.id)
    ):
        people[group][person_id] = name
        if present:
            on_representative[group].add(person_id)

    for pair in pairs:
        left, right = (image['group_id'] for image in pair['images'])
        winner = min(left, right, key=representatives.get)
        pair['merge_representative_id'] = representatives[winner][1]
        names = people[left] | people[right]
        pair['missing_people'] = [dict(id=pid, name=names[pid]) for pid in sorted(names.keys() - on_representative[winner])]


def scoped(groups, decisions=DuplicateDecision.__table__):
    if not groups:
        return decisions
    members = sa.select(Image.id).where(Image.group_id.in_(groups)).cte()
    return sa.union(*(sa.select(decisions).join(members, column == members.c.id)
                      for column in (decisions.c.a, decisions.c.b))).cte()


def joined(decisions):
    left, right = Image.__table__.alias('left_image'), Image.__table__.alias('right_image')
    return decisions.join(left, left.c.id == decisions.c.a).join(right, right.c.id == decisions.c.b), left.c, right.c


def scored_decisions(groups):
    decisions = scoped(groups)
    check = DuplicateCheck.__table__
    pair = sa.and_(check.c.a == decisions.c.a, check.c.b == decisions.c.b)
    score = sa.func.coalesce(check.c.ssim, decisions.c.score).label('review_score')
    return sa.select(decisions, check.c.tags, score).select_from(decisions.outerjoin(check, pair)).subquery()


def evidence_condition(rows, tags):
    if not tags:
        return sa.true()
    if 'no_record' in tags:
        return rows.c.tags.is_(None) if set(tags) == {'no_record'} else sa.false()
    return rows.c.tags.contains(tags)


def review_order(fields):
    return (fields.review_score.desc().nulls_last(), fields.a, fields.b)


def pending(decisions, tags=()):
    members, left, right = joined(decisions)
    first = sa.func.least(left.group_id, right.group_id)
    second = sa.func.greatest(left.group_id, right.group_id)
    pair = (first.label('first_id'), second.label('second_id'))
    rejected = sa.select(*pair).select_from(members).where(decisions.c.decision == 'separate').distinct().subquery()
    rank = sa.func.row_number().over(partition_by=(first, second), order_by=review_order(decisions.c))
    ranked = (sa.select(decisions, *pair, rank.label('rank')).select_from(members.outerjoin(rejected, sa.and_(
        rejected.c.first_id == first, rejected.c.second_id == second))).where(decisions.c.decision == 'pending',
        rejected.c.first_id.is_(None), ~left.hidden, ~right.hidden, left.group_id != right.group_id,
        evidence_condition(decisions, tags)).subquery())
    return sa.select(ranked).where(ranked.c.rank == 1).subquery()


def matching(group, decision, tags=()):
    groups = [group] if group is not None else []
    decisions = scored_decisions(groups)
    queries = []
    if decision in (None, 'pending'):
        pairs = pending(decisions, tags).c
        queries.append(sa.select(pairs.a, pairs.b, pairs.decision, pairs.score, pairs.review_score))
    if decision not in ('pending', 'excluded'):
        members, left, right = joined(decisions)
        history = decisions.c.decision.in_(['auto', 'merge', 'separate']) if decision is None else decisions.c.decision == decision
        c = decisions.c
        queries.append(sa.select(c.a, c.b, c.decision, c.score, c.review_score).select_from(members).where(
            ~left.hidden, ~right.hidden, history, evidence_condition(decisions, tags)))
    if decision in (None, 'excluded'):
        evidence = sa.select(DuplicateCheck.a, DuplicateCheck.b, DuplicateCheck.outcome,
                             DuplicateCheck.tags, DuplicateCheck.ssim.label('review_score')).subquery()
        checks = scoped(groups, evidence)
        members, left, right = joined(checks)
        c = checks.c
        decided = sa.select(DuplicateDecision.a).where(DuplicateDecision.a == c.a, DuplicateDecision.b == c.b).exists()
        groups = (sa.func.least(left.group_id, right.group_id), sa.func.greatest(left.group_id, right.group_id))
        representatives = sa.select(c.a, c.b, c.review_score).select_from(members).where(
            ~left.hidden, ~right.hidden, c.outcome.in_(['excluded', 'withdrawn']), ~decided,
            evidence_condition(checks, tags)).ext(distinct_on(*groups)).order_by(*groups, *review_order(c)).subquery()
        queries.append(sa.select(representatives.c.a, representatives.c.b, sa.literal('excluded').label('decision'),
                                 sa.cast(sa.null(), sa.Double).label('score'), representatives.c.review_score))
    return (sa.union_all(*queries) if len(queries) > 1 else queries[0]).subquery()


def cursor_position(c, pair, score, direction):
    key = sa.tuple_(c.a, c.b)
    anchor = sa.tuple_(*pair)
    equal = c.review_score.is_not_distinct_from(score)
    before = equal & (key < anchor)
    after = equal & (key > anchor)
    if score is None:
        before |= c.review_score.is_not(None)
    else:
        before |= c.review_score > score
        after |= (c.review_score < score) | c.review_score.is_(None)
    exact = sa.func.max(c.position).filter(key == anchor)
    previous = sa.func.max(c.position).filter(before, key != anchor)
    following = sa.func.min(c.position).filter(after, key != anchor)
    if direction == 'restore':
        return sa.func.coalesce(exact, following, previous, 1)
    if direction == 'previous':
        return sa.func.coalesce(previous, exact, following, 1)
    if direction == 'next':
        return sa.func.coalesce(following, exact, previous, 1)
    return sa.func.coalesce(following, previous, exact, 1)


def review_page(db, matching, page, size, pair, direction=None, score=None):
    # Count, locate and page from the same grouped representatives.
    query = sa.select(matching)
    locate = len(pair) == 2
    if locate:
        position = sa.func.row_number().over(order_by=review_order(matching.c))
        query = query.add_columns(position.label('position'))
    pairs = query.cte('review_pairs')
    c = pairs.c
    count = sa.func.count()
    if direction:
        selected = cursor_position(c, pair, score, direction) - 1
        start = selected - size + 1 if direction == 'previous' else selected
        start = sa.func.greatest(0, sa.func.least(start, count - size))
    else:
        last_page = sa.func.greatest(1, (count + size - 1) // size)
        chosen = sa.func.least(page, last_page)
        if locate:
            position = sa.func.max(c.position).filter(sa.tuple_(c.a, c.b) == sa.tuple_(*pair))
            chosen = sa.func.coalesce((position - 1) // size + 1, chosen)
        start = (chosen - 1) * size
        selected = sa.func.coalesce(position - 1, start) if locate else start
    meta = sa.select(count.label('total'), start.label('start'), selected.label('selected')).select_from(pairs).cte('page_info')
    offset = sa.select(meta.c.start).scalar_subquery()
    def order(fields):
        if locate:
            return (fields.position,)
        return review_order(fields)

    items = sa.select(pairs).order_by(*order(c)).limit(size).offset(offset).subquery()
    rows = db.execute(sa.select(meta, items).select_from(meta.outerjoin(items, sa.true()))
                      .order_by(*order(items.c))).fetchall()
    return (rows[0]['total'], rows[0]['start'], rows[0]['selected'] - rows[0]['start'],
            [{key: row[key] for key in ('a', 'b', 'decision', 'score')} for row in rows if row['a'] is not None])
