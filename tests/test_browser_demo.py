"""Browser lane: tenant isolation, no paid calls, and opt-in sample idempotency."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock
from fastapi.testclient import TestClient
from public_demo.app import create_app, COOKIE
from public_demo.config import DemoConfig


class BrowserDemoTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.app = create_app(DemoConfig(data_dir=Path(self.temp.name) / 'state'))
        self.a = TestClient(self.app, base_url='https://aionex-ai.com')
        self.b = TestClient(self.app, base_url='https://aionex-ai.com')
        self.headers = {'x-csrf-token': self.a.get('/demo/api/bootstrap').json()['csrf_token']}
        self.b.get('/demo/api/bootstrap')

    def tearDown(self):
        self.a.close(); self.b.close(); self.temp.cleanup()

    def post(self, route, data):
        return self.a.post('/demo/api/demo/' + route, json=data, headers=self.headers)

    def test_web_chat_local_and_private(self):
        with patch('public_demo.ai.ModelGateway._get_client', side_effect=AssertionError('Paid call')):
            self.assertEqual(self.post('web-chat', {'message': 'خدمات'}).status_code, 403)
            result = self.post('web-chat', {'message': 'خدمات', 'consent': True})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['demo_mode'], 'local')
            self.assertIn('نمونه', result.json()['answer'])
        self.assertEqual(self.b.get('/demo/api/conversations').json(), [])
        rows = self.a.get('/demo/api/conversations').json()
        self.assertEqual(rows[0]['channel'], 'web')
        self.assertEqual(self.b.get('/demo/api/conversations/customer:demo-customer').status_code, 404)

    def test_samples_opt_in_private_and_idempotent(self):
        self.assertEqual(self.post('sample-data', {'accepted': False}).status_code, 400)
        self.assertEqual(self.a.get('/demo/api/customers').json(), [])
        result = self.post('sample-data', {'accepted': True})
        self.assertEqual(result.status_code, 200, result.text)
        repeated = self.post('sample-data', {'accepted': True})
        self.assertTrue(repeated.json()['already_loaded'])
        self.assertEqual(len(self.a.get('/demo/api/customers').json()), 1)
        self.assertEqual(len(self.a.get('/demo/api/appointments').json()), 1)
        self.assertEqual(len(self.a.get('/demo/api/sales').json()), 1)
        for route in ('customers', 'appointments', 'sales', 'conversations'):
            self.assertEqual(self.b.get('/demo/api/' + route).json(), [])
        self.assertEqual(self.b.post('/demo/api/demo/sample-data', json={'accepted': True}, headers=self.headers).status_code, 403)

    def test_browser_booking_requires_final_confirmation(self):
        with patch('public_demo.ai.ModelGateway._get_client', side_effect=AssertionError('Paid call')):
            for message in ('رزرو کوتاهی برای فردا', '۱۴:۰۰', 'مشتری آزمایشی', '۰۹۰۰۰۰۰۰۰۰۲'):
                result = self.post('web-chat', {'message': message, 'consent': True})
                self.assertEqual(result.status_code, 200, result.text)
            self.assertIn('تایید نهایی', result.json()['answer'])
            self.assertEqual(self.a.get('/demo/api/appointments').json(), [])
            confirmed = self.post('web-chat', {'message': 'تایید نهایی', 'consent': True})
            self.assertEqual(confirmed.json()['actions'][0]['type'], 'appointment_created')
            self.post('web-chat', {'message': 'تایید نهایی', 'consent': True})
            self.assertEqual(len(self.a.get('/demo/api/appointments').json()), 1)
            self.assertEqual(self.b.get('/demo/api/appointments').json(), [])

    def test_manager_edits_invalidate_browser_approval_in_both_directions(self):
        def chat(message):
            response = self.post('web-chat', {'message': message, 'consent': True})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        with patch('public_demo.ai.ModelGateway._get_client', side_effect=AssertionError('Paid call')):
            for message in ('رزرو کوتاهی برای فردا', '۱۴:۰۰', 'مشتری آزمایشی', '۰۹۰۰۰۰۰۰۰۰۲'):
                preview = chat(message)
            self.assertIn('تایید نهایی', preview['answer'])
            edit = self.a.post('/demo/api/services', headers=self.headers, json={
                'id': 'haircut', 'name': 'کوتاهی ویژه', 'price_toman': 640000, 'duration_minutes': 45})
            self.assertEqual(edit.status_code, 200, edit.text)
            revised = chat('تایید نهایی')
            self.assertEqual(revised['actions'], [])
            self.assertIn('۶۴۰,۰۰۰', revised['answer'])
            self.assertIn('۴۵ دقیقه', revised['answer'])
            self.assertIn('تایید نهایی ۲', revised['answer'])
            self.assertEqual(self.a.get('/demo/api/customers').json(), [])
            self.assertEqual(self.a.get('/demo/api/appointments').json(), [])
            row_id = chat('تایید نهایی ۲')['actions'][0]['id']
            repeated = chat('تایید نهایی ۲')
            self.assertEqual(repeated['actions'], [])
            self.assertIn('قبلاً با کد', repeated['answer'])
            self.assertEqual(len(self.a.get('/demo/api/appointments').json()), 1)
            row = self.a.get('/demo/api/appointments').json()[0]
            self.assertEqual(row['price_toman'], 640000)
            self.assertEqual(row['end_at'][11:16], '14:45')
            self.assertIn('تایید لغو', chat(f'لغو نوبت کد {row_id}')['answer'])
            shifted = row['start_at'][:10] + 'T15:00:00+03:30'
            move = self.a.patch(f'/demo/api/appointments/{row_id}', headers=self.headers,
                                json={'start_at': shifted})
            self.assertEqual(move.status_code, 200, move.text)
            revised = chat('تایید لغو')
            self.assertIn('۱۵:۰۰', revised['answer'])
            self.assertIn('تایید لغو ۲', revised['answer'])
            self.assertEqual(revised['actions'], [])
            self.assertEqual(chat('تایید لغو')['actions'], [])
            self.assertEqual(self.a.get('/demo/api/appointments').json()[0]['status'], 'confirmed')
            self.assertEqual(chat('تایید لغو ۲')['actions'], [{'type': 'appointment_cancelled', 'id': row_id}])
            self.assertEqual(self.a.get('/demo/api/appointments').json()[0]['status'], 'cancelled')
            retry = chat('تایید لغو ۲')
            self.assertEqual(retry['actions'], [])
            self.assertIn('قبلاً لغو', retry['answer'])
            old_booking = chat('تایید نهایی ۲')
            self.assertEqual(old_booking['actions'], [])
            self.assertIn('لغو شده', old_booking['answer'])
            self.assertEqual(self.b.get('/demo/api/appointments').json(), [])

    def test_storage_measurement_tolerates_disappearing_sqlite_journal(self):
        registry = self.app.state.registry
        tenant = registry.resolve(self.a.cookies.get(COOKIE))
        transient = Mock()
        transient.is_file.return_value = True
        transient.stat.side_effect = FileNotFoundError()
        stable = Mock()
        stable.is_file.return_value = True
        stable.stat.return_value.st_size = 123
        directory = Mock()
        directory.iterdir.return_value = iter([transient, stable])
        with patch.object(registry, '_directory', return_value=directory):
            self.assertEqual(registry.storage_size(tenant), 123)
