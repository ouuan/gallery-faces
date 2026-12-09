from postgres_fixture import fixture_sql
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import db, game_rooms
from test_face_game import seed
from test_workflows import client


BASE = '/api/v1/face-game/rooms'


def test_face_game_requires_two_distinct_people(client):
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(1,'甲')")
    for people in ('', '1', '1,1', '1-2'):
        response = client.post(BASE, json={'nickname': '甲', 'filters': {'people': people}})
        assert response.status_code == 422 and response.json()['detail'] == '请至少选择两位人物'
    with db.connect(True) as conn:
        fixture_sql(conn, "INSERT INTO people(id,name) VALUES(2,'乙')")
    for people in ('', '1-2'):
        assert client.post(BASE, json={'nickname': '甲', 'filters': {'people': people}}).status_code == 201


@pytest.fixture
def match(client, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(game_rooms, 'clock', lambda: now[0])
    monkeypatch.setattr('app.photo_draw.random.random', lambda: 1)
    with db.connect(True) as conn:
        seed(conn)
    member = client.post(BASE, json={'nickname': '甲', 'settings': {'grid': False}, 'filters': {'people': '1,2'}}).json()
    path = f"{BASE}/{member['code']}"
    credentials = [member['token']]
    match_id = client.get(path, headers={'X-Room-Token': member['token']}).json()['match_id']

    def join(name):
        response = client.post(path + '/join', json={'nickname': name})
        assert response.status_code == 201
        credentials.append(response.json()['token'])

    def preload(view):
        if view.get('phase') == 'loading' and not view['grid']:
            for player in view['players']:
                if player['online'] and player['playing']:
                    view = client.post(path + '/actions', headers={'X-Room-Token': credentials[player['id'] - 1]},
                                       json={'action': 'image_loaded', 'stage': view['stage'], 'match_id': view['match_id']}).json()
        return view

    def state(who=0):
        view = client.get(path, headers={'X-Room-Token': credentials[who]}).json()
        if view.get('phase') == 'loading' and not view['grid']:
            preload(view)
            return client.get(path, headers={'X-Room-Token': credentials[who]}).json()
        return view

    def act(action, who=0, status=200, stage=None, *, skip_preparation=True, **fields):
        nonlocal match_id
        if 'settings' in fields:
            fields['settings'].setdefault('grid', False)
        if stage is None:
            stage = state(who)['stage']
        response = client.post(path + '/actions', headers={'X-Room-Token': credentials[who]},
                               json={'action': action, 'stage': stage, 'match_id': match_id, **fields})
        assert response.status_code == status, response.text
        view = response.json()
        if action == 'restart' and status == 200:
            match_id = view['match_id']
        if action == 'start' and skip_preparation and view.get('phase') == 'preparing':
            return act('force_start', who, stage=view['stage'])
        if view.get('phase') == 'loading' and not view['grid']:
            preload(view)
            return state(who)
        return view

    join('乙')
    return join, state, act, now


def test_preparation_membership_and_recovery(match):
    join, state, act, now = match
    pending = act('start', skip_preparation=False)
    assert pending['round'] == 0 and pending['photo'] is None and pending['remaining'] == 30
    assert [player['ready'] for player in pending['players']] == [True, False]
    now[0] += 7
    join('丙')
    act('force_start', 1, status=403)
    act('start_ready', 2); act('start_ready', 2)
    game_rooms.rooms.clear()
    recovered = state(2)
    assert recovered['phase'] == 'preparing' and recovered['remaining'] == 23
    assert [player['ready'] for player in recovered['players']] == [True, False, True]
    act('leave'); result = state(1)
    assert result['host'] == 2 and result['phase'] == 'answer' and result['round'] == 1
    assert all(not player['ready'] for player in result['players'])


def test_preparation_timeout_and_stale_confirmations(match):
    _, state, act, now = match
    pending = act('start', skip_preparation=False)
    now[0] += 29
    assert state(1)['remaining'] == 1
    now[0] += 1
    result = state()
    assert result['round'] == 1 and all(player['playing'] for player in result['players'])
    for action, who in [('force_start', 0), ('start_ready', 1)]:
        assert act(action, who, stage=pending['stage'])['stage'] == result['stage']
    assert act('answer', 1, choice=1)['players'][1]['answered']


def test_preparation_cancelled_when_one_remains(match):
    join, _, act, now = match
    act('start', skip_preparation=False)
    now[0] += 10
    lobby = act('leave', 1)
    assert lobby['phase'] == 'lobby' and lobby['remaining'] is None and not lobby['players'][0]['ready']
    join('丙')
    assert act('start', skip_preparation=False)['remaining'] == 30
    assert act('start_ready', 2)['round'] == 1


def test_filter_changes_are_validated_before_start(match):
    _, state, act, _ = match
    original = state()
    act('settings', 1, status=403, filters={})
    act('settings', status=422, filters={'people': '1'})
    act('settings', status=400, settings={'cropped': False}, filters={'start': 'invalid'})
    assert state()['filters'] == original['filters'] and state()['settings'] == original['settings']
    act('settings', filters={'publishers': 'x:absent'})
    assert state(1)['filters']['publishers'] == 'x:absent'
    assert act('start')['phase'] == 'waiting'
    act('settings', status=409, filters={})


def fail_draw(*args):
    raise game_rooms.HTTPException(404, '没有符合条件的题目')


def test_two_guests_retry_the_same_stage_once(client, match, monkeypatch):
    join, state, act, _ = match
    join('丙')
    room = game_rooms.rooms[state()['code']]
    with monkeypatch.context() as patch:
        patch.setattr(room, 'draw', fail_draw)
        waiting = act('start')
    assert waiting['phase'] == 'waiting'

    def retry(player):
        return client.post(f'{BASE}/{room.code}/actions', headers={'X-Room-Token': player.token},
                           json={'action': 'start', 'stage': waiting['stage'], 'match_id': waiting['match_id']})

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(retry, [room.players[2], room.players[3]]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert state()['round'] == 1


def test_settled_guest_can_retry_without_rejoining_round(match, monkeypatch):
    _, state, act, now = match
    first = act('start')
    act('answer', choice=1); act('answer', 1, choice=1); act('finish', 1)
    with monkeypatch.context() as patch:
        patch.setattr(game_rooms.rooms[first['code']], 'draw', fail_draw)
        waiting = act('ready')
    assert waiting['phase'] == 'waiting'
    frozen = waiting['players'][1]
    assert frozen['settlement'] == 'settled' and frozen['eligible']
    now[0] += 31
    assert act('start', 1, status=409)['detail'] == '在线人数不足'
    state(0)
    second = act('start', 1)
    assert second['round'] == 2 and second['phase'] == 'answer' and not second['players'][1]['playing']
    act('answer', choice=1); act('finish')
    player = state()['players'][1]
    assert (player['settled_rounds'], player['public_correct']) == (frozen['settled_rounds'], frozen['public_correct']) == (1, 1)


@pytest.mark.parametrize('single_life', [True, False])
def test_members_return_independently_to_same_room(match, single_life):
    _, state, act, _ = match
    act('settings', settings={'single_life': single_life, 'cropped': True, 'continue_seconds': 17})
    first = act('start')
    act('restart', status=409)
    act('answer', choice=1); act('answer', 1, choice=2)
    act('draft'); act('submit', suggested_person_id=2); act('vote', 1, support=True)
    if single_life:
        act('ready'); finished = act('ready', 1)
    else:
        act('finish'); finished = act('finish', 1)
    assert finished['phase'] == 'finished'
    lobby = act('restart', 1)
    assert lobby['phase'] == 'lobby' and lobby['host'] == 1 and lobby['result'] is None
    assert [member['id'] for member in lobby['players'] if member['viewing_result']] == [1]
    assert state()['result']['players'] == finished['players']
    assert act('restart', stage=finished['stage'], match_id=finished['match_id'])['match_id'] == lobby['match_id']
    new = act('start')
    assert new['phase'] == 'answer' and new['round'] == 1 and new['stage'] > finished['stage']
    assert new['settings'] == first['settings'] and new['filters'] == first['filters'] and new['code'] == first['code']
    assert new['proposal'] is new['tallies'] is new['accepted'] is None and not new['ending']
    assert state(1)['me'] == 2
    for player in new['players']:
        assert player['playing'] and not any(player[key] for key in ('correct', 'wrong', 'unanswered', 'eliminated', 'ready', 'answered'))
    act('restart', stage=finished['stage'], status=409)
    act('finish', match_id=first['match_id'], status=409)
    act('answer', 1, stage=first['stage'], choice=1, status=409)
    act('answer', 1, choice=1)


@pytest.mark.parametrize('automatic', [False, True])
def test_round_limit_finishes_after_last_reveal(match, automatic):
    _, state, act, now = match
    act('settings', status=422, settings={'round_limit': -1})
    act('settings', settings={'round_limit': 2, 'continue_seconds': 5 if automatic else 0})
    assert act('start')['round'] == 1
    for number in (1, 2):
        act('answer', choice=1)
        assert act('answer', 1, choice=2)['phase'] == 'reveal'
        if number == 2:
            act('draft'); act('submit', suggested_person_id=2)
            assert act('vote', 1, support=True)['accepted']
        if automatic:
            assert act('ready')['phase'] == 'reveal'
            now[0] += 5
            after = state()
        else:
            act('ready'); after = act('ready', 1)
        assert after['phase'] == ('answer' if number == 1 else 'finished')
        assert after['round'] == 2
    act('restart'); act('restart', 1); new = act('start')
    assert new['round'] == 1 and new['settings']['round_limit'] == 2


def test_reveal_waits_after_deadline_until_someone_is_ready(match):
    join, state, act, now = match
    act('start'); act('answer', choice=1); reveal = act('answer', 1, choice=2)
    now[0] += 10
    expired = state()
    assert expired['phase'] == 'reveal' and expired['remaining'] == 0
    assert expired['stage'] == reveal['stage'] and not any(player['ready'] for player in expired['players'])
    now[0] += 31
    join('丙')
    assert state(2)['phase'] == 'reveal'
    assert state(1)['phase'] == 'reveal'
    following = act('ready', stage=reveal['stage'])
    assert following['round'] == 2 and following['phase'] == 'answer'
    assert not any(player['ready'] for player in following['players'])


def test_restart_alone_reopens_lobby(match):
    join, state, act, _ = match
    act('start'); act('finish', 1); act('finish'); act('leave', 1)
    new = act('restart')
    assert new['phase'] == 'lobby' and new['round'] == 0 and new['photo'] is None
    assert [player['name'] for player in new['players']] == ['甲']
    join('乙'); assert act('start')['round'] == 1


@pytest.mark.parametrize('timeout,single_life,allow_late', [(True, False, True), (False, True, True), (False, False, False)])
def test_reviewers_skip_start_and_keep_results(match, timeout, single_life, allow_late):
    join, state, act, now = match
    join('丙'); act('start'); act('finish'); act('finish', 1); previous = act('finish', 2)
    with ThreadPoolExecutor(2) as pool:
        lobbies = list(pool.map(lambda who: act('restart', who, stage=previous['stage'], match_id=previous['match_id']), (0, 1)))
    assert lobbies[0]['match_id'] == lobbies[1]['match_id'] != previous['match_id']
    act('settings', settings={'single_life': single_life, 'allow_late_join': allow_late})
    act('start', skip_preparation=False)
    if timeout:
        now[0] += 25
        for who in range(3):
            state(who)
        now[0] += 5
    else:
        act('force_start')
    game_rooms.rooms.clear()
    spectator = state(2)
    assert spectator['phase'] == 'answer' and {player['id'] for player in spectator['players']} == {1, 2}
    assert spectator['result']['match_id'] == previous['match_id'] and spectator['result']['settings'] == previous['settings']
    assert spectator['result']['players'] == previous['players']
    act('finish', 2, status=403); act('answer', 2, choice=1, status=403)
    if allow_late and not single_life:
        joined = act('join_match', 2)
        assert joined['result'] is None and joined['players'][-1]['playing']
    else:
        act('join_match', 2, status=409)
        act('finish'); act('finish', 1)
        assert state(2)['result']['match_id'] == previous['match_id']
        act('restart', 2)
        assert state(2)['result'] is None and state()['result']['match_id'] == spectator['match_id']


def test_reviewers_receive_next_invitation_after_cancel_and_host_transfer(match):
    join, state, act, now = match
    join('丙'); act('start'); act('finish'); act('finish', 1); previous = act('finish', 2)
    act('restart'); pending = act('start', skip_preparation=False)
    act('force_start', status=409)
    now[0] += 25
    for who in range(3):
        state(who)
    now[0] += 5
    assert state()['phase'] == 'lobby' and state(1)['result']['match_id'] == previous['match_id']
    act('restart', 2); again = act('start', skip_preparation=False)
    assert again['stage'] > pending['stage']
    act('leave'); reviewer = state(1)
    assert reviewer['host'] == reviewer['me'] and not any(player['ready'] for player in reviewer['players'])
    act('force_start', 1, status=403)
    assert act('start_ready', 1)['result'] is None
    assert act('start_ready', 2)['round'] == 1


def test_shared_round_feedback_and_reconnect(match):
    join, state, act, now = match
    act('start', 1, status=403)
    question = act('start')
    assert question['settings'] == game_rooms.RoomSettings(grid=False).model_dump()
    assert question['photo'] == state(1)['photo']
    assert set(question['photo']) == {'box', 'width', 'height', 'choices', 'image_url'}
    assert question['answer_name'] is question['correct_choice'] is question['source_photo'] is None
    act('answer', choice=1)
    pending = state(1)
    assert pending['players'][0]['correct'] == 0 and pending['tallies'] is None
    act('answer', status=409, choice=2)
    result = act('answer', 1, choice=2)
    join('丙')
    act('answer', 2, status=403, choice=1)
    result = state()
    assert result['phase'] == 'reveal' and result['correct_choice'] == 1
    assert result['source_photo'] == {'group_id': 1, 'image_id': 1}
    assert [player['correct'] for player in result['players']] == [1, 0, 0]
    assert [player['wrong'] for player in result['players']] == [0, 1, 0]
    assert not any(player['unanswered'] for player in result['players'])
    act('ready', 1)
    now[0] += 4
    assert act('draft')['remaining'] == 90
    now[0] += 20
    act('ready', 1, status=409)
    assert act('cancel')['remaining'] == 10
    draft = act('draft', 1)
    vote = act('submit', 1, suggested_person_id=2, content='看脸型')
    assert vote['phase'] == 'vote' and vote['proposal']['content'] == '看脸型'
    act('submit', 1, stage=draft['stage'], status=409, suggested_person_id=2)
    act('vote', 2, status=403, support=True)
    final = act('vote', support=True)
    assert final['accepted'] and final['correct_choice'] == 2
    assert final['tallies'] == result['tallies']
    assert [player['correct'] for player in state(1)['players']] == [0, 1, 0]
    assert [player['wrong'] for player in state(1)['players']] == [1, 0, 0]
    assert final['remaining'] == 10 and not any(player['ready'] for player in final['players'])
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM feedback').fetchone()[0] == 1
        assert fixture_sql(conn, 'SELECT person_id FROM faces').fetchone()[0] == 1
    act('ready')
    assert act('ready', 1)['phase'] == 'answer'
    assert state(2)['players'][2]['playing']
    assert act('finish')['phase'] == 'answer'
    act('finish', 2)
    assert act('finish', 1)['phase'] == 'finished'


@pytest.mark.parametrize(('proposal', 'choice', 'void'), [({'suggested_person_id': 7}, None, False), ({'not_face': True}, None, True), ({}, None, True)])
def test_vote_effect_and_pending_finish(match, proposal, choice, void):
    _, _, act, _ = match
    act('start'); act('answer', choice=1); act('answer', 1, choice=None)
    act('draft'); act('submit', **proposal)
    assert act('finish')['phase'] == 'vote'
    final = act('vote', 1, support=True)
    assert final['phase'] == 'reveal' and final['void'] == void and final['correct_choice'] == choice
    assert final['players'][0]['settlement'] == 'settled' and final['players'][0]['eligible']
    assert [player['correct'] for player in final['players']] == [0, int(not void)]
    assert [player['wrong'] for player in final['players']] == [int(not void), 0]


@pytest.mark.parametrize('reject', [True, False])
def test_deadlines_and_host_transfer(match, reject):
    _, state, act, now = match
    act('start'); act('answer', choice=1)
    now[0] += 15
    assert state()['phase'] == 'reveal'
    act('draft'); now[0] += 90
    assert state(1)['remaining'] == 10
    assert state(1)['host'] == 2
    state()
    act('draft'); act('submit', not_face=True)
    if reject:
        result = act('vote', 1, support=False)
    else:
        now[0] += 30
        result = state(1)
    assert result['accepted'] is False and result['players'][0]['correct'] == 1
    assert result['players'][1]['unanswered'] == 1 and result['players'][1]['wrong'] == 0
    state(); state(1)
    assert act('ready')['phase'] == 'reveal'
    now[0] += 10
    assert state(1)['round'] == 2


@pytest.mark.parametrize('seconds', [0, 17])
@pytest.mark.parametrize('ending', ['cancel', 'draft_timeout', 'vote', 'vote_timeout'])
def test_feedback_ends_with_full_room_countdown(match, seconds, ending):
    _, state, act, now = match
    act('settings', settings={'continue_seconds': seconds})
    act('start'); act('answer', choice=1); act('answer', 1, choice=2)
    now[0] += 7
    act('draft')
    if ending == 'cancel':
        result = act('cancel')
    elif ending == 'draft_timeout':
        now[0] += 90
        result = state()
    else:
        act('submit', not_face=True)
        if ending == 'vote':
            result = act('vote', 1, support=True)
        else:
            now[0] += 30
            result = state()
    assert result['phase'] == 'reveal' and result['remaining'] == (seconds or None)
    assert state(1)['remaining'] == (seconds or None)
    assert act('ready')['phase'] == 'reveal'
    now[0] += seconds - 1 if seconds else 20
    assert state()['round'] == 1
    now[0] += 1
    assert state()['round'] == (2 if seconds else 1)


@pytest.mark.parametrize('order', [(0, 1), (1, 0)])
def test_same_name_players_keep_the_best_score_in_either_order(client, match, order):
    _, state, act, _ = match
    act('settings', settings={'round_limit': 8, 'continue_seconds': 0})
    act('rename', 1, nickname='   ', status=422)
    act('rename', nickname='明' * 25, status=422)
    act('rename', 1, status=422)
    act('rename', nickname='小明')
    lobby = act('rename', 1, nickname=' 小明 ', target_id=1)
    assert [(player['id'], player['name']) for player in lobby['players']] == [(1, '小明'), (2, '小明')]
    act('start')
    renamed = act('rename', 1, stage=lobby['stage'], nickname='新名字')
    assert [member['name'] for member in renamed['players']] == ['小明', '新名字']
    for index in range(8):
        act('answer', choice=1 if index < 6 else 2)
        reveal = act('answer', 1, choice=1)
        if index >= 6:
            assert {(item['player_id'], item['nickname']) for item in reveal['tallies']} == {(1, '小明'), (2, '新名字')}
        act('ready'); act('ready', 1)
    result = state()
    assert [(player['name'], player['public_correct']) for player in result['players']] == [('小明', 6), ('新名字', 8)]
    path = f"/api/v1/face-game/matches/{result['match_id']}/score"
    for index in order:
        player = game_rooms.rooms[result['code']].players[index + 1]
        response = client.post(path, headers={'X-Room-Token': player.token}, json={'nickname': '小明'} if index else {})
        assert response.status_code == 200 and response.json()['nickname'] == '小明'
        assert client.post(path, headers={'X-Room-Token': player.token}, json={'nickname': '其他名字'}).status_code == 409
    board = client.post('/api/v1/face-game/boards/current', json={'settings': result['settings'], 'filters': result['filters']}).json()
    assert [(row['nickname'], row['correct']) for row in board['records']] == [('小明', 8)]
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM game_uploads WHERE match_id=%s', (result['match_id'],)).fetchone()[0] == 2


def test_capacity_visibility_and_expiry(client, match):
    join, state, act, now = match
    view = state()
    path = f"{BASE}/{view['code']}"
    assert client.get(path, headers={'X-Room-Token': 'not-a-member'}).status_code == 403
    join('甲')
    for index in range(9):
        join(str(index))
    assert client.post(path + '/join', json={'nickname': '满'}).status_code == 409
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE faces SET ignored=true')
    assert act('start')['phase'] == 'waiting'
    now[0] += game_rooms.RETENTION + 1
    assert state()['detail'] == '房间不存在或已失效'


def test_lobby_kick_revokes_old_seat_and_allows_rejoin(client, match):
    join, state, act, _ = match
    act('kick', 1, status=403, target_id=1)
    for target in (1, 99, None):
        act('kick', status=422, target_id=target)
    lobby = state()
    assert len(act('kick', target_id=2)['players']) == 1
    game_rooms.rooms.clear()
    assert state(1)['detail'] == '你已被房主移出房间'
    assert act('start', 1, status=403, stage=lobby['stage'])['detail'] == '你已被房主移出房间'
    join('乙')
    assert state(2)['me'] == 3
    act('start'); act('kick', target_id=3, status=409)
    assert state(1)['detail'] == '你已被房主移出房间'


def test_start_and_kick_share_the_lobby_lock(client, match):
    _, state, _, _ = match
    view = state()
    headers = {'X-Room-Token': game_rooms.rooms[view['code']].players[1].token}
    def send(action):
        return client.post(f"{BASE}/{view['code']}/actions", headers=headers, json={
            'action': action, 'stage': view['stage'], 'match_id': view['match_id'], 'target_id': 2}).status_code
    with ThreadPoolExecutor(2) as pool:
        start, kick = pool.map(send, ('start', 'kick'))
    assert (start, kick, state()['phase']) in ((200, 409, 'preparing'), (409, 200, 'lobby'))
    assert len(state()['players']) == (2 if start == 200 else 1)


def test_lone_player_continues_to_limit_after_unanswered_finish(match):
    _, state, act, _ = match
    act('settings', settings={'round_limit': 2})
    act('start')
    settled = act('finish', 1)['players'][1]
    assert settled['settlement'] == 'settled' and settled['settled_rounds'] == 0 and settled['eligible']
    act('answer', 1, choice=1, status=403)
    for _ in range(2):
        act('answer', choice=1); act('ready')
    assert state()['phase'] == 'finished' and state()['players'][0]['correct'] == 2
    assert state()['players'][1] == settled


def test_tallies_exclude_unanswered_but_include_none(match):
    join, state, act, now = match
    join('丙'); join('丁')
    act('start'); act('answer', choice=None); act('answer', 1, choice=None); act('answer', 2, choice=2)
    assert state(3)['tallies'] is None
    now[0] += 15
    counts = {item['choice']: (item['count'], item['nickname']) for item in state(3)['tallies']}
    assert counts == {2: (1, '丙'), None: (2, None)}


def test_late_join_can_answer_without_extending_deadline(match):
    join, state, act, now = match
    act('start'); now[0] += 4
    join('丙')
    assert state(2)['remaining'] == 11
    assert act('answer', 2, choice=1)['choice'] == 1


def load_grid(act, count=2):
    for who in range(count):
        view = act('image_loaded', who)
    assert view['phase'] == 'answer'
    return view


def test_grid_waits_for_online_players_or_five_seconds(match):
    join, state, act, now = match
    act('settings', settings={'grid': True})
    pending = act('start')
    assert pending['phase'] == 'loading' and pending['remaining'] == 5
    assert all(pending[key] is None for key in ('answer_name', 'source_photo', 'correct_choice', 'tallies'))
    act('image_loaded'); act('image_loaded')
    now[0] += 4.75
    join('丙')
    assert act('image_loaded', 1)['phase'] == 'loading'
    act('answer', status=409, choice=1)
    assert state(2)['grid']['elapsed'] == 0
    now[0] += 0.75
    assert state()['grid']['elapsed'] == 0.5
    assert act('image_loaded', 2, stage=pending['stage'])['phase'] == 'answer'
    assert act('answer', 2, choice=1)['grid']['correct_cells'] == 2


def test_grid_wait_ends_when_unready_player_leaves(match):
    _, state, act, now = match
    act('settings', settings={'grid': True}); act('start'); act('image_loaded')
    now[0] += 2
    act('leave', 1)
    assert state()['phase'] == 'answer' and state()['grid']['elapsed'] == 0


def test_preview_exposes_only_public_room_details_without_joining(client, match):
    _, state, act, _ = match
    act('settings', settings={'answer_seconds': 33, 'allow_late_join': False})
    started = act('start')
    path = f"{BASE}/{started['code']}/preview"
    assert client.get(path).json() == dict(phase='answer', members=2, settings=started['settings'], filters=started['filters'])
    assert state()['version'] == started['version']
    assert client.get(path.replace('face-game', 'history-quiz')).status_code == 404


def test_closed_room_allows_lobby_join_and_member_reconnect(client, match):
    join, state, act, _ = match
    act('settings', settings={'grid': True, 'allow_late_join': False})
    join('丙'); act('start')
    response = client.post(f"{BASE}/{state()['code']}/join", json={'nickname': '丁'})
    assert response.status_code == 409 and '不允许中途加入' in response.json()['detail']
    act('leave', 2)
    assert state(2)['players'][2]['online']


def test_room_polls_checkpoint_each_active_player(match, monkeypatch):
    _, state, _, now = match
    writes = []
    persist = game_rooms.persist

    def record(room, **options):
        persist(room, **options)
        writes.append(room.version)

    monkeypatch.setattr(game_rooms, 'persist', record)
    version = state()['version']
    now[0] += 1
    state(1)
    assert not writes
    now[0] += game_rooms.PRESENCE_CHECKPOINT_SECONDS
    state(); state()
    assert writes == [version]
    state(1); state(1)
    assert writes == [version, version]
    now[0] += 31
    updated = state()
    assert not updated['players'][1]['online'] and writes[-1] == updated['version'] > version
    recovered = state(1)
    assert recovered['players'][1]['online'] and writes[-1] == recovered['version'] > updated['version']


def test_unchanged_room_stays_available_while_database_writer_is_busy(match):
    _, state, _, now = match
    view = state()
    room = game_rooms.rooms[view['code']]
    saved = room.saved_seen.copy()
    now[0] += game_rooms.PRESENCE_CHECKPOINT_SECONDS
    with db.connect() as writer:
        fixture_sql(writer, 'SELECT id FROM game_matches WHERE id=%s FOR UPDATE', (room.match_id,))
        assert state() == view and room.saved_seen == saved
    now[0] += 2
    assert state() == view and room.saved_seen[view['me']] == now[0]


def test_full_poll_capacity_still_allows_snapshot(client, match, monkeypatch):
    _, state, _, _ = match
    view = state()
    path = f"{BASE}/{view['code']}"
    headers = {'X-Room-Token': game_rooms.rooms[view['code']].players[1].token}
    monkeypatch.setattr(game_rooms, 'polls', 32)
    busy = client.get(path, params={'after': view['version']}, headers=headers)
    assert busy.status_code == 503 and int(busy.headers['Retry-After']) > 0
    fallback = client.get(path, params={'after': view['version']}, headers=headers | {'X-Room-Poll-Fallback': 'snapshot'})
    assert fallback.status_code == 200 and fallback.json() == view
    assert game_rooms.polls == 32
    assert client.get(path, headers=headers).json()['me'] == view['me']


def test_grid_round_privacy_timing_and_rescore(match):
    join, state, act, now = match
    act('settings', settings={'grid': True, 'grid_size': 5, 'grid_seconds': 0.5, 'continue_seconds': 0})
    act('start'); first = load_grid(act)
    assert not first['settings']['single_life'] and first['remaining'] == 27.5
    assert sorted(first['grid']['order']) == list(range(25))
    assert first['grid']['correct_cells'] is None
    now[0] += 0.499
    for choice in (None, 1):
        assert act('answer', status=409, choice=choice)['detail'] == '首格揭示后才能作答'
    assert state()['players'] == first['players'] and not state()['grid']['wrong_choices']
    now[0] += 0.001
    wrong = act('answer', choice=None)
    assert wrong['grid']['wrong_choices'] == [None] and wrong['players'][0]['wrong'] == 1
    assert state()['grid'] == wrong['grid']
    other = state(1)
    assert other['version'] == first['version'] and other['players'] == first['players']
    assert not other['grid']['wrong_choices'] and other['tallies'] is None
    act('answer', status=409, choice=None)
    now[0] += 0.5
    join('丙'); assert state(2)['grid']['order'] == first['grid']['order']
    act('answer', 2, choice=2); act('answer', 1, choice=2)
    now[0] += 20
    assert state()['phase'] == 'answer'
    result = act('answer', choice=1)
    def scores(view):
        return [(player['correct'], player['wrong'], player['correct_cells']) for player in view['players']]
    assert scores(result) == [(1, 1, 25), (0, 1, 0), (0, 1, 0)]
    assert result['grid']['correct_cells'] == 25
    assert {item['choice']: (item['count'], item['nickname']) for item in result['tallies']} == {
        None: (1, '甲'), 2: (2, None), 1: (1, '甲')}
    act('answer', 1, stage=first['stage'], status=409, choice=1)
    act('draft'); act('submit', suggested_person_id=2); act('vote', 1, support=True)
    corrected = act('vote', 2, support=True)
    assert corrected['tallies'] == result['tallies'] and not corrected['void']
    assert scores(corrected) == [(0, 1, 0), (0, 0, 0), (1, 0, 2)]
    assert corrected['grid']['correct_cells'] == 2
    act('ready'); act('ready', 1); act('ready', 2)
    load_grid(act, 3)
    now[0] += 0.5
    act('answer', choice=None)
    assert act('finish')['players'][0]['settlement'] == 'pending'
    act('finish', 1)
    assert scores(act('finish', 2)) == [(0, 2, 0), (0, 0, 0), (1, 0, 2)]
    assert scores(act('restart')) == [(0, 0, 0)] * 3


@pytest.mark.parametrize('proposal', [{'suggested_person_id': 2}, {'not_face': True}])
def test_grid_void_round_restores_all_previous_statistics(match, proposal):
    _, _, act, now = match
    act('settings', settings={'grid': True, 'continue_seconds': 0})
    act('start'); load_grid(act); now[0] += 0.5
    act('answer', 1, choice=2); previous = act('answer', choice=1)
    act('ready'); act('ready', 1)
    load_grid(act)
    now[0] += 0.5
    act('answer', choice=None); original = act('answer', 1, choice=1)
    act('draft'); act('submit', **proposal); corrected = act('vote', 1, support=True)
    assert corrected['void'] and corrected['tallies'] == original['tallies']
    assert corrected['grid']['correct_cells'] is None
    for before, after in zip(previous['players'], corrected['players'], strict=True):
        assert all(before[key] == after[key] for key in ('correct', 'wrong', 'correct_cells'))


def test_partial_grid_deadline_and_score(match):
    _, _, act, now = match
    for invalid in (0, 10):
        act('settings', settings={'grid': True, 'grid_size': 3, 'grid_cells': invalid}, status=422)
    act('settings', settings={'grid': True, 'grid_size': 3, 'grid_cells': 2, 'grid_seconds': 0.5})
    act('start'); first = load_grid(act)
    order = first['grid']['order']
    assert len(order) == len(set(order)) == 2 and set(order) <= set(range(9))
    assert first['remaining'] == 16
    now[0] += 0.5
    act('give_up', status=409)
    now[0] += 0.5
    act('give_up')
    now[0] += 10
    assert act('answer', 1, choice=1)['grid']['correct_cells'] == 2


def test_grid_give_up_waits_for_full_grid_and_all_players(match):
    _, state, act, now = match
    act('settings', settings={'grid': True, 'grid_size': 2, 'grid_seconds': 0.5, 'continue_seconds': 0})
    act('start'); load_grid(act); now[0] += 1.999
    act('give_up', status=409)
    act('answer', choice=2)
    now[0] += 0.001
    pending = act('give_up')
    assert pending['phase'] == 'answer' and pending['grid']['gave_up']
    assert state()['grid']['gave_up'] and not state(1)['grid']['gave_up']
    act('give_up', status=409); act('answer', choice=1, status=409)
    result = act('give_up', 1)
    assert result['phase'] == 'reveal' and result['correct_choice'] == 1 and not result['void']
    assert result['grid']['correct_cells'] is None
    assert [(player['correct'], player['wrong']) for player in result['players']] == [(0, 1), (0, 0)]
    act('ready'); following = act('ready', 1)
    assert following['round'] == 2 and not following['grid']['gave_up']


@pytest.mark.parametrize('last_action', ['answer', 'leave'])
def test_grid_give_up_does_not_block_other_players(match, last_action):
    _, _, act, now = match
    act('settings', settings={'grid': True, 'grid_size': 2})
    act('start'); load_grid(act); now[0] += 2
    act('give_up')
    result = act(last_action, 1, **({'choice': 1} if last_action == 'answer' else {}))
    assert result['phase'] == 'reveal' and not result['void']
    assert result['grid']['correct_cells'] == (4 if last_action == 'answer' else None)


def test_grid_competing_correct_answers_score_once(match):
    _, _, act, now = match
    act('settings', settings={'grid': True})
    act('start'); start = load_grid(act)
    now[0] += 0.25
    def submit(who):
        try:
            return act('answer', who, stage=start['stage'], choice=1)['phase']
        except AssertionError as error:
            assert '已抢先答对' in str(error)
            return 'stale'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, (0, 1))) == ['reveal', 'stale']
    players = act('finish')['players']
    assert sum(player['correct'] for player in players) == 1
    assert all(player['correct_cells'] == player['correct'] for player in players)


