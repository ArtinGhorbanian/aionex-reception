"""Offline tenant-boundary, persistence and resource-limit regression tests."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch, Mock
import asyncio
import sqlite3
import threading
import io
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
from public_demo.app import create_app, COOKIE
from public_demo.config import DemoConfig
from public_demo.state import Registry


class PublicDemoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = DemoConfig(data_dir=Path(self.temp.name) / 'demo-state')
        self.app = create_app(self.config)
        self.a = TestClient(self.app, base_url='https://aionex-ai.com')
        self.b = TestClient(self.app, base_url='https://aionex-ai.com')
        self.ba = self.a.get('/demo/api/bootstrap').json()
        self.bb = self.b.get('/demo/api/bootstrap').json()
        self.ha = {'x-csrf-token': self.ba['csrf_token'], 'Origin': 'https://aionex-ai.com'}
        self.hb = {'x-csrf-token': self.bb['csrf_token'], 'Origin': 'https://aionex-ai.com'}

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.temp.cleanup()

    def post(self, path, body, client=None, headers=None):
        return (client or self.a).post('/demo/api/' + path, json=body, headers=headers or self.ha)

    def consent(self):
        self.assertEqual(self.post('demo/consent', {'accepted': True}).status_code, 200)

    def test_empty_facts_and_labelled_catalog(self):
        self.assertEqual(self.a.get('/demo/api/customers').json(), [])
        self.assertEqual(self.a.get('/demo/api/appointments').json(), [])
        self.assertEqual(self.a.get('/demo/api/sales').json(), [])
        self.assertEqual(self.a.get('/demo/api/conversations').json(), [])
        self.assertTrue(all('نمونه' in row['name'] for row in self.ba['services']))
        self.assertFalse(self.ba['integrations']['voice']['configured'])
        self.assertNotIn('openai_api_key', str(self.ba))

    def test_customer_settings_and_booking_isolation(self):
        customer = self.post('customers', {'name': 'Alpha', 'phone': '09123456789'}).json()
        self.assertEqual(self.b.get('/demo/api/customers').json(), [])
        r = self.a.put('/demo/api/settings', json={'salon_name': 'Only Alpha'}, headers=self.ha)
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(self.b.get('/demo/api/settings').json()['salon_name'], 'Only Alpha')
        t = self.app.state.registry.resolve(self.a.cookies.get(COOKIE))
        when = (t.store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
        body = {'customer_id': customer['id'], 'service_id': 'haircut', 'start_at': when, 'idempotency_key': 'booking-one'}
        result = self.post('appointments', body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.post('appointments', body).json()['id'], result.json()['id'])
        self.assertEqual(self.b.get('/demo/api/appointments').json(), [])
        denied = self.b.patch('/demo/api/appointments/' + str(result.json()['id']), json={'status': 'cancelled'}, headers=self.hb)
        self.assertEqual(denied.status_code, 404)

    def test_cookie_csrf_origin_host_and_no_store(self):
        response = TestClient(self.app, base_url='https://aionex-ai.com').get('/demo/api/bootstrap')
        cookie = response.headers['set-cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('Secure', cookie)
        self.assertIn('Path=/demo', cookie)
        self.assertIn('SameSite=strict', cookie)
        self.assertEqual(self.a.post('/demo/api/customers', json={'name': 'bad'}).status_code, 403)
        self.assertEqual(self.post('customers', {'name': 'bad'}, headers=self.hb).status_code, 403)
        self.assertEqual(self.a.get('/demo/api/customers', headers={'Origin': 'https://evil.invalid'}).status_code, 403)
        self.assertEqual(self.a.get('/demo/api/bootstrap', headers={'Host': 'evil.invalid'}).status_code, 403)
        stranger = TestClient(self.app, base_url='https://aionex-ai.com')
        stranger.cookies.set(COOKIE, 'x' * 43, path='/demo')
        self.assertEqual(stranger.get('/demo/api/customers').status_code, 401)
        self.assertIn('no-store', self.a.get('/demo/api/customers').headers['cache-control'])
        stranger.close()

    def test_public_cannot_control_provider_or_original_files(self):
        for path in ('telegram/start', 'telegram/stop', 'voice/session'):
            self.assertEqual(self.post(path, {}).status_code, 404)
        for values in ({'chat_model': 'expensive'}, {'telegram_source': 'clinic_assistant'}, {'openai_api_key': 'no'}):
            self.assertEqual(self.a.put('/demo/api/settings', json=values, headers=self.ha).status_code, 400)
        self.assertEqual(self.a.get('/demo/.env').status_code, 404)
        result = self.a.get('/demo/app.js?filename=../salon/config.py')
        self.assertNotIn('def load_config', result.text)

    def test_consent_and_knowledge_isolation(self):
        body = {'name': 'private rules', 'text': 'سیاست لغو سالن آزمایشی: تماس با پذیرش برای لغو نوبت.'}
        self.assertEqual(self.post('knowledge/text', body).status_code, 403)
        self.consent()
        doc = self.post('knowledge/text', body)
        self.assertEqual(doc.status_code, 200, doc.text)
        self.assertEqual(self.b.get('/demo/api/knowledge').json()['documents'], [])
        self.assertEqual(self.b.delete('/demo/api/knowledge/' + doc.json()['id'], headers=self.hb).status_code, 404)
        self.assertEqual(self.a.delete('/demo/api/knowledge/' + doc.json()['id'], headers=self.ha).status_code, 200)

    def test_upload_boundaries_and_document_cap(self):
        self.consent()
        result = self.a.post('/demo/api/knowledge/upload', headers=self.ha, files={'file': ('../notes.txt', 'مدارک آزمایشی کوتاه'.encode())})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['name'], 'notes.txt')
        bad = self.a.post('/demo/api/knowledge/upload', headers=self.ha, files={'file': ('bad.pdf', b'not pdf')})
        self.assertEqual(bad.status_code, 400)
        huge = self.a.post('/demo/api/knowledge/upload', headers=self.ha, files={'file': ('huge.txt', b'x' * (2*1024*1024+1))})
        self.assertEqual(huge.status_code, 413)
        for i in range(9):
            self.assertEqual(self.post('knowledge/text', {'name': str(i), 'text': 'متن سند آزمایش ' + str(i)}).status_code, 200)
        self.assertEqual(self.post('knowledge/text', {'name': 'overflow', 'text': 'بیش از سقف سند'}).status_code, 429)

    def test_real_pdf_parsing_isolated(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 700 Td (Salon appointment cancellation policy.) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
        output = io.BytesIO()
        writer.write(output)
        self.consent()
        result = self.a.post('/demo/api/knowledge/upload', headers=self.ha, files={'file': ('policy.pdf', output.getvalue(), 'application/pdf')})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['name'], 'policy.pdf')

    def test_sales_crud_idor_and_idempotency(self):
        body = {'title': 'Sale entered for demo', 'customer_name': 'Alpha', 'amount_toman': 250000, 'idempotency_key': 'sale-1'}
        result = self.post('sales', body)
        self.assertEqual(result.status_code, 200, result.text)
        sale_id = result.json()['id']
        self.assertEqual(self.post('sales', body).json()['id'], sale_id)
        self.assertEqual(self.post('sales', {**body, 'amount_toman': 200}).status_code, 400)
        self.assertEqual(self.b.get('/demo/api/sales').json(), [])
        self.assertEqual(self.b.patch('/demo/api/sales/' + sale_id, json={'title': 'stolen'}, headers=self.hb).status_code, 404)
        self.assertEqual(self.a.patch('/demo/api/sales/' + sale_id, json={'amount_toman': 280000}, headers=self.ha).json()['amount_toman'], 280000)
        self.assertEqual(self.b.delete('/demo/api/sales/' + sale_id, headers=self.hb).status_code, 404)
        self.assertEqual(self.a.delete('/demo/api/sales/' + sale_id, headers=self.ha).status_code, 200)

    def test_manager_identity_is_fixed_and_conversations_private(self):
        self.consent()
        for label in ('one', 'two'):
            r = self.post('chat', {'message': 'آمار امروز', 'session_id': label})
            self.assertEqual(r.status_code, 200, r.text)
        rows = self.a.get('/demo/api/conversations').json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.b.get('/demo/api/conversations').json(), [])
        self.assertEqual(self.b.get('/demo/api/conversations/' + rows[0]['id']).status_code, 404)

    def enable_test_pairing(self):
        self.app.state.telegram_enabled = True
        self.app.state.telegram = Mock()
        self.app.state.telegram.status.return_value = {
            'username': self.config.telegram_username, 'verified': True, 'running': True}

    def test_pairing_single_use_expiry_and_persistent_registry(self):
        self.consent()
        self.assertEqual(self.post('demo/telegram-link', {}).status_code, 503)
        self.enable_test_pairing()
        result = self.post('demo/telegram-link', {})
        self.assertEqual(result.status_code, 200)
        token = parse_qs(urlsplit(result.json()['url']).query)['start'][0]
        registry = self.app.state.registry
        tenant = registry.consume_link(token, 123456)
        self.assertIsNotNone(tenant)
        self.assertIsNone(registry.consume_link(token, 78910))
        other = Registry(self.config)
        self.assertEqual(other.resolve_telegram(123456).id, tenant.id)
        self.assertEqual(other.resolve(self.a.cookies.get(COOKIE)).id, tenant.id)
        self.assertIsNone(other.resolve_telegram(78910))
        with registry.connection(True) as db:
            db.execute('UPDATE tenants SET expires=0 WHERE id=?', (tenant.id,))
        self.assertIsNone(registry.resolve_telegram(123456))
        self.assertIsNone(registry.resolve(self.a.cookies.get(COOKIE)))
        registry.prune()
        self.assertFalse(registry._directory(tenant.id).exists())

    def test_reset_invalidates_previous_cookie_and_records(self):
        self.post('customers', {'name': 'Private'})
        old_cookie = self.a.cookies.get(COOKIE)
        reset = self.post('demo/reset', {})
        self.assertEqual(reset.status_code, 200, reset.text)
        self.assertNotEqual(old_cookie, self.a.cookies.get(COOKIE))
        self.assertIsNone(self.app.state.registry.resolve(old_cookie))
        self.assertEqual(self.a.get('/demo/api/customers').json(), [])
        self.assertIn('csrf_token', reset.json())

    def test_ip_creation_cap_and_safe_directory(self):
        for i in range(8):
            self.app.state.registry.create_session('testclient')
        with self.assertRaises(ValueError):
            self.app.state.registry.create_session('testclient')
        with self.assertRaises(ValueError):
            Registry(replace(self.config, data_dir=Path.cwd()))

    def test_partial_leads_are_collected_before_booking_confirmation(self):
        registry = self.app.state.registry
        tenant = registry.resolve(self.a.cookies.get(COOKIE))
        tenant.store.set_session('customer:telegram:123', {'booking': {'name': 'نام آزمایشی', 'phone': '09123456789', 'service_name': 'کوتاهی نمونه'}})
        registry.record_interaction(tenant, 'بله', 'پاسخ', 'telegram', 123)
        rows = self.a.get('/demo/api/leads').json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['name'], 'نام آزمایشی')
        self.assertEqual(rows[0]['phone'], '09123456789')
        self.assertEqual(rows[0]['interested_service'], 'کوتاهی نمونه')
        self.assertEqual(self.a.get('/demo/api/appointments').json(), [])
        self.assertEqual(self.b.get('/demo/api/leads').json(), [])
        registry.record_interaction(tenant, 'اسمم مینا', 'پاسخ', 'web', None)
        self.assertTrue(any(row['name'] == 'مینا' for row in self.a.get('/demo/api/leads').json()))

    def test_cleanup_waits_for_bounded_active_operation(self):
        registry = self.app.state.registry
        tenant = registry.resolve(self.a.cookies.get(COOKIE))
        with registry.lease(tenant):
            with registry.connection(True) as db:
                db.execute('UPDATE tenants SET expires=0 WHERE id=?', (tenant.id,))
            registry.prune()
            self.assertTrue(registry._directory(tenant.id).exists())
            self.assertIsNone(registry.get_tenant(tenant.id))
        registry.prune()
        self.assertFalse(registry._directory(tenant.id).exists())

    def test_row_limit_cannot_be_bypassed_with_client_service_ids(self):
        tenant = self.app.state.registry.resolve(self.a.cookies.get(COOKIE))
        for i in range(35):
            tenant.store.upsert_service({'id': 'custom-' + str(i), 'name': 'نمونه ' + str(i), 'duration_minutes': 60})
        response = self.post('services', {'id': 'extra-client-id', 'name': 'overflow', 'duration_minutes': 60})
        self.assertEqual(response.status_code, 429)

    def test_consent_revocation_unpairs_and_invalidates_outstanding_tokens(self):
        self.consent()
        self.enable_test_pairing()
        registry = self.app.state.registry
        tenant = registry.resolve(self.a.cookies.get(COOKIE))
        first = parse_qs(urlsplit(self.post('demo/telegram-link', {}).json()['url']).query)['start'][0]
        self.assertIsNotNone(registry.consume_link(first, 123456))
        pending = parse_qs(urlsplit(self.post('demo/telegram-link', {}).json()['url']).query)['start'][0]
        self.assertEqual(self.post('demo/consent', {'accepted': False}).status_code, 200)
        self.assertIsNone(registry.resolve_telegram(123456))
        self.assertIsNone(registry.consume_link(pending, 456789))
        with self.assertRaises(ValueError):
            registry.issue_link(tenant.id)
        self.consent()
        pending = parse_qs(urlsplit(registry.issue_link(tenant.id)['url']).query)['start'][0]
        # Defense in depth even if stored consent changes without the API revoke method.
        tenant.store.set_session('demo:consent', {'accepted': False})
        self.assertIsNone(registry.consume_link(pending, 456789))

    def test_cleanup_prunes_telegram_metadata_with_polling_disabled(self):
        gateway = Mock()
        self.app.state.telegram = gateway
        self.app.state.telegram_enabled = False
        with patch.object(self.app.state.registry, 'prune') as prune:
            asyncio.run(self.app.state.cleanup_once())
        prune.assert_called_once_with()
        gateway.prune.assert_called_once_with()
        gateway.start.assert_not_called()

    def test_database_caps_apply_on_every_fresh_connection(self):
        tenant = self.app.state.registry.resolve(self.a.cookies.get(COOKIE))
        for factory in (tenant.store.connection, tenant.knowledge._connect):
            for _ in range(3):
                with factory() as db:
                    self.assertEqual(db.execute('PRAGMA max_page_count').fetchone()[0], 2048)
                    self.assertEqual(db.execute('PRAGMA page_size').fetchone()[0], 4096)
            with self.assertRaises(sqlite3.OperationalError):
                with factory() as db:
                    db.execute('CREATE TABLE demo_limit_probe(value BLOB)')
                    db.execute('INSERT INTO demo_limit_probe VALUES(zeroblob(?))', (8 * 1024 * 1024,))
            with factory() as db:
                self.assertLessEqual(db.execute('PRAGMA page_count').fetchone()[0], 2048)

    def test_same_visitor_has_only_one_inflight_web_chat(self):
        self.consent()
        tenant = self.app.state.registry.resolve(self.a.cookies.get(COOKIE))
        entered, release = threading.Event(), threading.Event()
        calls = []
        def slow_respond(message, session_id, **kwargs):
            calls.append(message)
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError('Offline slow-response fixture timed out')
            return {'answer': 'پاسخ آزمایشی', 'sources': [], 'actions': []}
        with patch.object(tenant.assistant, 'respond', side_effect=slow_respond):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.post, 'chat', {'message': 'آمار امروز'})
                try:
                    self.assertTrue(entered.wait(timeout=2))
                    second = self.post('customer-chat', {'message': 'خدمات'})
                    self.assertEqual(second.status_code, 429, second.text)
                    self.assertEqual(len(calls), 1)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=3).status_code, 200)
            self.assertEqual(self.post('chat', {'message': 'آمار فردا'}).status_code, 200)


if __name__ == '__main__':
    unittest.main()
