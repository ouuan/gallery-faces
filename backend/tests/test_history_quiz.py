from postgres_fixture import fixture_sql
import time
from datetime import date

import pytest
from fastapi import HTTPException

from app import db, game_rooms, main, photo_draw
from test_face_game import add_face, seed
from test_photo_draw import photo
from test_workflows import client


ROOMS = '/api/v1/history-quiz/rooms'


def test_cropped_question_uses_matching_visible_faces_and_dates(client):
    with db.connect(True) as conn:
        target = seed(conn)
        add_face(conn, target, 2)
        ignored = add_face(conn, target, 2)
        fixture_sql(conn, "UPDATE faces SET ignored=true,box=ARRAY[8,8,8,8] WHERE id=%s", (ignored,))
        photo(conn, faces=False, date='2020-01-01T12:00:00Z')
    for people in ('', '2'):
        question = main.draw_history_room_question(game_rooms.GameFilters(people=people, include_no_faces=True),
                                                   None, game_rooms.RoomSettings(cropped=True))
        assert question['image_id'] == target and question['first_date'] == question['last_date']
        assert question['box'] != [8, 8, 8, 8]
        if people:
            assert question['box'] == [1, 2, 3, 4]


def test_personal_date_result_survives_later_questions_and_upload(client, monkeypatch):
    with db.connect(True) as conn:
        for day in ('01', '08', '10'):
            photo(conn, date=f'2026-01-{day}T12:00:00Z')
    monkeypatch.setattr(photo_draw, 'draw', lambda *args, **kwargs: [(2, 2)])
    host = client.post(ROOMS, json={'nickname': '甲', 'settings': {'round_limit': 4}}).json()
    path = f"{ROOMS}/{host['code']}"
    def join(name):
        return client.post(path + '/join', json={'nickname': name}).json()
    guest, spectator = join('乙'), join('丙')
    view = client.get(path, headers={'X-Room-Token': host['token']}).json()
    def act(who, action, **fields):
        nonlocal view
        response = client.post(path + '/actions', headers={'X-Room-Token': who['token']}, json={
            'action': action, 'stage': view['stage'], 'match_id': view['match_id'], **fields})
        assert response.status_code == 200, response.text
        view = response.json()
    def upload(who):
        return client.post(f"/api/v1/history-quiz/matches/{view['match_id']}/score", json={}, headers={'X-Room-Token': who['token']})
    act(host, 'start'); act(host, 'force_start'); act(spectator, 'finish')
    act(host, 'image_loaded'); act(guest, 'image_loaded')
    act(guest, 'answer', guess_date='2026-01-07'); act(guest, 'finish')
    assert view['players'][1]['settlement'] == 'pending' and upload(guest).status_code == 409
    game_rooms.rooms.clear()
    act(host, 'answer', guess_date='2026-01-03')
    assert view['history']['closest'] == [2] and view['history']['scores']['2'] == 1
    assert view['players'][1]['settled_rounds'] == 1 and view['players'][1]['settlement'] == 'settled'
    result = upload(guest).json()
    assert (result['deviation'], result['rounds']) == (14.5, 4)
    assert upload(spectator).json()['deviation'] == 18
    act(host, 'ready'); act(host, 'image_loaded'); act(host, 'answer', guess_date='2026-01-08')
    assert view['history']['total_deviations'] == {'1': 5, '2': 1, '3': 0}
    assert [player['settled_rounds'] for player in view['players']] == [2, 1, 0]
    assert all(player['unanswered'] == 0 for player in view['players'])
    assert upload(guest).json() == result | {'updated': False}

    act(host, 'finish')
    original = client.get(path, headers={'X-Room-Token': guest['token']}).json()
    act(host, 'restart'); act(spectator, 'restart'); act(host, 'start'); act(host, 'force_start')
    game_rooms.rooms.clear()
    reviewing = client.get(path, headers={'X-Room-Token': guest['token']}).json()
    assert reviewing['result']['history'] == original['history']
    assert reviewing['result']['match_id'] == original['match_id'] and set(reviewing['history']['scores']) == {'1', '3'}
    now = game_rooms.clock()
    monkeypatch.setattr(game_rooms, 'clock', lambda: now + game_rooms.RETENTION - 10)
    client.get(path, headers={'X-Room-Token': guest['token']}).raise_for_status()
    monkeypatch.setattr(game_rooms, 'clock', lambda: now + game_rooms.RETENTION + 10)
    game_rooms.cleanup(); game_rooms.rooms.clear()
    restored = client.get(path, headers={'X-Room-Token': guest['token']}).json()
    assert restored['result']['history'] == original['history']
    archived_score = f"/api/v1/history-quiz/matches/{original['match_id']}/score"
    assert client.post(archived_score, headers={'X-Room-Token': guest['token']}, json={}).json() == result | {'updated': False}


