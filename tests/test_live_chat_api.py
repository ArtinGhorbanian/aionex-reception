"""Manager API boundaries, visibility, and read-state regression tests."""
import tempfile
import unittest
import asyncio
import httpx
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from salon.api import create_app
from salon.config import Config
from tests.auth_helper import manager_headers, async_manager_headers


class LiveChatAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data_dir=Path(self.temp.name), offline=True))
        self.client = TestClient(self.app)
        self.headers = manager_headers(self.client)
        self.live = self.app.state.live_chat
        first = self.live.record_inbound(8000, 1234, 1234, 'سلام', update_id=1, name='مشتری آزمایش')
        self.conversation = first['conversation']
        self.cid = self.conversation['id']
        self.first_id = first['message']['id']
        self.path = '/api/live-chats/' + str(self.cid)

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def post(self, suffix, body):
        return self.client.post(self.path + suffix, json=body, headers=self.headers)

    def test_chat_read_and_write_require_manager_session_and_csrf(self):
        with TestClient(self.app) as stranger:
            self.assertEqual(stranger.get('/api/live-chats').status_code, 401)
            self.assertEqual(stranger.get(self.path).status_code, 401)
        self.assertEqual(self.client.post(self.path + '/notes', json={'text': 'private'}).status_code, 403)
        self.assertEqual(self.client.get(self.path, headers={'Origin': 'https://attacker.invalid'}).status_code, 403)

    def test_listing_detail_search_and_unread_boundary(self):
        listing = self.client.get('/api/live-chats', params={'q': 'آزمایش'}).json()
        self.assertEqual([item['id'] for item in listing['conversations']], [self.cid])
        self.assertEqual(listing['stats']['unread_messages'], 1)
        second = self.live.record_inbound(8000, 1234, 1234, 'پیام بعدی', update_id=2)
        result = self.post('/read', {'through_id': self.first_id})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['conversation']['unread_count'], 1)
        newer = self.client.get(self.path, params={'after_id': self.first_id}).json()
        self.assertEqual([m['id'] for m in newer['messages']], [second['message']['id']])

    def test_notes_and_resolution_never_send_to_telegram_or_resume_bot(self):
        send = self.app.state.telegram.send_manager_message = AsyncMock()
        self.live.set_mode(self.cid, 'manual', reason='بررسی شکایت')
        self.live.flag_attention(self.cid, 'service_complaint', 'نیاز به بررسی')
        note = self.post('/notes', {'text': 'یادداشت فقط برای مدیر'})
        self.assertEqual(note.status_code, 200, note.text)
        self.assertIn('message', note.json())
        resolved = self.post('/resolve', {}).json()['conversation']
        self.assertEqual(resolved['mode'], 'manual')
        self.assertFalse(resolved['needs_attention'])
        send.assert_not_called()

    def test_mode_and_send_delegate_to_serialized_runner(self):
        mode = self.app.state.telegram.set_chat_mode = AsyncMock(return_value={'conversation': self.conversation, 'notification': None})
        sender = self.app.state.telegram.send_manager_message = AsyncMock(return_value={'id': 4, 'delivery_status': 'sent'})
        response = self.client.put(self.path + '/mode', headers=self.headers, json={'mode': 'manual', 'reason': 'پیگیری'})
        self.assertEqual(response.status_code, 200, response.text)
        mode.assert_awaited_once_with(self.cid, 'manual', reason='پیگیری', notify_customer=True)
        response = self.post('/messages', {'text': 'سلام از پشتیبانی', 'request_id': 'api-message-id-123456'})
        self.assertEqual(response.json()['delivery_status'], 'sent')
        sender.assert_awaited_once_with(self.cid, 'سلام از پشتیبانی', 'api-message-id-123456')

    def test_invalid_ids_parameters_and_extra_recipient_are_rejected(self):
        self.assertEqual(self.client.get('/api/live-chats/99999').status_code, 404)
        self.assertEqual(self.client.get('/api/live-chats', params={'limit': 101}).status_code, 422)
        self.assertEqual(self.client.get('/api/live-chats', params={'mode': 'admin'}).status_code, 422)
        self.assertEqual(self.client.get(self.path, params={'after_id': 1, 'before_id': 2}).status_code, 400)
        self.assertEqual(self.post('/messages', {'text': 'x', 'request_id': 'api-message-id-123456', 'chat_id': 9999}).status_code, 422)
        self.assertEqual(self.post('/messages', {'text': ' ', 'request_id': 'api-message-id-123456'}).status_code, 400)
        self.assertEqual(self.post('/notes', {'text': ' '}).status_code, 400)
        self.assertEqual(self.post('/read', {'through_id': -1}).status_code, 422)

    def test_status_check_uses_no_send_path(self):
        checker = self.app.state.telegram.check_manager_delivery = AsyncMock(return_value={'message': None, 'status': 'not_started'})
        sender = self.app.state.telegram.send_manager_message = AsyncMock()
        response = self.post('/delivery-status', {'request_id': 'never-submitted-12345'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 'not_started')
        checker.assert_awaited_once_with(self.cid, 'never-submitted-12345')
        sender.assert_not_called()


class LiveChatConnectionAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_settings_wait_until_existing_delivery_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data_dir=Path(directory), offline=True))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                headers = await async_manager_headers(client)
                async with app.state.telegram._delivery_connection():
                    change = asyncio.create_task(client.put('/api/settings', json={'chat_model': 'isolated-test-model'},
                        headers=headers))
                    for _ in range(100):
                        if app.state.telegram._connection_waiters:
                            break
                        await asyncio.sleep(0.01)
                    self.assertGreater(app.state.telegram._connection_waiters, 0)
                    self.assertFalse(change.done())
                    self.assertNotEqual(app.state.config.chat_model, 'isolated-test-model')
                response = await asyncio.wait_for(change, timeout=10)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(app.state.config.chat_model, 'isolated-test-model')


if __name__ == '__main__':
    unittest.main()
