import sqlalchemy as sa

from .schema import DuplicateCheck, DuplicateDecision, Image


def scoped(groups, decisions=DuplicateDecision.__table__):
    if not groups:
        return decisions
    members = sa.select(Image.id).where(Image.group_id.in_(groups)).cte()
    return sa.union(*(sa.select(decisions).join(members, column == members.c.id)
                      for column in (decisions.c.a, decisions.c.b))).cte()


def joined(decisions):
    left, right = Image.__table__.alias('left_image'), Image.__table__.alias('right_image')
    return decisions.join(left, left.c.id == decisions.c.a).join(right, right.c.id == decisions.c.b), left.c, right.c


def evidence_condition(rows, tags):
    if not tags:
        return sa.true()
    check = DuplicateCheck
    pair = (check.a == rows.c.a, check.b == rows.c.b)
    evidence = sa.select(check.a).where(*pair)
    matches = evidence.where(check.tags.overlap(tags)).exists()
    return sa.or_(matches, ~evidence.exists()) if 'no_record' in tags else matches


def pending(decisions, tags=()):
    members, left, right = joined(decisions)
    first = sa.func.least(left.group_id, right.group_id)
    second = sa.func.greatest(left.group_id, right.group_id)
    pair = (first.label('first_id'), second.label('second_id'))
    rejected = sa.select(*pair).select_from(members).where(decisions.c.decision == 'separate').distinct().subquery()
    rank = sa.func.row_number().over(partition_by=(first, second), order_by=(decisions.c.score.desc().nulls_last(), decisions.c.a, decisions.c.b))
    ranked = (sa.select(decisions, *pair, rank.label('rank')).select_from(members.outerjoin(rejected, sa.and_(
        rejected.c.first_id == first, rejected.c.second_id == second))).where(decisions.c.decision == 'pending',
        rejected.c.first_id.is_(None), ~left.hidden, ~right.hidden, left.group_id != right.group_id,
        evidence_condition(decisions, tags)).subquery())
    return sa.select(ranked).where(ranked.c.rank == 1).subquery()


def matching(group, decision, tags=()):
    groups = [group] if group is not None else []
    decisions = scoped(groups)
    queries = []
    if decision in (None, 'pending'):
        pairs = pending(decisions, tags).c
        queries.append(sa.select(pairs.a, pairs.b, pairs.decision, pairs.score))
    if decision not in ('pending', 'excluded'):
        members, left, right = joined(decisions)
        history = decisions.c.decision.in_(['auto', 'merge', 'separate']) if decision is None else decisions.c.decision == decision
        queries.append(sa.select(decisions).select_from(members).where(~left.hidden, ~right.hidden, history,
                                                                      evidence_condition(decisions, tags)))
    if decision in (None, 'excluded'):
        evidence = sa.select(DuplicateCheck.a, DuplicateCheck.b, DuplicateCheck.outcome,
                             DuplicateCheck.tags).subquery()
        checks = scoped(groups, evidence)
        members, left, right = joined(checks)
        c = checks.c
        decided = sa.select(DuplicateDecision.a).where(DuplicateDecision.a == c.a, DuplicateDecision.b == c.b).exists()
        rank = sa.func.row_number().over(partition_by=(sa.func.least(left.group_id, right.group_id),
            sa.func.greatest(left.group_id, right.group_id)), order_by=(c.a, c.b))
        ranked = sa.select(c.a, c.b, rank.label('rank')).select_from(members).where(
            ~left.hidden, ~right.hidden, c.outcome.in_(['excluded', 'withdrawn']), ~decided,
            c.tags.overlap(tags) if tags else sa.true()).subquery()
        queries.append(sa.select(ranked.c.a, ranked.c.b, sa.literal('excluded').label('decision'),
                                 sa.cast(sa.null(), sa.Double).label('score')).where(ranked.c.rank == 1))
    return (sa.union_all(*queries) if len(queries) > 1 else queries[0]).subquery()
