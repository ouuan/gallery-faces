import hashlib
import json
import secrets
from datetime import datetime, timezone
from fractions import Fraction
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from . import db, game_rooms as games
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from .schema import GameBoard, GameMatch, GameRecord, GameUpload
from .list_queries import canonical_people_match


Game = Literal['face-game', 'history-quiz']


class BoardRules(BaseModel):
    settings: games.RoomSettings = Field(default_factory=games.RoomSettings)
    filters: games.GameFilters = Field(default_factory=games.GameFilters)


class BoardListRequest(BoardRules):
    nickname: games.Nickname | None = None


class Board(BaseModel):
    settings: games.RoomSettings
    filters: games.GameFilters
    id: str
    game: Game
    members: int = 0


class ListedBoard(Board):
    my_rank: int | None


class Upload(BaseModel):
    nickname: games.Nickname | None = None


class Record(BaseModel):
    nickname: str
    correct: int
    cells: int
    deviation: float
    rounds: int
    recorded_at: datetime


class RankedRecord(Record):
    rank: int


class UploadResult(Record):
    updated: bool


class BoardView(BaseModel):
    board: Board
    records: list[RankedRecord]


def board_for(game, rules, parse, bounds):
    ids, accounts = parse(rules.filters.people, rules.filters.publishers)
    start, end = bounds(rules.filters.start, rules.filters.end)
    start = start.isoformat().replace('+00:00', 'Z') if start else ''
    end = end.isoformat().replace('+00:00', 'Z') if end else ''
    filters = rules.filters.model_copy(update=dict(people=','.join(map(str, ids)),
        publishers=','.join(sorted({f'{platform}:{author.lower()}' for platform, author in accounts})), start=start, end=end))
    return canonical_board(game, rules.settings, filters)


def canonical_board(game, source, filters):
    face = game == 'face-game'
    people_count = filters.people.count(',') + 1 if filters.people else 0
    filters = filters.model_copy(update=dict(match=canonical_people_match(people_count, filters.match),
        include_no_faces=not face and not source.history_cropped and not people_count and filters.include_no_faces))
    life = face and source.single_life
    grid = face and source.grid
    rules_key = dict(round_limit=0 if life else source.round_limit, answer_seconds=source.answer_seconds)
    if face:
        rules_key.update(single_life=life, cropped=source.cropped, grid=grid)
    elif source.history_cropped:
        rules_key['cropped'] = True
    if grid:
        rules_key.update(grid_size=source.grid_size, grid_seconds=source.grid_seconds)
        if source.grid_cells != source.grid_size ** 2:
            rules_key['grid_cells'] = source.grid_cells
    settings = games.RoomSettings(**(dict(cropped=False, grid=False) | rules_key))
    key = json.dumps([game, rules_key, filters.model_dump()], sort_keys=True).encode()
    return Board(id=hashlib.sha256(key).hexdigest(), game=game, settings=settings, filters=filters)


def rank_key(board, record):
    if board.game == 'history-quiz':
        return (Fraction(record.deviation) / record.rounds,)
    return (-record.correct, Fraction(record.cells, record.correct) if board.settings.grid and record.correct else 0)


def store_board(conn, board):
    conn.execute(insert(GameBoard).values(id=board.id, game=board.game, settings=board.settings.model_dump(),
                                          filters=board.filters.model_dump()).on_conflict_do_nothing())


