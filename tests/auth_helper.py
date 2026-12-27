"""Authenticate test clients through the real, CSRF-protected setup/login API."""

TEST_MANAGER_PASSWORD = 'isolated manager test phrase 2026'


def manager_headers(client):
    bootstrap = client.get('/api/bootstrap')
    assert bootstrap.status_code == 200, bootstrap.text
    state = bootstrap.json()
    action = 'setup' if state['auth']['setup_required'] else 'login'
    payload = {'password': TEST_MANAGER_PASSWORD}
    if action == 'login':
        payload['role'] = 'manager'
    response = client.post('/api/auth/' + action, json=payload,
        headers={'X-CSRF-Token': state['csrf_token']})
    assert response.status_code == 200, response.text
    assert response.json()['auth']['role'] == 'manager'
    return {'X-CSRF-Token': response.json()['csrf_token']}


async def async_manager_headers(client):
    bootstrap = await client.get('/api/bootstrap')
    assert bootstrap.status_code == 200, bootstrap.text
    state = bootstrap.json()
    action = 'setup' if state['auth']['setup_required'] else 'login'
    payload = {'password': TEST_MANAGER_PASSWORD}
    if action == 'login':
        payload['role'] = 'manager'
    response = await client.post('/api/auth/' + action, json=payload,
        headers={'X-CSRF-Token': state['csrf_token']})
    assert response.status_code == 200, response.text
    assert response.json()['auth']['role'] == 'manager'
    return {'X-CSRF-Token': response.json()['csrf_token']}