def test_grid_winner_repeating_answer_receives_current_state(match):
    _, _, act, now = match
    act('settings', settings={'grid': True})
    act('start'); start = load_grid(act)
    now[0] += 0.25
    reveal = act('answer', 1, stage=start['stage'], choice=1)
    assert act('answer', 1, stage=start['stage'], choice=1) == reveal
    assert act('answer', 1, stage=start['stage'], choice=2, status=409)['detail'] == '你已答对，本题不能再作答'


def test_grid_life_only_eliminates_attempted_wrong_answer(match):
    join, state, act, now = match
    join('丙')
    act('settings', settings={'grid': True, 'single_life': True, 'grid_size': 2, 'grid_seconds': 0.5, 'answer_seconds': 3})
    start = act('start'); load_grid(act, 3)
    now[0] += 2
    act('answer', choice=2); act('give_up', 1)
    game_rooms.rooms.clear()
    assert state()['remaining'] == 3
    now[0] += 3
    players = state()['players']
    assert [player['eliminated'] for player in players] == [True, False, False]
    act('finish'); act('finish', 1); act('finish', 2); again = act('restart')
    assert again['match_id'] != start['match_id']
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM game_matches WHERE code=%s', (start['code'],)).fetchone()[0] == 2


@pytest.mark.parametrize('last_action', ['correct', 'wrong', 'timeout'])
def test_grid_life_last_survivor_chases_leader(match, last_action):
    _, state, act, now = match
    act('settings', settings={'grid': True, 'single_life': True, 'continue_seconds': 0, 'grid_size': 2})
    act('start')
    for _ in range(2):
        load_grid(act); now[0] += 1
        act('answer', choice=1); act('ready'); act('ready', 1)
    load_grid(act); now[0] += 1
    act('answer', choice=2)
    assert act('answer', 1, choice=1)['grid_gap'] == 1
    act('ready'); act('ready', 1); game_rooms.rooms.clear()
    assert state(1)['grid_gap'] == 1
    act('image_loaded', 1); now[0] += 1
    act('give_up', 1, status=409)
    assert not state(1)['grid']['gave_up']
    if last_action in ('correct', 'wrong'):
        act('answer', 1, choice=1 if last_action == 'correct' else 2)
    else:
        now[0] += 15
    reveal = state(1)
    assert reveal['phase'] == 'reveal' and not reveal['grid_gap']
    now[0] += 10
    assert state(1)['phase'] == 'reveal'
    final = act('ready', 1)
    assert final['phase'] == 'finished' and final['round'] == 4
    assert final['players'][1]['correct'] == (2 if last_action == 'correct' else 1)
    assert not any(player['eligible'] for player in final['players'])


