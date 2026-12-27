"""Offline regressions for the public demo's manager workflows."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import threading
import tempfile
import unittest

from fastapi.testclient import TestClient
from public_demo.app import create_app, COOKIE
from public_demo.config import DemoConfig


class DebugBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = DemoConfig(data_dir=Path(self.temp.name) / 'demo-state')
        self.app = create_app(self.config)
        self.client = TestClient(self.app, base_url='https://aionex-ai.com')
        result = self.client.get('/demo/api/bootstrap')
        self.headers = {'x-csrf-token': result.json()['csrf_token'], 'Origin': 'https://aionex-ai.com'}
        self.tenant = self.app.state.registry.resolve(self.client.cookies.get(COOKIE))

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def post(self, path, body):
        return self.client.post('/demo/api/' + path, json=body, headers=self.headers)

    def tomorrow(self):
        return (self.tenant.store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()

    def test_failed_booking_does_not_create_a_customer_or_lead(self):
        body = {'customer_name': 'Rejected booking', 'phone': '09123456789',
                'service_id': 'missing-service', 'start_at': self.tomorrow()}
        response = self.post('appointments', body)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get('/demo/api/customers').json(), [])
        self.assertEqual(self.client.get('/demo/api/leads').json(), [])

    def test_conflicting_booking_does_not_rename_existing_customer(self):
        body = {'customer_name': 'Original name', 'phone': '09123456789',
                'service_id': 'haircut', 'start_at': self.tomorrow()}
        first = self.post('appointments', body)
        self.assertEqual(first.status_code, 200, first.text)
        second = self.post('appointments', {**body, 'customer_name': 'Uncommitted name'})
        self.assertEqual(second.status_code, 400)
        self.assertEqual(self.client.get('/demo/api/customers').json()[0]['name'], 'Original name')
        self.assertEqual(len(self.client.get('/demo/api/appointments').json()), 1)

    def test_existing_service_can_be_edited_at_record_limit(self):
        for i in range(35):
            self.tenant.store.upsert_service({'id': 'extra-' + str(i), 'name': 'Extra ' + str(i), 'duration_minutes': 60})
        response = self.post('services', {'id': 'haircut', 'name': 'Edited haircut', 'duration_minutes': 90, 'active': False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['active'])
        self.assertEqual(response.json()['duration_minutes'], 90)
        self.assertEqual(self.post('services', {'name': 'Above cap'}).status_code, 429)

    def test_existing_staff_can_be_edited_at_record_limit(self):
        for i in range(19):
            self.tenant.store.upsert_staff({'id': 'extra-' + str(i), 'name': 'Extra ' + str(i)})
        response = self.post('staff', {'id': 'demo-staff', 'name': 'Edited staff', 'active': False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['active'])
        self.assertEqual(self.post('staff', {'name': 'Above cap'}).status_code, 429)

    def test_customer_upsert_at_limit_updates_without_adding_a_row(self):
        # Use a small isolated app to exercise the actual configured cap.
        self.client.close()
        small = replace(self.config, data_dir=Path(self.temp.name) / 'small-state', max_records=2)
        self.app = create_app(small)
        self.client = TestClient(self.app, base_url='https://aionex-ai.com')
        bootstrap = self.client.get('/demo/api/bootstrap').json()
        self.headers['x-csrf-token'] = bootstrap['csrf_token']
        one = self.post('customers', {'name': 'First', 'phone': '09123456789'})
        self.assertEqual(one.status_code, 200, one.text)
        self.assertEqual(self.post('customers', {'name': 'Second', 'phone': '09123456780'}).status_code, 200)
        updated = self.post('customers', {'name': 'Edited', 'phone': '+989123456789'})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()['id'], one.json()['id'])
        self.assertEqual(len(self.client.get('/demo/api/customers').json()), 2)
        self.assertEqual(self.post('customers', {'name': 'Third'}).status_code, 429)

    def test_all_bounded_customers_are_visible_in_manager_and_leads(self):
        for i in range(205):
            self.tenant.store.upsert_customer('Test customer ' + str(i))
        self.assertEqual(len(self.client.get('/demo/api/customers').json()), 205)
        self.assertEqual(len(self.client.get('/demo/api/leads').json()), 205)

    def test_shell_and_code_always_revalidate_after_deployment(self):
        for path in ('/', '/app.js', '/style.css', '/demo.js', '/demo.css'):
            with self.subTest(path=path):
                response = self.client.get('/demo' + path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['cache-control'], 'no-cache')
                self.assertIn('etag', response.headers)

    def test_inactive_staff_does_not_prevent_cancelling_existing_reservation(self):
        body = {'customer_name': 'Test customer', 'phone': '09123456789', 'staff_id': 'demo-staff',
                'service_id': 'haircut', 'start_at': self.tomorrow()}
        created = self.post('appointments', body)
        self.assertEqual(created.status_code, 200, created.text)
        path = '/demo/api/appointments/' + str(created.json()['id'])
        self.post('staff', {'id': 'demo-staff', 'name': 'Disabled', 'active': False})
        edited = self.client.patch(path, json={'notes': 'History correction'}, headers=self.headers)
        self.assertEqual(edited.status_code, 200, edited.text)
        cancelled = self.client.patch(path, json={'status': 'cancelled'}, headers=self.headers)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()['status'], 'cancelled')
        self.assertEqual(self.client.patch(path, json={'status': 'confirmed'}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.patch(path, json={'start_at': self.tomorrow()}, headers=self.headers).status_code, 404)

    def test_bot_failed_final_confirmation_does_not_create_phantom_customer(self):
        store, assistant = self.tenant.store, self.tenant.assistant
        keeper = store.upsert_customer('Already reserved', '09123456780')
        store.create_appointment(keeper['id'], 'haircut', self.tomorrow())
        key = 'customer:telegram:1234'
        state = {'booking': {'name': 'Rejected customer', 'phone': '09123456789',
                           'service_id': 'haircut', 'service_name': 'Haircut',
                           'start_at': self.tomorrow(), 'request_id': 'race-at-confirm', 'step': 'confirm'}}
        service = next(item for item in store.list_services() if item['id'] == 'haircut')
        assistant._booking_preview(key, state, service)
        result = assistant._commit_booking(key, state, 1234)
        self.assertIn('قابل ثبت نیست', result['answer'])
        self.assertEqual(len(store.list_customers()), 1)
        self.assertIsNone(store.get_customer_by_telegram(1234))

    def test_atomic_connection_is_thread_local_and_rolls_back(self):
        store = self.tenant.store
        ready, observed = threading.Event(), threading.Event()
        def failed_transaction():
            with self.assertRaisesRegex(ValueError, 'rollback fixture'):
                with store.atomic():
                    store.upsert_customer('Uncommitted private row')
                    ready.set()
                    self.assertTrue(observed.wait(3))
                    raise ValueError('rollback fixture')
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(failed_transaction)
            self.assertTrue(ready.wait(3))
            try:
                # A concurrent reader must not reuse the first thread's handle.
                self.assertEqual(store.list_customers(), [])
            finally:
                observed.set()
            task.result(timeout=3)
        self.assertEqual(store.list_customers(), [])
        store.upsert_customer('Committed after rollback')
        self.assertEqual(len(store.list_customers()), 1)


if __name__ == '__main__':
    unittest.main()
