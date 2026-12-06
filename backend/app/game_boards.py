import hashlib
import json
import secrets
from datetime import datetime, timezone
from fractions import Fraction
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from . import db, game_rooms as games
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
    filters = rules.filters.model_copy(update=dict(people=','.join(map(str, ids)),
        publishers=','.join(sorted({f'{platform}:{author.lower()}' for platform, author in accounts})), start=start or '', end=end or ''))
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
    conn.execute('INSERT OR IGNORE INTO game_boards VALUES(?,?,?,?)',
                 (board.id, board.game, board.settings.model_dump_json(), board.filters.model_dump_json()))


def merge_equivalent_boards(conn):
    for row in conn.execute('SELECT * FROM game_boards').fetchall():
        board = canonical_board(row['game'], games.RoomSettings.model_validate_json(row['settings']),
                                games.GameFilters.model_validate_json(row['filters']))
        old_id = row['id']
        if board.id == old_id:
            continue
        store_board(conn, board)
        for entry in conn.execute('SELECT * FROM game_records WHERE board=?', (old_id,)).fetchall():
            best = conn.execute('SELECT * FROM game_records WHERE board=? AND nickname=?',
                                (board.id, entry['nickname'])).fetchone()
            candidate = Record(**entry)
            if best:
                incumbent = Record(**best)
                if (rank_key(board, incumbent), incumbent.recorded_at) <= (rank_key(board, candidate), candidate.recorded_at):
                    continue
            conn.execute('UPDATE OR REPLACE game_records SET board=? WHERE board=? AND nickname=?',
                         (board.id, old_id, candidate.nickname))
        conn.execute('DELETE FROM game_records WHERE board=?', (old_id,))
        conn.execute('DELETE FROM game_boards WHERE id=?', (old_id,))


def router(parse, bounds):
    routes = APIRouter(prefix='/api/v1/{game}')

    @routes.post('/boards/current', response_model=BoardView)
    def current(game: Game, rules: BoardRules):
        board = board_for(game, rules, parse, bounds)
        with db.connect() as conn:
            rows = conn.execute('SELECT * FROM game_records WHERE board=? ORDER BY nickname', (board.id,))
            ordered = sorted((Record(**row) for row in rows), key=lambda record: rank_key(board, record))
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
            rows = conn.execute('''
                SELECT b.*, count(*) AS members, CASE WHEN mine.nickname IS NOT NULL THEN
                    1 + count(*) FILTER (WHERE CASE WHEN b.game='history-quiz' THEN
                        r.deviation * mine.rounds < mine.deviation * r.rounds
                    ELSE r.correct > mine.correct OR (r.correct = mine.correct AND r.correct > 0
                        AND json_extract(b.settings, '$.grid') AND r.cells < mine.cells) END)
                    END AS my_rank
                FROM game_boards b
                LEFT JOIN game_records mine ON mine.board=b.id AND mine.nickname=?
                JOIN game_records r ON r.board=b.id
                WHERE b.game=? AND (? OR b.filters=?) GROUP BY b.id
                ORDER BY members DESC, max(r.recorded_at) DESC, b.id
            ''', (rules.nickname, game, scope == 'all', board.filters.model_dump_json()))
            return [ListedBoard(id=row['id'], game=game, settings=json.loads(row['settings']), filters=json.loads(row['filters']),
                                members=row['members'], my_rank=row['my_rank']) for row in rows]

    @routes.post('/matches/{match_id}/score', response_model=UploadResult)
    def upload(game: Game, match_id: str, body: Upload, request: Request, x_room_token: Annotated[str, Header()]):
        games.check(request.headers.get('x-gallery-request') == '1', '缺少请求校验', 403)
        with db.connect(True) as conn:
            row = conn.execute('SELECT * FROM game_matches WHERE id=:id AND game=:game AND ' + games.RETAINED_MATCH,
                               {'id': match_id, 'game': game, 'cutoff': games.clock() - games.RETENTION}).fetchone()
            games.check(row, '对局不存在或已失效', 404)
            state = games.MatchState.model_validate_json(row['state'])
            player = next((member for member in state.players.values() if secrets.compare_digest(member.token.encode(), x_room_token.encode())), None)
            games.check(player, '没有此对局的参赛凭据', 403)
            games.check(games.upload_eligible(state, player, game, row['solo'], row['phase']), '本局成绩不能上传')
            nickname = body.nickname if row['solo'] else player.name
            games.check(nickname and (row['solo'] or body.nickname in (None, nickname)), '请使用自己的昵称', 422)
            board = board_for(game, state, parse, bounds)
            prior = conn.execute('SELECT nickname FROM game_uploads WHERE match_id=? AND player=?', (match_id, player.id)).fetchone()
            games.check(not prior or prior[0] == nickname, '本局成绩已经使用其他昵称上传')
            store_board(conn, board)
            best = conn.execute('SELECT * FROM game_records WHERE board=? AND nickname=?', (board.id, nickname)).fetchone()
            rounds = games.settled_rounds(state, player, game)
            deviation = player.deviation
            if game == 'history-quiz':
                if rounds < state.settings.round_limit:
                    span = player.locked_range_days if player.locked_rounds is not None else state.range_days
                    deviation += (state.settings.round_limit - rounds) * span / 2
                rounds = state.settings.round_limit
            result = Record(nickname=nickname, correct=player.public_correct, cells=player.correct_cells, deviation=deviation,
                            rounds=rounds, recorded_at=datetime.now(timezone.utc))
            updated = best is None or (prior is None and rank_key(board, result) < rank_key(board, Record(**best)))
            if updated:
                conn.execute('INSERT OR REPLACE INTO game_records VALUES(?,?,?,?,?,?,?)',
                    (board.id, nickname, result.correct, result.cells, result.deviation, result.rounds, result.recorded_at.isoformat()))
            else:
                result = Record(**best)
            conn.execute('INSERT OR IGNORE INTO game_uploads VALUES(?,?,?)', (match_id, player.id, nickname))
            return UploadResult(**result.model_dump(), updated=updated)

    return routes