@pytest.mark.parametrize('advance_before_finish', [False, True])
def test_face_early_finish_keeps_submitted_answers(client, match, advance_before_finish):
    _, state, act, _ = match
    start = act('start'); act('answer', choice=1); act('answer', 1, choice=1)
    if advance_before_finish:
        act('ready'); act('ready', 1); act('answer', choice=1)
    assert act('finish')['players'][0]['settlement'] == 'pending'
    game_rooms.rooms.clear()
    if advance_before_finish:
        act('answer', 1, choice=1)
    final = act('ready', 1)
    rounds = 2 if advance_before_finish else 1
    assert final['players'][0]['eligible'] and final['players'][0]['public_correct'] == rounds
    room = game_rooms.rooms[start['code']]
    response = client.post(f"/api/v1/face-game/matches/{final['match_id']}/score", json={},
                           headers={'X-Room-Token': room.players[1].token})
    assert response.status_code == 200 and response.json()['rounds'] == response.json()['correct'] == rounds
    act('answer', 1, choice=1); act('ready', 1)
    assert state()['players'][0] == final['players'][0]


def test_direct_life_winner_can_extend_public_streak(client, match, monkeypatch):
    join, state, act, _ = match
    join('丙')
    act('settings', settings={'single_life': True, 'continue_seconds': 0})
    start = act('start'); act('answer', choice=2); act('answer', 1, choice=1); act('answer', 2, choice=2)
    assert not state()['can_push_streak'] and state(1)['can_push_streak']
    act('push_streak', status=409); act('ready'); act('ready', 2)
    with monkeypatch.context() as patch:
        patch.setattr(game_rooms.rooms[start['code']], 'draw', fail_draw)
        assert act('push_streak', 1)['phase'] == 'waiting'
    game_rooms.rooms.clear()
    view = act('start', 1)
    assert view['phase'] == 'answer' and view['streak_winner'] == 2
    assert [player['eligible'] for player in view['players']] == [True, False, True]
    room = game_rooms.rooms[start['code']]
    def upload(who):
        return client.post(f"/api/v1/face-game/matches/{start['match_id']}/score", json={}, headers={'X-Room-Token': room.players[who].token})
    assert upload(1).json()['rounds'] == 1 and upload(2).status_code == 409
    act('leave'); act('answer', 1, choice=1); act('push_streak', 1)
    act('answer', 1, choice=2); final = act('ready', 1)
    assert final['phase'] == 'finished' and final['streak_winner'] == 2
    assert upload(3).json()['rounds'] == 1
    winner = upload(2).json()
    assert (winner['correct'], winner['rounds']) == (2, 3)