@pytest.mark.parametrize('finish_at', ['first_loading', 'reveal', 'next_answer', 'failed_draw'])
def test_early_upload_counts_half_the_date_span_per_unsettled_question(client, monkeypatch, finish_at):
    with db.connect(True) as conn:
        for day in ('01', '08', '10'):
            photo(conn, date=f'2026-01-{day}T12:00:00Z')
    monkeypatch.setattr(photo_draw, 'draw', lambda *args, **kwargs: [(2, 2)])
    member = client.post(ROOMS, json={'solo': True, 'settings': {'round_limit': 4}}).json()
    path = f"{ROOMS}/{member['code']}"
    headers = {'X-Room-Token': member['token']}
    view = client.get(path, headers=headers).json()
    def act(action, **fields):
        nonlocal view
        response = client.post(path + '/actions', headers=headers, json={
            'action': action, 'stage': view['stage'], 'match_id': view['match_id'], **fields})
        assert response.status_code == 200, response.text
        view = response.json()
    if finish_at != 'first_loading':
        act('image_loaded'); act('answer', guess_date='2026-01-07')
        assert view['history']['total_deviations']['1'] == 1
        if finish_at == 'failed_draw':
            monkeypatch.setattr(photo_draw, 'draw', lambda *args, **kwargs: [])
            act('ready')
            assert view['phase'] == 'waiting'
        elif finish_at == 'next_answer':
            act('ready'); act('image_loaded')
    game_rooms.rooms.clear()
    act('finish')
    assert view['players'][0]['eligible'] and view['history']['range_days'] == 9
    assert view['history']['day_counts'] == ({} if finish_at == 'first_loading' else {'-1': 1})
    score = client.post(f"/api/v1/history-quiz/matches/{view['match_id']}/score", headers=headers, json={'nickname': '甲'})
    assert score.status_code == 200, score.text
    expected = 18 if finish_at == 'first_loading' else 14.5
    assert (score.json()['deviation'], score.json()['rounds']) == (expected, 4)
    result = client.post('/api/v1/history-quiz/boards/current', json={'settings': {'round_limit': 4}}).json()
    assert result['records'][0]['deviation'] == expected


def test_quiz_only_filters_first_public_source(client, monkeypatch):
    def draw(last_group=None, **filters):
        previous = {'group_id': last_group} if last_group is not None else None
        return main.draw_history_room_question(game_rooms.GameFilters(**filters), previous, game_rooms.RoomSettings())

    def assert_empty(**filters):
        with pytest.raises(HTTPException) as error:
            draw(**filters)
        assert error.value.status_code == 404

    assert_empty()
    try:
        with monkeypatch.context() as patch:
            patch.setenv('TZ', 'America/New_York')
            time.tzset()
            with db.connect(True) as conn:
                first = photo(conn, date='2026-03-08T04:59:00Z')
                photo(conn, group=first, author='bob', date='2026-03-08T04:59:00Z')
                photo(conn, group=first, author='bob', date='2026-07-01T12:00:00Z')
                other_image = photo(conn, date='2026-03-09T04:00:00Z')
                other = fixture_sql(conn, 'SELECT group_id FROM images WHERE id=%s', (other_image,)).fetchone()[0]
                photo(conn, author='carol', faces=False, date='2020-01-01T12:00:00Z')
            for params in ({'publishers': 'x:bob'}, {'start': '2026-07-01T00:00:00Z'}):
                assert client.get('/api/v1/gallery', params=params).json()['total'] == 1
                assert_empty(**params)
            result = draw(publishers='x:alice', last_group=other)
            assert (result['group_id'], result['correct_date'], result['first_date'], result['last_date']) == (
                first, date(2026, 3, 7), date(2026, 3, 7), date(2026, 3, 9))
            only = draw(start='2026-03-09T04:00:00Z')
            assert only['first_date'] == only['last_date'] == only['correct_date'] == date(2026, 3, 9)
            assert_empty(end='2026-03-08T04:59:00Z')
            assert draw(include_no_faces=True)['first_date'] == date(2020, 1, 1)
    finally:
        time.tzset()


