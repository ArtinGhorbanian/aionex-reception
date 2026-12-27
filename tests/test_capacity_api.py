"""The capacity contract crosses the real authentication and booking boundary."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.config import Config
from tests.auth_helper import manager_headers, TEST_MANAGER_PASSWORD


class CapacityAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data_dir=Path(self.temp.name), offline=True))
        self.client = TestClient(self.app)
        self.headers = manager_headers(self.client)
        self.store = self.app.state.store
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        self.store.upsert_staff({'id': 'a', 'name': 'متخصص الف'})
        self.store.upsert_staff({'id': 'b', 'name': 'متخصص ب'})

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def post(self, route, body):
        return self.client.post(route, json=body, headers=self.headers)

    def configure(self):
        result = self.post('/api/services', {'id': 'haircut', 'name': 'کوتاهی',
            'duration_minutes': 60, 'buffer_after_minutes': 30, 'allowed_staff_ids': ['a']})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_manager_capacity_contract_survives_old_client_partial_save(self):
        self.configure()
        response = self.post('/api/services', {'id': 'haircut', 'name': 'کوتاهی تازه'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()['buffer_after_minutes'], response.json()['allowed_staff_ids']), (30, ['a']))
        fresh = next(item for item in self.client.get('/api/services').json() if item['id'] == 'haircut')
        self.assertEqual(fresh['allowed_staff_ids'], ['a'])

    def test_dashboard_reviewed_price_is_checked_at_booking_commit(self):
        service = self.configure()
        snapshot = {key: service[key] for key in ('name','duration_minutes','price_toman','buffer_after_minutes','allowed_staff_ids')}
        day = (self.store.now()+timedelta(days=1)).replace(hour=10,minute=0,second=0,microsecond=0)
        body = {'customer_name':'آزمایش قیمت','phone':'09120000444','service_id':'haircut',
                'staff_id':'a','start_at':day.isoformat(),'expected_service':snapshot}
        self.store.upsert_service({'id':'haircut','name':service['name'],'price_toman':200000})
        rejected = self.post('/api/appointments',body)
        self.assertEqual(rejected.status_code,400,rejected.text)
        self.assertEqual(len(self.store.list_appointments(day=day.date())),0)
        body['expected_service']['price_toman']=200000
        accepted=self.post('/api/appointments',body)
        self.assertEqual(accepted.status_code,200,accepted.text)
        self.assertEqual(accepted.json()['price_toman'],200000)

    def test_buffer_accepts_only_integer_range_and_staff_must_exist(self):
        self.configure()
        for bad in (True, 2.5, '30', -1, 241):
            with self.subTest(value=bad):
                result = self.post('/api/services', {'id': 'haircut', 'name': 'کوتاهی', 'buffer_after_minutes': bad})
                self.assertEqual(result.status_code, 422, result.text)
        self.assertEqual(self.post('/api/services', {'id': 'haircut', 'name': 'کوتاهی', 'allowed_staff_ids': ['missing']}).status_code, 400)
        fresh = next(item for item in self.client.get('/api/services').json() if item['id'] == 'haircut')
        self.assertEqual((fresh['buffer_after_minutes'], fresh['allowed_staff_ids']), (30, ['a']))

    def test_receptionist_can_read_capacity_but_cannot_change_service_rules(self):
        self.configure()
        password = 'isolated capacity receptionist 2026'
        setup = self.post('/api/auth/receptionist-password', {'current_password': TEST_MANAGER_PASSWORD, 'password': password})
        self.assertEqual(setup.status_code, 200, setup.text)
        with TestClient(self.app) as receptionist:
            token = receptionist.get('/api/bootstrap').json()['csrf_token']
            login = receptionist.post('/api/auth/login', json={'role': 'receptionist', 'password': password}, headers={'X-CSRF-Token': token})
            self.assertEqual(login.status_code, 200, login.text)
            visible = next(item for item in receptionist.get('/api/services').json() if item['id'] == 'haircut')
            self.assertEqual(visible['allowed_staff_ids'], ['a'])
            forbidden = receptionist.post('/api/services', json={'id': 'haircut', 'name': 'کوتاهی', 'allowed_staff_ids': [], 'buffer_after_minutes': 0},
                                          headers={'X-CSRF-Token': login.json()['csrf_token']})
            self.assertEqual(forbidden.status_code, 403, forbidden.text)
        fresh = next(item for item in self.client.get('/api/services').json() if item['id'] == 'haircut')
        self.assertEqual((fresh['buffer_after_minutes'], fresh['allowed_staff_ids']), (30, ['a']))

    def test_appointment_and_slot_api_enforce_specialist_and_cleanup(self):
        self.configure()
        day = (self.store.now() + timedelta(days=1)).date().isoformat()
        unassigned = self.client.get('/api/slots', params={'day': day, 'service_id': 'haircut'})
        self.assertEqual(unassigned.status_code, 400, unassigned.text)
        base = {'customer_name': 'مشتری تست', 'phone': '09123456781', 'service_id': 'haircut', 'start_at': day + 'T10:00:00+03:30'}
        wrong = self.post('/api/appointments', {**base, 'staff_id': 'b'})
        self.assertEqual(wrong.status_code, 400, wrong.text)
        self.assertEqual(self.store.list_appointments(), [])
        good = self.post('/api/appointments', {**base, 'staff_id': 'a'})
        self.assertEqual(good.status_code, 200, good.text)
        self.assertEqual(good.json()['occupied_until'][11:16], '11:30')
        slots = self.client.get('/api/slots', params={'day': day, 'service_id': 'haircut', 'staff_id': 'a'}).json()
        self.assertNotIn('11:00', [item['time'] for item in slots])
        collision = self.post('/api/appointments', {**base, 'staff_id': 'a', 'phone': '09123456782', 'start_at': day + 'T11:00:00+03:30'})
        self.assertEqual(collision.status_code, 400, collision.text)
        self.assertEqual(len(self.store.list_appointments()), 1)


if __name__ == '__main__':
    unittest.main()
