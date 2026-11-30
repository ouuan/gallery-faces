import pytest


@pytest.fixture
def ready_accounts(client):
    for platform, cookies in [('x', 'auth_token=test'), ('instagram', 'sessionid=test')]:
        response = client.post('/api/v1/admin/accounts', data={
            'platform': platform, 'alias': platform, 'text': cookies, 'round_pause_minutes': 0,
        })
        assert response.status_code == 200