def test_history_room_midpoint_timeout_backfill_and_reconnect(client, monkeypatch):
    with db.connect(True) as conn:
        for day in ('01', '08', '10'):
            photo(conn, date=f'2026-01-{day}T12:00:00Z')
    monkeypatch.setattr(photo_draw, 'draw', lambda *args, **kwargs: [(2, 2)])
    now = [100.0]
    monkeypatch.setattr(game_rooms, 'clock', lambda: now[0])
    member = client.post(ROOMS, json={'nickname': '甲', 'settings': {'continue_seconds': 0, 'answer_seconds': 3}}).json()
    path = f"{ROOMS}/{member['code']}"
    def headers(member):
        return {'X-Room-Token': member['token']}
    def join(name):
        return client.post(path + '/join', json={'nickname': name}).json()
    def read(who):
        response = client.get(path, headers=headers(who))
        response.raise_for_status()
        return response.json()
    def act(who, action, status=200, view=None, **fields):
        if view is None:
            view = read(who)
        response = client.post(path + '/actions', headers=headers(who), json={'action': action, 'stage': view['stage'], 'match_id': view['match_id'], **fields})
        assert response.status_code == status, response.text
        return response.json()

    def preload(*members):
        view = read(member)
        for participant in members:
            view = act(participant, 'image_loaded', view=view)
        return view

    guest = join('乙')
    act(member, 'start')
    act(guest, 'start_ready')
    assert client.get(path.replace('history-quiz', 'face-game'), headers=headers(member)).status_code == 404
    for round_number in range(1, 5):
        view = preload(member, guest)
        if round_number == 4:
            late = join('丙')
            view = read(late)
            assert view['history']['total_deviations']['3'] == 9
            assert view['history']['scores']['3'] == 0
            view = act(late, 'answer', view=view, guess_date='2026-01-08')
        act(member, 'answer', 422, view=view, guess_date='2026-01-11')
        act(member, 'answer', view=view, guess_date='2026-01-07')
        game_rooms.rooms.clear()
        act(member, 'answer', 409, guess_date='2026-01-08')
        pending = read(guest)
        assert pending['history']['closest'] is None
        assert pending['source_photo'] is pending['history']['correct_date'] is pending['history']['guesses'] is None
        assert 'correct_date' not in pending['history']['photo'] and pending['history']['my_guess'] is None
        now[0] += 3
        revealed = read(guest)
        assert revealed['history']['settled'] == round_number
        assert revealed['history']['closest'] == ([3] if round_number == 4 else [1])
        assert revealed['history']['guesses'] == ({'1': '2026-01-07', '3': '2026-01-08'} if round_number == 4 else {'1': '2026-01-07'})
        assert revealed['history']['total_deviations']['1'] == round_number
        assert revealed['history']['total_deviations']['2'] == 3 * round_number
        act(guest, 'draft', 409, view=revealed)
        view = act(member, 'ready', view=revealed)
        view = act(guest, 'ready', view=view)
        if round_number == 4:
            act(late, 'ready', view=view)
    preload(member, guest, late)
    for _ in range(2):
        view = read(late)
        assert view['round'] == 5 and view['players'][2]['playing']
        assert view['history']['total_deviations']['3'] == 9 and view['players'][2]['unanswered'] == 3
    act(late, 'answer', guess_date='2026-01-05')
    act(member, 'answer', guess_date='2026-01-08')
    result = act(guest, 'answer', guess_date='2026-01-05')
    assert result['history']['total_deviations'] == {'1': 4, '2': 15, '3': 12}
    assert result['players'][2]['unanswered'] == 3
    assert result['history']['scores'] == {'1': 4, '2': 0, '3': 1}
    for who in (member, guest, late):
        act(who, 'ready')
    preload(member, guest, late)
    act(member, 'answer', guess_date='2026-01-07')
    act(guest, 'answer', guess_date='2026-01-09')
    now[0] += 3
    tied = read(late)['history']
    assert tied['closest'] == [1, 2] and tied['scores'] == {'1': 4.5, '2': 0.5, '3': 1}
    for who in (member, guest, late):
        act(who, 'ready')
    preload(member, guest, late)
    now[0] += 3
    view = read(guest)
    empty = view['history']
    assert empty['closest'] == [] and empty['scores'] == tied['scores']
    for who in (member, guest, late):
        view = act(who, 'finish', view=view)
    restarted = act(member, 'restart', view=view)
    assert restarted['history']['settled'] == 0 and not any(restarted['history']['total_deviations'].values())
    assert restarted['history']['closest'] is None and not any(restarted['history']['scores'].values())