@pytest.mark.parametrize('winner', [0, 1])
def test_streak_winner_banks_after_failed_draw(client, match, monkeypatch, winner):
    _, state, act, _ = match
    opponent = 1 - winner
    act('settings', settings={'single_life': True, 'continue_seconds': 0})
    start = act('start')
    act('answer', winner, choice=1); act('answer', opponent, choice=2)
    room = game_rooms.rooms[start['code']]
    monkeypatch.setattr(room, 'draw', fail_draw)
    act('ready', opponent)
    assert act('push_streak', winner)['phase'] == 'waiting'
    assert act('start', opponent)['phase'] == 'waiting'
    assert act('start', winner)['phase'] == 'waiting'
    game_rooms.rooms.clear()
    assert act('finish', opponent)['phase'] == 'waiting'
    final = act('finish', winner)
    assert final['phase'] == 'finished' and state(winner)['players'][winner]['eligible']
    response = client.post(f"/api/v1/face-game/matches/{start['match_id']}/score", json={},
                           headers={'X-Room-Token': room.players[winner + 1].token})
    assert response.status_code == 200
    assert (response.json()['correct'], response.json()['rounds']) == (1, 1)


def test_correction_can_restore_room_life_but_never_public_streak(match):
    _, state, act, _ = match
    act('settings', settings={'single_life': True, 'continue_seconds': 0})
    act('start'); act('answer', choice=1); act('answer', 1, choice=1)
    act('ready'); act('ready', 1)
    act('answer', choice=2); act('answer', 1, choice=2)
    act('draft'); act('submit', suggested_person_id=2); act('vote', 1, support=True)
    act('ready'); act('ready', 1)
    game_rooms.rooms.clear()
    act('answer', choice=1); act('answer', 1, choice=2)
    act('ready'); final = act('ready', 1)
    assert final['phase'] == 'finished'
    assert [(player['correct'], player['public_correct'], player['eligible']) for player in state()['players']] == [(3, 1, True), (2, 1, True)]


