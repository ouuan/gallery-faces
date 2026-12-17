from postgres_fixture import fixture_sql
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event

import pytest
from sqlalchemy.orm import Session

from app import db, game_boards, game_rooms, main
from app.schema import GameRecord
from psycopg.types.json import Jsonb as jsonb
from test_face_game import seed
from test_workflows import client


def test_equivalent_rules_use_the_same_board():
    def board(people, publishers, start, **settings):
        return game_boards.board_for('face-game', game_boards.BoardRules(settings=settings, filters=dict(
            people=people, publishers=publishers, start=start)), main.parse_people_publishers, main.date_bounds).id
    first = board('2,1', 'x:ABC,person:1-2', '2026-01-01T08:00:00+08:00', grid=False)
    assert first == board('1-2', 'person:2,person:1,x:abc', '2026-01-01T00:00:00Z', grid=False, continue_seconds=0, grid_size=8)
    assert first != board('1-2', 'x:abc,person:1-2', '2026-01-01T00:00:00Z', grid=False, answer_seconds=30)


def test_only_active_grid_settings_distinguish_boards():
    def board(game, **settings):
        return game_boards.board_for(game, game_boards.BoardRules(settings=settings), main.parse_people_publishers, main.date_bounds)
    full_grid = board('face-game', grid=True, grid_size=8).id
    assert board('face-game', grid=True, grid_size=10).id != full_grid
    assert board('face-game', grid=True, grid_size=8, grid_cells=64).id == full_grid
    assert board('face-game', grid=True, grid_size=8, grid_cells=32).id != full_grid
    assert board('face-game', grid_size=8, grid_cells=32).id == board('face-game', grid=False).id
    assert board('face-game', grid=False, grid_cells=1).id == board('face-game', grid=False).id
    assert board('history-quiz', grid=True, grid_size=8).id == board('history-quiz', cropped=False).id
    assert board('history-quiz', cropped=True).id != board('history-quiz').id
    direct = board('face-game', grid=False, grid_size=8).settings
    defaults = game_rooms.RoomSettings()
    assert (direct.grid_size, direct.grid_seconds) == (defaults.grid_size, defaults.grid_seconds)


@pytest.mark.parametrize('game', ['face-game', 'history-quiz'])
def test_only_effective_draw_filters_distinguish_boards(game):
    def board(people, match, include=False):
        rules = game_boards.BoardRules(filters=dict(people=people, match=match, include_no_faces=include))
        return game_boards.board_for(game, rules, main.parse_people_publishers, main.date_bounds).id

    modes = ('any', 'all', 'subset', 'exact')
    for include in (True, False):
        assert len({board('', mode, include) for mode in modes}) == 1
    assert (board('', 'any', True) != board('', 'any')) == (game == 'history-quiz')
    assert board('1', 'any') == board('1,1', 'all', True)
    assert board('1', 'subset') == board('1', 'exact', True)
    assert board('1', 'any') != board('1', 'subset')
    assert len({board('1,2', mode, include) for mode in modes for include in (True, False)}) == 4


def test_face_board_ranks_by_correct_then_grid_cells_only():
    def record(correct, cells, rounds):
        return game_boards.Record(nickname='甲', correct=correct, cells=cells, rounds=rounds,
                                  deviation=0, recorded_at=datetime.fromisoformat('2026-11-29').replace(tzinfo=timezone.utc))
    for grid in (False, True):
        board = game_boards.Board(id='test', game='face-game', settings=game_rooms.RoomSettings(grid=grid), filters=game_rooms.GameFilters())
        def rank(correct, cells, rounds):
            return game_boards.rank_key(board, record(correct, cells, rounds))
        assert rank(2, 9, 10) < rank(1, 1, 1)
        assert rank(2, 8, 2) == rank(2, 8, 10)
        assert (rank(2, 8, 2) < rank(2, 9, 2)) == grid
        assert (rank(2, 8, 2) == rank(2, 9, 2)) != grid


