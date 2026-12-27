import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient
from salon.api import create_app
from salon.config import Config
from tests.auth_helper import manager_headers


class ManagerAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data_dir=Path(self.temp.name), offline=True))
        self.client = TestClient(self.app)
        self.headers = manager_headers(self.client)
        self.app.state.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def post(self, path, data):
        return self.client.post(path, json=data, headers=self.headers)

    def test_manager_session_and_cross_origin_protection(self):
        self.assertEqual(self.client.post('/api/customers', json={'name':'آزمایش'}).status_code, 403)
        self.assertEqual(self.client.get('/api/bootstrap', headers={'Origin':'https://unrelated.invalid'}).status_code, 403)
        self.assertEqual(self.client.get('/api/bootstrap', headers={'Host':'unrelated.invalid'}).status_code, 403)
        with TestClient(self.app) as stranger:
            self.assertEqual(stranger.get('/api/customers').status_code, 401)

    def test_bootstrap_never_contains_keys_and_has_empty_true_data(self):
        result = self.client.get('/api/bootstrap')
        self.assertNotIn('openai_api_key', result.text)
        self.assertNotIn('telegram_token', result.text)
        overview = self.client.get('/api/overview').json()
        self.assertEqual(overview['today']['revenue'], 0)
        self.assertEqual(overview['today']['customers'], 0)
        self.assertEqual(overview['appointments'], [])

    def test_replayed_booking_does_not_duplicate_customer_or_appointment(self):
        start = (self.app.state.store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
        data = {'customer_name':'مشتری آزمایش', 'phone':'09123456789', 'service_id':'haircut', 'start_at':start, 'idempotency_key':'api-test-1'}
        first, repeat = self.post('/api/appointments', data), self.post('/api/appointments', data)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(first.json()['id'], repeat.json()['id'])
        self.assertEqual(len(self.client.get('/api/customers').json()), 1)
        conflict = self.post('/api/appointments', {**data, 'customer_name':'مشتری دیگر'})
        self.assertEqual(conflict.status_code, 400)

    def test_calendar_failure_never_hides_saved_local_booking(self):
        calendar = Mock()
        calendar.status.return_value = {'configured':True,'authorized':True,'connected':True,'last_sync_at':'2026-09-01'}
        calendar.push_appointment.side_effect = ValueError('simulated remote failure')
        self.app.state.calendar = calendar
        start = (self.app.state.store.now() + timedelta(days=1)).replace(hour=12,minute=0,second=0,microsecond=0).isoformat()
        data = {'customer_name':'آزمایش تقویم','service_id':'haircut','start_at':start,'idempotency_key':'calendar-test'}
        result = self.post('/api/appointments', data)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn('warning', result.json())
        self.assertEqual(result.json()['calendar_sync_status'], 'error')
        self.assertEqual(len(self.client.get('/api/appointments').json()), 1)
        retry = self.post('/api/appointments', data)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(len(self.client.get('/api/appointments').json()), 1)
        self.assertEqual(calendar.push_appointment.call_count, 2)

    def test_invalid_salon_settings_do_not_change_connection(self):
        response = self.client.put('/api/settings', json={'telegram_source':'clinic_assistant','opening_time':'23:00','closing_time':'09:00'}, headers=self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.app.state.config.telegram_source, 'sales_assistant')
        self.assertFalse((Path(self.temp.name)/'connections.json').exists())

    def test_service_price_is_persisted_and_unknown_fields_rejected(self):
        response = self.post('/api/services', {'id':'haircut','name':'کوتاهی','duration_minutes':45,'price_toman':350000})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['price_toman'], 350000)
        self.assertEqual(self.post('/api/customers', {'name':'آزمون','role':'manager'}).status_code, 422)

    def test_manager_analytics_cannot_be_promoted_to_customer_mutation(self):
        response = self.post('/api/chat', {'message':'امروز چند مشتری داشتیم؟','session_id':'api-test'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('answer', response.json())
        self.assertEqual(self.client.get('/api/customers').json(), [])
        self.assertEqual(self.post('/api/chat', {'message':'سلام', 'role':'manager'}).status_code, 422)

    def test_knowledge_roundtrip_and_upload_path_handling(self):
        result = self.post('/api/knowledge/text', {'name':'قوانین سالن','text':'برای تغییر نوبت، با پذیرش سالن هماهنگ کنید.'})
        self.assertEqual(result.status_code, 200, result.text)
        document_id = result.json()['id']
        self.assertEqual(len(self.client.get('/api/knowledge').json()['documents']), 1)
        self.assertEqual(self.client.delete('/api/knowledge/'+document_id, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get('/api/knowledge').json()['documents'], [])

    def test_voice_offline_actionable_error_no_external_call(self):
        result = self.post('/api/voice/session', {'sdp':'v=0\r\n'})
        self.assertEqual(result.status_code, 400)
        self.assertIn('متنی', result.json()['detail'])

    def test_source_files_not_served_through_static_route_query(self):
        result = self.client.get('/app.js', params={'path':str(Path(__file__))})
        if result.status_code == 200:
            self.assertNotIn('class ManagerAPITests', result.text)
        self.assertEqual(self.client.get('/salon/config.py').status_code, 404)
        self.assertEqual(self.client.get('/.env').status_code, 404)


if __name__ == '__main__':
    unittest.main()
