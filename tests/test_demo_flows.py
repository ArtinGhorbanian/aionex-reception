"""Offline HTTP end-to-end workflows; real app, no paid provider or Telegram."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from public_demo.app import COOKIE, create_app
from public_demo.ai import configure_app
from public_demo.config import DemoConfig


class DebugFlows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(DemoConfig(data_dir=Path(self.tmp.name) / 'demo'))
        configure_app(self.app, api_key='', telegram_token='', enable_telegram=False)
        self.a = TestClient(self.app, base_url='https://aionex-ai.com')
        self.b = TestClient(self.app, base_url='https://aionex-ai.com')
        ba = self.a.get('/demo/api/bootstrap').json()
        self.b.get('/demo/api/bootstrap')
        self.headers = {'Origin': 'https://aionex-ai.com', 'x-csrf-token': ba['csrf_token']}
        self.tenant = self.app.state.registry.resolve(self.a.cookies.get(COOKIE))
        self.tenant.store.now = lambda: datetime(2026, 9, 21, 8, tzinfo=ZoneInfo('Asia/Tehran'))
        self.post('demo/consent', {'accepted': True})

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.app.state.ai_gateway.close()
        self.tmp.cleanup()

    def post(self, path, data):
        response = self.a.post('/demo/api/' + path, json=data, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def get(self, path, other=False):
        response = (self.b if other else self.a).get('/demo/api/' + path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def chat(self, message):
        return self.post('customer-chat', {'message': message})

    def test_http_customer_booking_lead_calendar_and_cancellation(self):
        for text in ('رزرو کوتاهی برای فردا', '۱۰:۰۰', 'مریم رضایی', '۰۹۱۲۳۴۵۶۷۸۹'):
            result = self.chat(text)
        self.assertIn('تایید نهایی', result['answer'])
        self.assertEqual(self.get('appointments'), [])
        self.assertTrue(any(row['phone'] == '09123456789' for row in self.get('leads')))
        result = self.chat('تایید نهایی')
        booking_id = result['actions'][0]['id']
        self.assertEqual(len(self.get('appointments')), 1)
        self.assertEqual(self.get('overview')['tomorrow']['reserved'], 1)
        conversations = self.get('conversations')
        self.assertEqual(len(conversations), 1)
        messages = self.get('conversations/' + conversations[0]['id'])['messages']
        self.assertEqual(len(messages), 10)
        self.assertEqual(messages[-1]['content'], result['answer'])
        export = self.a.get('/demo/api/calendar/export.ics?start_date=2026-09-22&end_date=2026-09-22')
        self.assertEqual(export.status_code, 200)
        self.assertIn('BEGIN:VEVENT', export.text)
        for path in ('appointments', 'leads', 'customers', 'conversations'):
            self.assertEqual(self.get(path, other=True), [], path)
        result = self.chat(f'لغو نوبت کد {booking_id}')
        self.assertIn('تایید لغو', result['answer'])
        self.chat('تایید لغو')
        self.assertEqual(self.get('appointments')[0]['status'], 'cancelled')
        self.assertEqual(self.get('overview')['tomorrow']['reserved'], 0)
        self.assertEqual(self.app.state.ai_budget.summary()['reserved_day_usd'], 0)

    def test_http_sale_edit_delete_settings_and_reset_are_private(self):
        sale = self.post('sales', {'title': 'فروش آزمایشی', 'amount_toman': 120000, 'idempotency_key': 'flow-sale'})
        self.assertEqual(self.get('overview')['demo_sales_total_toman'], 120000)
        response = self.a.patch('/demo/api/sales/' + sale['id'], json={'amount_toman': 90000}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.get('overview')['demo_sales_total_toman'], 90000)
        self.assertEqual(self.get('sales', other=True), [])
        response = self.a.put('/demo/api/settings', json={'salon_name': 'سالن آزمون یک'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(self.get('settings', other=True)['salon_name'], 'سالن آزمون یک')
        old_cookie = self.a.cookies.get(COOKIE)
        reset = self.post('demo/reset', {})
        self.headers['x-csrf-token'] = reset['csrf_token']
        self.assertIsNone(self.app.state.registry.resolve(old_cookie))
        self.assertEqual(self.get('sales'), [])
        self.assertNotEqual(self.get('settings')['salon_name'], 'سالن آزمون یک')
        response = self.a.delete('/demo/api/sales/' + sale['id'], headers=self.headers)
        self.assertEqual(response.status_code, 404)


if __name__ == '__main__':
    unittest.main()