@pytest.mark.parametrize('same_match', [False, True])
def test_upload_atomic_best_and_time_survive_cleanup(client, monkeypatch, same_match):
    monkeypatch.setattr('app.photo_draw.random.random', lambda: 1)
    with db.connect(True) as conn:
        seed(conn)
    def play(choice):
        base = '/api/v1/face-game/rooms'
        member = client.post(base, json={'solo': True, 'nickname': '我', 'settings': {'round_limit': 1, 'grid': False},
                                         'filters': {'people': '1,2', 'include_no_faces': choice == 2}}).json()
        headers = {'X-Room-Token': member['token']}
        path = f"{base}/{member['code']}"
        view = client.get(path, headers=headers).json()
        for action in ('image_loaded', 'answer', 'ready'):
            view = client.post(path + '/actions', headers=headers, json={'stage': view['stage'], 'match_id': view['match_id'], 'action': action, 'choice': choice}).json()
        assert view['players'][0]['eligible']
        return f"/api/v1/face-game/matches/{view['match_id']}/score", headers
    def upload(match, name='甲'):
        path, headers = match
        return client.post(path, headers=headers, json={'nickname': name})
    low, high, tie = play(2), play(1), play(1)
    original = upload(low).json()
    assert original['updated'] and original['correct'] == 0
    assert upload(low).json() == original | {'updated': False}
    assert upload(low, '乙').status_code == 409
    best_read, competing_read = Event(), Event()
    session_get = Session.get
    def synchronized_get(session, entity, *args, **kwargs):
        record = session_get(session, entity, *args, **kwargs)
        if entity is GameRecord:
            if best_read.is_set():
                competing_read.set()
            else:
                best_read.set()
                competing_read.wait(0.5)
        return record
    with monkeypatch.context() as patch:
        patch.setattr(Session, 'get', synchronized_get)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(upload, high)
            assert best_read.wait(5)
            second = pool.submit(upload, high if same_match else tie)
            responses = [first.result(), second.result()]
    assert all(response.status_code == 200 for response in responses)
    winners = [response.json() for response in responses]
    assert sorted(item.pop('updated') for item in winners) == [False, True]
    assert winners[0] == winners[1] and winners[0]['correct'] == 1
    assert datetime.fromisoformat(winners[0]['recorded_at']) > datetime.fromisoformat(original['recorded_at'])
    assert upload(low).json() == winners[0] | {'updated': False}
    assert upload(play(2)).json() == winners[0] | {'updated': False}
    view = client.post('/api/v1/face-game/boards/current', json={'settings': {'round_limit': 1, 'grid': False},
                                                               'filters': {'people': '1,2', 'include_no_faces': True}}).json()
    assert view['records'] == [winners[0] | {'rank': 1}]
    monkeypatch.setattr(game_rooms, 'clock', lambda: 10**12)
    game_rooms.cleanup()
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM game_matches').fetchone()[0] == 0
        record = fixture_sql(conn, 'SELECT * FROM game_records').fetchone()
        assert record['correct'] == 1 and record['recorded_at'] == datetime.fromisoformat(winners[0]['recorded_at'])


def test_board_scopes_population_and_unrounded_history_ties(client):
    base = '/api/v1/history-quiz/boards/'
    rules = game_boards.BoardRules()
    first = game_boards.board_for('history-quiz', rules, main.parse_people_publishers, main.date_bounds)
    other = game_boards.board_for('history-quiz', game_boards.BoardRules(filters={'people': '1'}), main.parse_people_publishers, main.date_bounds)
    with db.connect(True) as conn:
        for board in [other, first]:
            fixture_sql(conn, 'INSERT INTO game_boards VALUES(%s,%s,%s,%s)', (board.id, board.game, jsonb(board.settings.model_dump()), jsonb(board.filters.model_dump())))
        for board, name, deviation, rounds, second in [(first, '甲', 20, 60, 10), (first, '乙', 1, 3, 21), (first, '丙', 34, 100, 1), (other, '甲', 1, 5, 10)]:
            fixture_sql(conn, 'INSERT INTO game_records VALUES(%s,%s,0,0,%s,%s,%s)', (board.id, name, deviation, rounds, datetime(2026, 11, 28, 0, 0, second, tzinfo=timezone.utc)))
    records = client.post(base + 'current', json={}).json()['records']
    assert {item['nickname']: item['rank'] for item in records} == {'甲': 1, '乙': 1, '丙': 3}
    assert [board['members'] for board in client.post(base + 'list?scope=all', json={}).json()] == [3, 1]
    for name, expected in [('甲', [1, 1]), ('乙', [1, None]), ('丙', [3, None]), (None, [None, None])]:
        boards = client.post(base + 'list?scope=all', json={'nickname': name}).json()
        assert [board['my_rank'] for board in boards] == expected
    assert [board['id'] for board in client.post(base + 'list', json={}).json()] == [first.id]
    assert client.post('/api/v1/face-game/boards/list?scope=all', json={}).json() == []


def test_list_ranks_match_face_boards_with_and_without_grid(client):
    with db.connect(True) as conn:
        for grid in (False, True):
            rules = game_boards.BoardRules(settings={'grid': grid})
            board = game_boards.board_for('face-game', rules, main.parse_people_publishers, main.date_bounds)
            game_boards.store_board(conn, board)
            for name, correct, cells in [('甲', 3, 12), ('乙', 3, 12), ('丙', 3, 13), ('丁', 0, 2), ('戊', 0, 1)]:
                fixture_sql(conn, 'INSERT INTO game_records VALUES(%s,%s,%s,%s,0,5,%s)', (board.id, name, correct, cells, '2026-11-28T00:00:00Z'))
    for name, direct, grid in [('乙', 1, 1), ('丙', 1, 3), ('丁', 4, 4), ('戊', 4, 4)]:
        boards = client.post('/api/v1/face-game/boards/list', json={'nickname': name}).json()
        assert {item['settings']['grid']: item['my_rank'] for item in boards} == {False: direct, True: grid}


def test_board_lists_sort_equal_populations_by_latest_record(client):
    rules = game_boards.BoardRules()
    with db.connect(True) as conn:
        for board, seconds in [('a', [10, 20]), ('b', [1, 30]), ('c', [40])]:
            fixture_sql(conn, 'INSERT INTO game_boards VALUES(%s,%s,%s,%s)', (board, 'face-game', jsonb(rules.settings.model_dump()), jsonb(rules.filters.model_dump())))
            for second in seconds:
                fixture_sql(conn, 'INSERT INTO game_records VALUES(%s,%s,1,1,0,1,%s)', (board, str(second), f'2026-11-28T00:00:{second:02d}Z'))
    for scope in ['filters', 'all']:
        boards = client.post(f'/api/v1/face-game/boards/list?scope={scope}', json={}).json()
        assert [board['id'] for board in boards] == ['b', 'a', 'c']