def router(parse, bounds):
    routes = APIRouter(prefix='/api/v1/{game}')

    @routes.post('/boards/current', response_model=BoardView)
    def current(game: Game, rules: BoardRules):
        board = board_for(game, rules, parse, bounds)
        with db.connect() as conn:
            rows = conn.session.scalars(select(GameRecord).where(GameRecord.board == board.id).order_by(GameRecord.nickname))
            ordered = sorted((Record.model_validate(row, from_attributes=True) for row in rows), key=lambda record: rank_key(board, record))
        records = []
        previous, rank = None, 0
        for index, record in enumerate(ordered, 1):
            key = rank_key(board, record)
            if key != previous:
                previous, rank = key, index
            records.append(RankedRecord(**record.model_dump(), rank=rank))
        board.members = len(records)
        return BoardView(board=board, records=records)

    @routes.post('/boards/list', response_model=list[ListedBoard])
    def boards(game: Game, rules: BoardListRequest, scope: Literal['filters', 'all'] = 'filters'):
        board = board_for(game, rules, parse, bounds)
        with db.connect() as conn:
            mine = aliased(GameRecord)
            ahead = (GameRecord.deviation * mine.rounds < mine.deviation * GameRecord.rounds if game == 'history-quiz' else
                     or_(GameRecord.correct > mine.correct, and_(GameRecord.correct == mine.correct, GameRecord.correct > 0,
                         GameBoard.settings['grid'].as_boolean(), GameRecord.cells < mine.cells)))
            members = func.count().label('members')
            rank = case((mine.nickname.is_not(None), 1 + func.count().filter(ahead))).label('my_rank')
            query = (select(GameBoard, members, rank).select_from(GameBoard)
                     .outerjoin(mine, and_(mine.board == GameBoard.id, mine.nickname == rules.nickname))
                     .join(GameRecord, GameRecord.board == GameBoard.id).where(GameBoard.game == game)
                     .group_by(GameBoard.id, mine.nickname).order_by(members.desc(), func.max(GameRecord.recorded_at).desc(), GameBoard.id))
            if scope != 'all':
                query = query.where(GameBoard.filters == board.filters.model_dump())
            rows = conn.connection.execute(query).mappings()
            return [ListedBoard(id=row['id'], game=game, settings=row['settings'], filters=row['filters'],
                                members=row['members'], my_rank=row['my_rank']) for row in rows]

    @routes.post('/matches/{match_id}/score', response_model=UploadResult)
    def upload(game: Game, match_id: str, body: Upload, request: Request, x_room_token: Annotated[str, Header()]):
        games.check(request.headers.get('x-gallery-request') == '1', '缺少请求校验', 403)
        with db.connect(True) as conn:
            row = conn.session.scalar(select(GameMatch).where(GameMatch.id == match_id, GameMatch.game == game,
                                      games.retained_match(games.clock() - games.RETENTION)).with_for_update())
            games.check(row, '对局不存在或已失效', 404)
            state = games.MatchState.model_validate(row.state)
            player = next((member for member in state.players.values() if secrets.compare_digest(member.token.encode(), x_room_token.encode())), None)
            games.check(player, '没有此对局的参赛凭据', 403)
            games.check(games.upload_eligible(state, player, game, row.solo, row.phase), '本局成绩不能上传')
            nickname = body.nickname or (player.name if not row.solo else None)
            games.check(nickname, '请填写上榜昵称', 422)
            board = board_for(game, state, parse, bounds)
            conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f'game-record:{board.id}:{nickname}', 0))))
            prior = conn.session.get(GameUpload, (match_id, player.id))
            games.check(not prior or prior.nickname == nickname, '本局成绩已经使用其他昵称上传')
            store_board(conn, board)
            best = conn.session.get(GameRecord, (board.id, nickname))
            rounds = games.settled_rounds(state, player, game)
            deviation = player.deviation
            if game == 'history-quiz':
                if rounds < state.settings.round_limit:
                    span = player.locked_range_days if player.locked_rounds is not None else state.range_days
                    deviation += (state.settings.round_limit - rounds) * span / 2
                rounds = state.settings.round_limit
            result = Record(nickname=nickname, correct=player.public_correct, cells=player.correct_cells, deviation=deviation,
                            rounds=rounds, recorded_at=datetime.now(timezone.utc))
            updated = best is None or (prior is None and rank_key(board, result) < rank_key(board, Record.model_validate(best, from_attributes=True)))
            if updated:
                record = insert(GameRecord).values(board=board.id, **result.model_dump())
                conn.execute(record.on_conflict_do_update(index_elements=[GameRecord.board, GameRecord.nickname],
                             set_={key: record.excluded[key] for key in ('correct', 'cells', 'deviation', 'rounds', 'recorded_at')}))
            else:
                result = Record.model_validate(best, from_attributes=True)
            conn.execute(insert(GameUpload).values(match_id=match_id, player=player.id, nickname=nickname).on_conflict_do_nothing())
            return UploadResult(**result.model_dump(), updated=updated)

    return routes
