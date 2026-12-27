from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from salon.api import create_app
from salon.config import Config
from salon.operations import BackupManager, readiness
from tests.auth_helper import manager_headers


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data_dir=Path(self.temp.name), offline=True))
        self.client = TestClient(self.app)
        self.headers = manager_headers(self.client)
        self.store = self.app.state.store
        self.backups = self.app.state.backups

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_local_readiness_reflects_changes_and_excludes_secrets(self):
        self.app.state.config.openai_api_key = 'fake-secret-that-must-not-appear'
        result = self.client.get('/api/system/health')
        self.assertEqual(result.status_code, 200, result.text)
        checks = {row['id']: row for row in result.json()['checks']}
        self.assertEqual(checks['phone']['status'], 'warning')
        self.assertEqual(checks['hours']['status'], 'warning')
        self.assertNotIn('fake-secret', result.text)
        self.store.update_settings({'phone': '09123456789', 'business_hours_confirmed': True})
        self.app.state.knowledge.import_text('قانون سالن', 'برای تغییر نوبت با سالن هماهنگ کنید.')
        self.app.state.assistant.consultation.budget.acquire('isolated-customer')
        updated = self.client.get('/api/system/health').json()
        checks = {row['id']: row for row in updated['checks']}
        self.assertEqual(checks['phone']['status'], 'ok')
        self.assertEqual(checks['hours']['status'], 'ok')
        self.assertEqual(checks['knowledge']['status'], 'ok')
        self.assertEqual(updated['budget']['used'], 1)
        self.assertEqual(checks['telegram']['status'], 'warning')

    def test_backup_download_integrity_and_restore_roundtrip(self):
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        customer = self.store.upsert_customer('آزمون بازگردانی', phone='09123456789')
        start = (self.store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        appointment = self.store.create_appointment(customer_id=customer['id'], service_id='haircut', start_at=start.isoformat())
        self.app.state.knowledge.import_text('قانون', 'برای تغییر نوبت با سالن هماهنگ کنید.')
        Path(self.temp.name, '.env').write_text('TOKEN=must-not-be-archived')
        Path(self.temp.name, 'connections.json').write_text('{"secret":"must-not-be-archived"}')
        result = self.client.post('/api/system/backups', json={}, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        meta = result.json()
        download = self.client.get(meta['download_url'])
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.headers['cache-control'], 'no-store')
        with ZipFile(io.BytesIO(download.content)) as archive:
            self.assertEqual(set(archive.namelist()), {'salon.db', 'knowledge.db', 'manifest.json'})
            manifest = json.loads(archive.read('manifest.json'))
            for name in ('salon.db', 'knowledge.db'):
                data = archive.read(name)
                self.assertEqual(sha256(data).hexdigest(), manifest['files'][name]['sha256'])
                restored = Path(self.temp.name, 'restored-' + name)
                restored.write_bytes(data)
                db = sqlite3.connect(restored)
                try:
                    self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                    if name == 'salon.db':
                        self.assertEqual(db.execute('SELECT id FROM appointments').fetchone()[0], appointment['id'])
                    else:
                        self.assertEqual(db.execute('SELECT COUNT(*) FROM knowledge_documents').fetchone()[0], 1)
                finally:
                    db.close()
        health = self.client.get('/api/system/health').json()
        self.assertEqual(health['latest_backup']['filename'], meta['filename'])
        self.assertEqual(next(c for c in health['checks'] if c['id'] == 'backup')['status'], 'ok')

    def test_backup_requires_session_csrf_and_exact_archive_name(self):
        self.assertEqual(self.client.post('/api/system/backups', json={}).status_code, 403)
        self.assertEqual(self.client.get('/api/system/backups/connections.json').status_code, 404)
        with TestClient(self.app) as other:
            result = other.get('/api/system/health')
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.json()['code'], 'session_expired')
        self.assertEqual(self.client.post('/api/system/backups', json={'path':'elsewhere'}, headers=self.headers).status_code, 422)

    def test_failed_or_concurrent_backup_never_publishes_partial_archive(self):
        with patch.object(self.backups, '_snapshot', side_effect=sqlite3.OperationalError('simulated disk failure')):
            with self.assertRaisesRegex(ValueError, 'پشتیبان'):
                self.backups.create()
        self.assertIsNone(self.backups.latest())
        self.assertEqual(list(self.backups.directory.iterdir()), [])
        self.backups._lock.acquire()
        try:
            with self.assertRaisesRegex(ValueError, 'دیگری'):
                self.backups.create()
        finally:
            self.backups._lock.release()

    def test_corrupt_archive_is_never_offered_as_verified_backup(self):
        self.backups.directory.mkdir()
        broken = self.backups.directory / 'salon-backup-20990101T000000Z-abcdef123456.zip'
        broken.write_bytes(b'')
        self.assertIsNone(self.backups.latest())
        self.assertEqual(self.client.get('/api/system/backups/' + broken.name).status_code, 404)
        valid = self.backups.create()
        self.assertEqual(self.backups.latest()['filename'], valid['filename'])
        path = self.backups.directory / valid['filename']
        # Also invalidate a previously verified archive after it changes on disk.
        path.write_bytes(b'not-a-valid-zip')
        self.assertIsNone(self.backups.latest())

    def test_csrf_rejection_identifies_pre_handler_failure_without_writing(self):
        result = self.client.post('/api/customers', json={'name':'نباید ذخیره شود'}, headers={'X-CSRF-Token':'stale'})
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json()['code'], 'csrf_stale')
        self.assertEqual(self.store.list_customers(), [])


if __name__ == '__main__':
    unittest.main()
