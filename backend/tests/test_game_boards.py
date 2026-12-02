from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from app import db, game_boards, game_rooms, main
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
    assert board('face-game', grid=True, grid_size=8).id != board('face-game', grid=True, grid_size=10).id
    assert board('face-game', grid_size=8, grid_cells=64).id == board('face-game', grid_size=8).id
    assert board('face-game', grid_size=8, grid_cells=32).id != board('face-game', grid_size=8).id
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
                                  deviation=0, recorded_at=datetime.fromisoformat('2026-11-29'))
    for grid in (False, True):
        board = game_boards.Board(id='test', game='face-game', settings=game_rooms.RoomSettings(grid=grid), filters=game_rooms.GameFilters())
        def rank(correct, cells, rounds):
            return game_boards.rank_key(board, record(correct, cells, rounds))
        assert rank(2, 9, 10) < rank(1, 1, 1)
        assert rank(2, 8, 2) == rank(2, 8, 10)
        assert (rank(2, 8, 2) < rank(2, 9, 2)) == grid
        assert (rank(2, 8, 2) == rank(2, 9, 2)) != grid


def test_upload_atomic_best_and_time_survive_cleanup(client, monkeypatch):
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
    with ThreadPoolExecutor(2) as pool:
        winners = list(pool.map(lambda match: upload(match).json(), [high, tie]))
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
        assert conn.execute('SELECT count(*) FROM game_matches').fetchone()[0] == 0
        record = conn.execute('SELECT * FROM game_records').fetchone()
        assert record['correct'] == 1 and datetime.fromisoformat(record['recorded_at']) == datetime.fromisoformat(winners[0]['recorded_at'])


def test_board_scopes_population_and_unrounded_history_ties(client):
    base = '/api/v1/history-quiz/boards/'
    rules = game_boards.BoardRules()
    first = game_boards.board_for('history-quiz', rules, main.parse_people_publishers, main.date_bounds)
    other = game_boards.board_for('history-quiz', game_boards.BoardRules(filters={'people': '1'}), main.parse_people_publishers, main.date_bounds)
    with db.connect(True) as conn:
        for board in [other, first]:
            conn.execute('INSERT INTO game_boards VALUES(?,?,?,?)', (board.id, board.game, board.settings.model_dump_json(), board.filters.model_dump_json()))
        for board, name, deviation, rounds, second in [(first, '甲', 20, 60, 10), (first, '乙', 1, 3, 21), (first, '丙', 34, 100, 1), (other, '甲', 1, 5, 10)]:
            conn.execute('INSERT INTO game_records VALUES(?,?,0,0,?,?,?)', (board.id, name, deviation, rounds, f'2026-11-28T00:00:{second:02d}Z'))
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
                conn.execute('INSERT INTO game_records VALUES(?,?,?,?,0,5,?)', (board.id, name, correct, cells, '2026-11-28T00:00:00Z'))
    for name, direct, grid in [('乙', 1, 1), ('丙', 1, 3), ('丁', 4, 4), ('戊', 4, 4)]:
        boards = client.post('/api/v1/face-game/boards/list', json={'nickname': name}).json()
        assert {item['settings']['grid']: item['my_rank'] for item in boards} == {False: direct, True: grid}


def test_board_lists_sort_equal_populations_by_latest_record(client):
    rules = game_boards.BoardRules()
    with db.connect(True) as conn:
        for board, seconds in [('a', [10, 20]), ('b', [1, 30]), ('c', [40])]:
            conn.execute('INSERT INTO game_boards VALUES(?,?,?,?)', (board, 'face-game', rules.settings.model_dump_json(), rules.filters.model_dump_json()))
            for second in seconds:
                conn.execute('INSERT INTO game_records VALUES(?,?,1,1,0,1,?)', (board, str(second), f'2026-11-28T00:00:{second:02d}Z'))
    for scope in ['filters', 'all']:
        boards = client.post(f'/api/v1/face-game/boards/list?scope={scope}', json={}).json()
        assert [board['id'] for board in boards] == ['b', 'a', 'c']


@pytest.mark.parametrize('game', ['face-game', 'history-quiz'])
def test_migrate_equivalent_boards_preserves_best_complete_record(client, game):
    rules = game_boards.BoardRules(filters={'people': '1'})
    board = game_boards.board_for(game, rules, main.parse_people_publishers, main.date_bounds)
    legacy_filters = rules.filters.model_copy(update={'match': 'all', 'include_no_faces': True})
    early = '2026-11-28T00:00:01Z'
    late = '2026-11-28T00:00:02Z'
    with db.connect(True) as conn:
        game_boards.store_board(conn, board)
        conn.execute('INSERT INTO game_boards VALUES(?,?,?,?)', ('legacy', game, board.settings.model_dump_json(), legacy_filters.model_dump_json()))
        conn.executemany('INSERT INTO game_records VALUES(?,?,?,?,?,?,?)', [
            (board.id, '甲', 2, 8, 8, 2, early), ('legacy', '甲', 2, 6, 6, 2, late),
            (board.id, '乙', 2, 6, 9, 3, late), ('legacy', '乙', 2, 6, 12, 4, early),
            (board.id, '丙', 1, 5, 5, 1, early), ('legacy', '丁', 1, 5, 5, 1, late)])
        conn.execute('INSERT INTO game_matches VALUES(?,?,?,?,?,?,?)', ('match', 'room', game, 1, 'finished', game_rooms.clock(), '{}'))
        conn.execute("INSERT INTO game_uploads VALUES('match',1,'乙')")
        conn.execute('UPDATE schema_version SET version=20')
    db.init()
    with db.connect(True) as conn:
        game_boards.merge_equivalent_boards(conn)
        assert [row[0] for row in conn.execute('SELECT id FROM game_boards')] == [board.id]
        assert tuple(conn.execute('SELECT * FROM game_uploads').fetchone()) == ('match', 1, '乙')
        assert {row[0]: tuple(row)[1:] for row in conn.execute('SELECT nickname,correct,cells,deviation,rounds,recorded_at FROM game_records')} == {
            '甲': (2, 6, 6, 2, late), '乙': (2, 6, 12, 4, early), '丙': (1, 5, 5, 1, early), '丁': (1, 5, 5, 1, late)}
    base = f'/api/v1/{game}/boards/'
    legacy = {'filters': legacy_filters.model_dump()}
    current = client.post(base + 'current', json=legacy).json()
    assert {item['nickname']: item['rank'] for item in current['records']} == {'甲': 1, '乙': 1, '丙': 3, '丁': 3}
    assert current['board']['id'] == board.id and current['board']['members'] == 4
    assert client.post(base + 'list', json=legacy).json() == [current['board'] | {'my_rank': None}]