def test_eliminated_host_can_bank_without_ending_survivors_streak(match):
    _, state, act, _ = match
    act('settings', settings={'single_life': True})
    act('start'); act('answer', choice=2); act('answer', 1, choice=1)
    assert act('finish')['phase'] == 'reveal' and state(1)['can_push_streak']
    assert act('push_streak', 1)['streak_winner'] == 2
    frozen = state()['players'][0]
    assert frozen['eligible'] and frozen['settled_rounds'] == 1
    act('answer', 1, choice=1)
    final = act('finish', 1)
    assert final['phase'] == 'finished' and final['streak_winner'] == 2
    assert final['players'][0] == frozen and final['players'][1]['public_correct'] == 2


def test_all_finish_during_vote_counts_votes_already_cast(match):
    join, _, act, _ = match
    join('丙')
    act('start'); act('answer', choice=1); act('answer', 1, choice=2); act('answer', 2, choice=2)
    act('draft'); act('submit', suggested_person_id=2); act('vote', 1, support=True)
    act('finish'); act('finish', 1); final = act('finish', 2)
    assert final['phase'] == 'finished' and final['accepted']
    assert [player['correct'] for player in final['players']] == [0, 1, 1]
    assert all(player['settled_rounds'] == 1 and player['public_correct'] == 0 for player in final['players'])


