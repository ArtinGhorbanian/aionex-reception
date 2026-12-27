"""Real account, CSRF, role boundaries and revocation with isolated SQLite data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.auth import AuthFailure, ITERATIONS, OperatorAccounts, receptionist_allowed
from salon.config import Config
from tests.auth_helper import manager_headers, TEST_MANAGER_PASSWORD


RECEPTION_PASSWORD = 'isolated reception phrase 2026'


class OperatorAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.temp.name), offline=True)
        self.app = create_app(self.config)
        self.client = TestClient(self.app)
        self.accounts = self.app.state.accounts
        self.store = self.app.state.store

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def login(self, client, role, password):
        state = client.get('/api/bootstrap').json()
        return client.post('/api/auth/login', json={'role': role, 'password': password},
            headers={'X-CSRF-Token': state['csrf_token']})

    def receptionist(self):
        headers = manager_headers(self.client)
        response = self.client.post('/api/auth/receptionist-password', headers=headers,
            json={'current_password': TEST_MANAGER_PASSWORD, 'password': RECEPTION_PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        client = TestClient(self.app)
        self.addCleanup(client.close)
        response = self.login(client, 'receptionist', RECEPTION_PASSWORD)
        self.assertEqual(response.status_code, 200, response.text)
        return client, {'X-CSRF-Token': response.json()['csrf_token']}, headers

    def test_workspace_routes_before_fetching_private_scripts(self):
        def redirect(client, path, target):
            result = client.get(path, follow_redirects=False)
            self.assertEqual(result.status_code, 307)
            self.assertEqual(result.headers['location'], target)
            self.assertEqual(result.headers['cache-control'], 'no-store')
            self.assertNotIn('deposits.js', result.text)

        for path in ('/', '/manager/'):
            redirect(self.client, path, '/signin')
        redirect(self.client, '/receptionist/', '/signin?role=receptionist')
        self.assertIn('signinForm', self.client.get('/').text)
        guest, _, _ = self.receptionist()
        for path in ('/', '/manager/'):
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 200)
            self.assertIn('deposits.js', response.text)
            redirect(guest, path, '/receptionist/')
        redirect(self.client, '/receptionist/', '/')
        self.assertIn('/receptionist/script.js', guest.get('/receptionist/').text)
        self.accounts.set_receptionist('different isolated passphrase')
        redirect(guest, '/receptionist/', '/signin?role=receptionist')

    def test_unauthenticated_bootstrap_is_minimal_and_api_is_locked(self):
        self.store.update_settings({'phone': '02111111111', 'address': 'private salon address'})
        result = self.client.get('/api/bootstrap')
        self.assertEqual(set(result.json()), {'csrf_token', 'auth', 'instance_id', 'runtime'})
        self.assertEqual(result.json()['runtime'], {'offline': True, 'telegram_running': False})
        self.assertTrue(result.json()['auth']['setup_required'])
        self.assertFalse(result.json()['auth']['authenticated'])
        self.assertNotIn('02111111111', result.text)
        for route in ('/api/customers', '/api/settings', '/api/overview', '/api/system/health', '/api/live-chats'):
            self.assertEqual(self.client.get(route).status_code, 401, route)
        self.assertEqual(result.headers['cache-control'], 'no-store')

    def test_setup_requires_csrf_and_does_not_accept_a_supplied_role(self):
        state = self.client.get('/api/bootstrap').json()
        self.assertEqual(self.client.post('/api/auth/setup', json={'password': TEST_MANAGER_PASSWORD}).status_code, 403)
        headers = {'X-CSRF-Token': state['csrf_token']}
        self.assertEqual(self.client.post('/api/auth/setup', headers=headers,
            json={'password': TEST_MANAGER_PASSWORD, 'role': 'manager'}).status_code, 422)
        self.assertTrue(self.accounts.status()['setup_required'])
        manager_headers(self.client)
        self.assertFalse(self.accounts.status()['setup_required'])

    def test_setup_cannot_replace_an_existing_manager_and_hash_is_salted(self):
        headers = manager_headers(self.client)
        response = self.client.post('/api/auth/setup', headers=headers,
            json={'password': 'a different manager passphrase'})
        self.assertEqual(response.status_code, 400)
        self.accounts.set_receptionist(TEST_MANAGER_PASSWORD)
        with self.store.connection() as db:
            rows = db.execute('SELECT role,password_hash,salt,iterations FROM operator_accounts ORDER BY role').fetchall()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]['salt'], rows[1]['salt'])
        self.assertNotEqual(rows[0]['password_hash'], rows[1]['password_hash'])
        for row in rows:
            self.assertEqual(row['iterations'], ITERATIONS)
            self.assertNotIn(TEST_MANAGER_PASSWORD, str(dict(row)))

    def test_setup_is_atomic_for_two_simultaneous_calls(self):
        def setup(password):
            try:
                return self.accounts.setup(password)['role']
            except ValueError:
                return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(setup, ['first valid manager password', 'second valid manager password']))
        self.assertEqual(sorted(result), ['manager', 'rejected'])

    def test_login_rotates_cookie_and_logout_revokes_authenticated_session(self):
        anonymous = self.client.get('/api/bootstrap')
        old_cookie = self.client.cookies.get('salon_session')
        headers = manager_headers(self.client)
        authenticated_cookie = self.client.cookies.get('salon_session')
        self.assertNotEqual(old_cookie, authenticated_cookie)
        self.assertEqual(self.client.get('/api/settings').status_code, 200)
        result = self.client.post('/api/auth/logout', headers=headers, json={})
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()['auth']['authenticated'])
        with TestClient(self.app) as stale:
            stale.cookies.set('salon_session', authenticated_cookie)
            self.assertEqual(stale.get('/api/settings').status_code, 401)
        self.assertEqual(self.client.get('/api/settings').status_code, 401)

    def test_new_cookie_and_app_restart_do_not_reset_failed_login_limit(self):
        manager_headers(self.client)
        for _ in range(5):
            with TestClient(self.app) as client:
                self.assertEqual(self.login(client, 'manager', 'wrong password').status_code, 401)
        second = OperatorAccounts(self.store)
        with self.assertRaises(AuthFailure) as error:
            second.authenticate('manager', TEST_MANAGER_PASSWORD)
        self.assertGreater(error.exception.retry_after, 0)
        with patch('salon.auth.time.time', return_value=__import__('time').time() + 301):
            self.assertEqual(second.authenticate('manager', TEST_MANAGER_PASSWORD)['role'], 'manager')

    def test_password_change_revokes_other_sessions_and_requires_old_password(self):
        headers = manager_headers(self.client)
        with TestClient(self.app) as other:
            manager_headers(other)
            rejected = self.client.post('/api/auth/change-password', headers=headers,
                json={'current_password': 'incorrect', 'password': 'a changed valid manager password'})
            self.assertEqual(rejected.status_code, 401)
            result = self.client.post('/api/auth/change-password', headers=headers,
                json={'current_password': TEST_MANAGER_PASSWORD, 'password': 'a changed valid manager password'})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.client.get('/api/settings').status_code, 200)
            self.assertEqual(other.get('/api/settings').status_code, 401)

    def test_receptionist_cannot_call_manager_routes_even_with_valid_csrf(self):
        client, headers, _ = self.receptionist()
        paths = [('/api/settings', 'GET'), ('/api/settings', 'PUT'), ('/api/overview', 'GET'),
            ('/api/integrations', 'GET'), ('/api/system/health', 'GET'), ('/api/system/backups', 'POST'),
            ('/api/chat', 'POST'), ('/api/voice/session', 'POST'), ('/api/knowledge', 'GET'),
            ('/api/services', 'POST'), ('/api/staff', 'POST'), ('/api/telegram/start', 'POST'),
            ('/api/auth/setup', 'POST'), ('/api/auth/receptionist-password', 'POST'),
            ('/api/auth/receptionist-disable', 'POST'), ('/api/desk/closures', 'POST'),
            ('/api/desk/closures/1', 'DELETE'), ('/api/desk/audit', 'GET')]
        for path, method in paths:
            if path == '/api/auth/setup':
                # Public setup is independently one-time and cannot escalate.
                response = client.post(path, headers=headers, json={'password': RECEPTION_PASSWORD})
                self.assertEqual(response.status_code, 400)
            else:
                response = client.request(method, path, headers=headers, json={})
                self.assertEqual(response.status_code, 403, (path, response.text))

    def test_receptionist_financial_redaction_and_payment_mutation_guard(self):
        client, headers, _ = self.receptionist()
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        self.store.upsert_service({'id': 'haircut', 'name': 'کوتاهی', 'price_toman': 500000})
        start = (self.store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        customer = self.store.upsert_customer('مشتری تست', '09123456789')
        appointment = self.store.create_appointment(customer['id'], 'haircut', start.isoformat())
        self.store.update_appointment(appointment['id'], paid_amount_toman=321000)
        listing = client.get('/api/appointments').json()
        self.assertEqual(len(listing), 1)
        self.assertNotIn('paid_amount_toman', listing[0])
        self.assertEqual(listing[0]['price_toman'], 500000)
        self.assertNotIn('revenue_toman', client.get('/api/reception/overview').text)
        self.assertNotIn('total_paid_toman', client.get('/api/customers').text)
        for payment in ({'amount': 0}, {'paid_amount_toman': 0}, {'paid_amount_toman': None}):
            self.assertEqual(client.patch('/api/appointments/' + str(appointment['id']), json=payment, headers=headers).status_code, 403)
        result = client.patch('/api/appointments/' + str(appointment['id']), json={'status': 'confirmed'}, headers=headers)
        self.assertEqual(result.status_code, 403, result.text)
        self.assertTrue(listing[0]['manager_only_edit'])
        self.assertEqual(self.store.get_appointment(appointment['id'])['paid_amount_toman'], 321000)

    def test_receptionist_cannot_rewrite_completed_visit_but_manager_can(self):
        client, headers, manager = self.receptionist()
        customer = self.store.upsert_customer('آزمون حفاظت مراجعه')
        past = (self.store.now() - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        appointment = self.store.create_appointment(customer['id'], 'haircut', past.isoformat(), allow_past=True)
        path = '/api/appointments/' + str(appointment['id'])
        self.assertEqual(client.patch(path, json={'status':'completed'}, headers=headers).status_code, 200)
        for changes in ({'status':'cancelled'}, {'notes':'rewrite'}):
            self.assertEqual(client.patch(path, json=changes, headers=headers).status_code, 403)
        self.assertEqual(self.store.get_appointment(appointment['id'])['status'], 'completed')
        self.assertEqual(self.client.patch(path, json={'notes':'manager correction'}, headers=manager).status_code, 200)

    def test_receptionist_bootstrap_does_not_expose_models_or_private_settings(self):
        client, _, _ = self.receptionist()
        result = client.get('/api/bootstrap').json()
        self.assertEqual(result['auth']['role'], 'receptionist')
        self.assertNotIn('integrations', result)
        self.assertNotIn('cancellation_policy', result['settings'])
        self.assertIn('salon_name', result['settings'])
        self.assertEqual(client.get('/api/live-chats').status_code, 200)

    def test_receptionist_reset_and_disable_revoke_existing_sessions(self):
        client, _, headers = self.receptionist()
        reset = self.client.post('/api/auth/receptionist-password', headers=headers,
            json={'current_password': TEST_MANAGER_PASSWORD, 'password': 'new reception password 2026'})
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(client.get('/api/appointments').status_code, 401)
        result = self.login(client, 'receptionist', 'new reception password 2026')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.post('/api/auth/receptionist-disable', headers=headers, json={}).status_code, 200)
        self.assertEqual(client.get('/api/appointments').status_code, 401)
        self.assertFalse(self.accounts.status()['receptionist_configured'])

    def test_permission_patterns_are_exact(self):
        for path in ('/api/desk/waitlist', '/api/desk/closures', '/api/appointments'):
            self.assertTrue(receptionist_allowed('GET', path))
        for method, path in (('GET', '/api/settings'), ('GET', '/api/appointments/../settings'),
                             ('PUT', '/api/desk/waitlist'), ('POST', '/api/desk/closures')):
            self.assertFalse(receptionist_allowed(method, path))

    def test_local_recovery_revokes_manager_only_and_has_no_http_endpoint(self):
        client, _, headers = self.receptionist()
        self.accounts.recover_manager_locally('recovered manager password 2026')
        self.assertEqual(self.client.get('/api/settings').status_code, 401)
        self.assertEqual(client.get('/api/appointments').status_code, 200)
        self.assertEqual(self.login(self.client, 'manager', 'recovered manager password 2026').status_code, 200)
        self.assertEqual(self.client.post('/api/auth/recover', json={},
            headers={'X-CSRF-Token': self.client.get('/api/bootstrap').json()['csrf_token']}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
