"""Start the shipped demo with synthetic settings. No live provider calls."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock, AsyncMock

from fastapi.testclient import TestClient

from run_demo import build_app
from public_demo.config import from_environment, HOSTED_BOT, HOSTED_ORIGIN


class LocalDemoTests(TestCase):
    def setUp(self):
        work = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith('DEMO_'):
                del os.environ[key]
        os.environ['DEMO_DATA_DIR'] = str(Path(work) / 'state')

    def test_idle_without_keys_and_no_chat_egress(self):
        self.assertEqual(from_environment().public_origin, 'http://127.0.0.1:8767')
        # A local user may have demo credentials in the parent environment.
        os.environ.update(DEMO_OPENAI_API_KEY='local-test', DEMO_TELEGRAM_TOKEN='local-test')
        self.enterContext(patch('public_demo.telegram.TelegramAPI', side_effect=AssertionError))
        self.enterContext(patch('public_demo.ai.ModelGateway._get_client', side_effect=AssertionError))
        app = build_app()
        self.assertFalse(app.state.ai_gateway.configured)
        self.assertFalse(app.state.telegram_enabled)
        with TestClient(app, base_url='http://127.0.0.1:8767') as client:
            for path in ('/', '/demo', '/demo/'):
                self.assertEqual(client.get(path).url.path, '/demo/')
            bootstrap = client.get('/demo/api/bootstrap')
            self.assertEqual(bootstrap.status_code, 200)
            self.assertNotIn('secure', bootstrap.headers['set-cookie'].lower())
            self.assertIn('path=/demo', bootstrap.headers['set-cookie'].lower())
            self.assertNotIn('local-test', bootstrap.text)
            self.assertNotIn(HOSTED_BOT, bootstrap.text)
            self.assertNotIn(HOSTED_BOT.lower(), client.get('/demo/demo.js').text.lower())
            headers = {'X-CSRF-Token': bootstrap.json()['csrf_token'], 'Origin': 'http://127.0.0.1:8767'}
            chat = client.post('/demo/api/demo/web-chat', headers=headers, json={'message': 'خدمات', 'consent': True})
            self.assertEqual(chat.json()['demo_mode'], 'local')
            self.assertIn('نمونه', chat.json()['answer'])
            self.assertEqual(client.post('/demo/api/demo/telegram-link', headers=headers, json={'consent': True}).status_code, 503)
            self.assertEqual(client.get('/demo/api/bootstrap', headers={'Origin': HOSTED_ORIGIN}).status_code, 403)

    def test_explicit_https_preserves_proxy_mode(self):
        os.environ.update(DEMO_PUBLIC_ORIGIN=HOSTED_ORIGIN, DEMO_OPENAI_API_KEY='test')
        app = build_app()
        self.assertTrue(app.state.ai_gateway.configured)
        self.assertEqual(app.state.config.telegram_username, HOSTED_BOT)
        with TestClient(app, base_url=HOSTED_ORIGIN) as client:
            self.assertEqual(client.get('/').status_code, 200)
            bootstrap = client.get('/api/bootstrap')
            self.assertIn('secure', bootstrap.headers['set-cookie'].lower())

    def test_server_guard_and_own_bot(self):
        os.environ.update(DEMO_PORT='8878', DEMO_TELEGRAM_ENABLED='true', DEMO_TELEGRAM_TOKEN='test')
        self.assertEqual(from_environment().public_origin, 'http://127.0.0.1:8878')
        with self.assertRaises(ValueError):
            build_app()
        for username in [HOSTED_BOT, '@ExampleBot', 'invalid', 'prefix/a_bot', 'bot?query=1']:
            with self.subTest(username=username), self.assertRaises(ValueError):
                os.environ['DEMO_TELEGRAM_USERNAME'] = username
                build_app()
        os.environ.update(DEMO_TELEGRAM_USERNAME='MyServiceBot', DEMO_OPENAI_ENABLED='true', DEMO_OPENAI_API_KEY='test')
        app = build_app()
        self.assertTrue(app.state.ai_gateway.configured)
        self.assertTrue(app.state.telegram_enabled)
        self.assertEqual(app.state.telegram.status()['username'], 'MyServiceBot')
        app.state.telegram = Mock(start=AsyncMock(), stop=AsyncMock())
        app.state.telegram.status.return_value = dict(running=True, verified=True, username='MyServiceBot')
        with TestClient(app, base_url='http://127.0.0.1:8878', raise_server_exceptions=True) as client:
            headers = {'X-CSRF-Token': client.get('/demo/api/bootstrap').json()['csrf_token']}
            result = client.post('/demo/api/demo/telegram-link', headers=headers, json={'consent': True})
            self.assertTrue(result.json()['url'].startswith('https://t.me/MyServiceBot?start='))

    def test_invalid_origins(self):
        for origin in ('http://example.org', 'http://127.0.0.1:8767@invalid.host',
                       'https://user@example.com', 'https://example.com/demo/', 'https://'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                os.environ['DEMO_PUBLIC_ORIGIN'] = origin
                from_environment()