def test_single_life_spectators_and_locked_roster(client, match):
    join, state, act, now = match
    join('丙'); join('丁')
    act('settings', settings={'single_life': True})
    started = act('start')
    assert client.post(f"{BASE}/{started['code']}/join", json={'nickname': '迟到'}).status_code == 409
    act('answer', choice=1); act('answer', 1, choice=1); act('answer', 2, choice=2)
    now[0] += 15
    original = state()['players']
    assert [(player['correct'], player['wrong'], player['unanswered']) for player in original] == [(1, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
    assert act('ready')['phase'] == 'reveal'
    now[0] += 10
    players = state(2)['players']
    assert [player['playing'] for player in players] == [True, True, False, False]
    act('answer', 2, status=403, choice=1)
    act('answer', choice=1); act('answer', 1, choice=2)
    assert state(3)['players'][3]['unanswered'] == 1
    now[0] += 10
    assert state()['phase'] == 'reveal'
    final = act('ready')
    assert final['phase'] == 'finished' and final['round'] == 2
    assert [player['correct'] for player in final['players']] == [2, 1, 0, 0]


@pytest.mark.parametrize('surviving', [0, 1])
def test_single_life_final_feedback_can_restore_players(match, surviving):
    _, state, act, now = match
    act('settings', settings={'single_life': True, 'continue_seconds': 0})
    act('start'); act('answer', choice=1 if surviving else 2); act('answer', 1, choice=2)
    result = state(1)
    assert result['phase'] == 'reveal' and result['remaining'] == 10
    assert sum(not player['eliminated'] for player in result['players']) == surviving
    act('draft', 1); act('submit', 1, not_face=True); corrected = act('vote', support=True)
    assert corrected['remaining'] is None and not any(player['eliminated'] for player in corrected['players'])
    act('ready'); assert act('ready', 1)['round'] == 2
    now[0] += 15
    assert state()['phase'] == 'reveal'
    now[0] += 10
    assert state(1)['phase'] == 'reveal'
    final = act('ready', 1)
    assert final['phase'] == 'finished' and final['round'] == 2
    assert all(player['eliminated'] and player['unanswered'] == 1 and not player['correct'] for player in final['players'])


def test_stale_feedback_and_concurrent_commands(match):
    _, state, act, _ = match
    act('start'); act('answer', choice=1); act('answer', 1, choice=2)
    stage = act('draft')['stage']
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE faces SET revision=revision+1')
    act('submit', status=409, not_face=True)
    assert state()['phase'] == 'draft'
    with db.connect(True) as conn:
        fixture_sql(conn, 'UPDATE faces SET revision=revision-1')
    def submit():
        try:
            return act('submit', stage=stage, not_face=True)['phase']
        except AssertionError as error:
            assert '房间状态已更新' in str(error)
            return 'stale'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: submit(), range(2))) == ['stale', 'vote']
    with db.connect() as conn:
        assert fixture_sql(conn, 'SELECT count(*) FROM feedback').fetchone()[0] == 1
