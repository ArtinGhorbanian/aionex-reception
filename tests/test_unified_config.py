import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from salon.api import create_app
from salon.config import Config, load_config, save_connections


class UnifiedConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.root_patch = patch('salon.config.ROOT', self.root)
        self.env_patch = patch.dict('os.environ', {}, clear=True)
        self.root_patch.start()
        self.env_patch.start()
        (self.root / '.env').write_text(
            'TELEGRAM_BOT_TOKEN=local-test-credential\n'
            'SALON_TELEGRAM_AUTO_START=true\n'
            'SALON_TELEGRAM_PROXY_URL=http://127.0.0.1:18080\n', encoding='utf-8')

    def tearDown(self):
        self.env_patch.stop()
        self.root_patch.stop()
        self.temp.cleanup()

    def test_dedicated_account_overrides_legacy_choice_without_exposing_secret(self):
        data = self.root / 'runtime/salon'
        data.mkdir(parents=True)
        (data / 'connections.json').write_text(json.dumps({'telegram_source': 'clinic_assistant'}))
        config = load_config()
        self.assertEqual(config.telegram_source, 'unified')
        self.assertEqual(config.telegram_token, 'local-test-credential')
        self.assertTrue(config.telegram_auto_start)
        self.assertEqual(config.telegram_proxy_url, 'http://127.0.0.1:18080')
        self.assertEqual(config.proxy_url, '')
        self.assertNotIn(config.telegram_token, repr(config))
        self.assertNotIn(config.telegram_proxy_url, repr(config))
        with self.assertRaises(ValueError):
            save_connections(config, {'telegram_source': 'sales_mentor'})

    def test_offline_never_enables_bot(self):
        config = load_config(offline=True)
        self.assertFalse(config.telegram_auto_start)
        self.assertFalse(config.telegram_token)
        self.assertEqual(config.telegram_source, 'unified')

    def test_calendar_keeps_legacy_credentials_separate_from_standalone(self):
        legacy = self.root / "telegram_bots" / "appointment_scheduler"
        legacy.mkdir(parents=True)
        (legacy / ".env").write_text("GOOGLE_TOKEN=fixture-legacy\nOPENAI_API_KEY=test-only\n")
        self.assertEqual(load_config().calendar_credentials, {"GOOGLE_TOKEN": "fixture-legacy"})
        with (self.root / ".env").open("a", encoding="utf-8") as file:
            file.write("GOOGLE_CALENDAR_ID=studio\n")
        self.assertEqual(load_config().calendar_credentials, {"GOOGLE_CALENDAR_ID": "studio"})
        with patch.dict("os.environ", {"GOOGLE_TOKEN": "fixture-calendar", "GOOGLE_CALENDAR_ID": "other"}):
            self.assertEqual(load_config().calendar_credentials, {
                "GOOGLE_CALENDAR_ID": "other", "GOOGLE_TOKEN": "fixture-calendar"})
            self.assertEqual(load_config(offline=True).calendar_credentials, {})
            self.assertNotIn("fixture-calendar", repr(load_config()))

    def test_model_change_preserves_single_account(self):
        config = save_connections(load_config(), {'chat_model': 'configured-model'})
        self.assertEqual(config.telegram_source, 'unified')
        self.assertEqual(config.chat_model, 'configured-model')
        saved = (config.data_dir / 'connections.json').read_text()
        self.assertNotIn('local-test-credential', saved)

    def test_failed_bot_autostart_keeps_dashboard_available(self):
        config = Config(data_dir=self.root / 'app-data')
        with patch('salon.telegram.TelegramRunner.start', new_callable=AsyncMock) as start:
            start.side_effect = ValueError('Connection unavailable')
            with TestClient(create_app(config, start_bot=True)) as client:
                self.assertEqual(client.get('/api/bootstrap').status_code, 200)
            start.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
