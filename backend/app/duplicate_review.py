import sqlalchemy as sa

from .schema import DuplicateDecision, Image


def scoped(groups):
    decisions = DuplicateDecision.__table__
    if not groups:
        return decisions
    members = sa.select(Image.id).where(Image.group_id.in_(groups)).cte('members')
    return sa.union(*(sa.select(decisions).join(members, column == members.c.id)
                      for column in (decisions.c.a, decisions.c.b))).cte('scoped')


def joined(decisions):
    left, right = Image.__table__.alias('left_image'), Image.__table__.alias('right_image')
    return decisions.join(left, left.c.id == decisions.c.a).join(right, right.c.id == decisions.c.b), left.c, right.c


def pending(decisions):
    members, left, right = joined(decisions)
    first = sa.func.least(left.group_id, right.group_id)
    second = sa.func.greatest(left.group_id, right.group_id)
    pair = (first.label('first_id'), second.label('second_id'))
    rejected = sa.select(*pair).select_from(members).where(decisions.c.decision == 'separate').distinct().subquery()
    rank = sa.func.row_number().over(partition_by=(first, second), order_by=(decisions.c.score.desc().nulls_last(), decisions.c.a, decisions.c.b))
    ranked = (sa.select(decisions, *pair, rank.label('rank')).select_from(members.outerjoin(rejected, sa.and_(
        rejected.c.first_id == first, rejected.c.second_id == second))).where(decisions.c.decision == 'pending',
        rejected.c.first_id.is_(None), ~left.hidden, ~right.hidden, left.group_id != right.group_id).subquery())
    return sa.select(ranked).where(ranked.c.rank == 1).subquery()


def matching(group, decision):
    decisions = scoped([group] if group is not None else [])
    queries = []
    if decision in (None, 'pending'):
        pairs = pending(decisions).c
        queries.append(sa.select(pairs.a, pairs.b, pairs.decision, pairs.score))
    if decision != 'pending':
        members, left, right = joined(decisions)
        history = decisions.c.decision.in_(['auto', 'merge', 'separate']) if decision is None else decisions.c.decision == decision
        queries.append(sa.select(decisions).select_from(members).where(~left.hidden, ~right.hidden, history))
    return (sa.union_all(*queries) if len(queries) > 1 else queries[0]).subquery()
