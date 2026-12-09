from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from sqlalchemy import func, select

from .schema import GameMatch
from . import db, game_rooms as games
from .game_boards import Game


class MatchSummary(BaseModel):
    id: str
    code: str
    game: Game
    solo: bool
    phase: games.Phase
    round: int
    members: int
    activity: datetime


class MemberResult(BaseModel):
    id: int
    name: str
    settled_rounds: int
    correct: int
    wrong: int
    disputed: int
    eliminated: bool
    unanswered: int
    public_correct: int
    correct_cells: int
    deviation: int
    points: float


class MatchDetail(MatchSummary):
    created_at: datetime | None
    settings: games.RoomSettings
    filters: games.GameFilters
    settled: int
    players: list[MemberResult]


class Matches(BaseModel):
    items: list[MatchSummary]
    total: int


def summary(row, state):
    return dict(id=row.id, code=row.code, game=row.game, solo=row.solo, phase=row.phase,
                round=state.round, members=len(state.players), activity=datetime.fromtimestamp(row.touched, timezone.utc))


def router(admin):
    routes = APIRouter(prefix='/api/v1/admin/game-matches', dependencies=[Depends(admin)])

    @routes.get('', response_model=Matches)
    def matches(game: Game | None = None, mode: Literal['solo', 'multi'] | None = None, phase: games.Phase | Literal['active'] | None = None,
                page: int = Query(1, ge=1, le=1000000), limit: int = Query(20, ge=1, le=100)):
        conditions = [GameMatch.touched > games.clock() - games.RETENTION]
        if game is not None:
            conditions.append(GameMatch.game == game)
        if mode is not None:
            conditions.append(GameMatch.solo == (mode == 'solo'))
        if phase == 'active':
            conditions.append(GameMatch.phase.not_in(('lobby', 'finished')))
        elif phase is not None:
            conditions.append(GameMatch.phase == phase)
        with db.connect(snapshot=True) as conn:
            total = conn.session.scalar(select(func.count()).select_from(GameMatch).where(*conditions))
            rows = conn.session.scalars(select(GameMatch).where(*conditions).order_by(GameMatch.touched.desc(), GameMatch.insertion_order.desc())
                                       .limit(limit).offset((page - 1) * limit))
            return Matches(total=total, items=[MatchSummary(**summary(row, games.MatchState.model_validate(row.state))) for row in rows])

    @routes.get('/{match_id}', response_model=MatchDetail)
    def match(match_id: str):
        with db.connect() as conn:
            row = conn.session.scalar(select(GameMatch).where(GameMatch.id == match_id, GameMatch.touched > games.clock() - games.RETENTION))
        games.check(row, '对局不存在或已失效', 404)
        state = games.MatchState.model_validate(row.state)
        return MatchDetail(**summary(row, state), created_at=state.created_at, settings=state.settings, filters=state.filters, settled=state.settled,
            players=[MemberResult(**vars(member), settled_rounds=games.settled_rounds(state, member, row.game),
                eliminated=member.eliminated(state.settings.single_life, state.streak_winner),
                points=float(state.scores.get(member.id, 0))) for member in state.players.values()])

    return routes
