"""Private waitlist invitations. No Telegram requests, no real contacts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.auth import receptionist_allowed
from salon.config import Config
from salon.desk import Desk
from salon.store import Store, StoreError
from salon.watch import AvailabilityWatch
from salon.watch_invites import issue, redeem, withdraw
from tests.auth_helper import manager_headers


class DeskInvitations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 'desk.db')
        self.now = datetime(2026, 10, 1, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        self.desk = Desk(self.store)
        self.watch = AvailabilityWatch(self.store)
        self.owner = 'tg:901:10'
        self.entry = self.desk.add_waitlist(
            customer_name='نمونه', phone='09000000001', service_id='haircut',
            date_from='2026-10-01', date_to='2026-10-04', actor_role='manager', idempotency_key=uuid.uuid4().hex)
        self.eid = self.entry['id']

    def invite(self, version=1):
        return issue(self.desk, self.eid, version, actor_role='receptionist', bot_id=901)['command']

    def status(self):
        return self.desk.waitlist()[0]['alert_status']

    def test_only_consumed_by_matching_chat_and_bot_no_copy_in_storage_or_audit(self):
        command = self.invite()
        self.assertRegex(command, r'^/wait [A-Za-z0-9_-]{32}$')
        self.assertEqual(self.status(), 'invited')
        self.assertFalse(self.watch.active(self.owner))
        self.assertNotIn(command.split()[1], str(self.desk.waitlist()) + str(self.desk.audit()))
        with self.store.connection() as db:
            self.assertNotIn(command.split()[1], '\n'.join(db.iterdump()))
        for other in ['tg:902:10', 'tg:901:-1', 'tg:901:0', 'web', None]:
            self.assertNotIn('فعال شد', redeem(self.store, command, other))
        for invalid in [command + ' x', '/wait', 'x' + command, None]:
            self.assertNotIn('فعال شد', redeem(self.store, invalid, self.owner))
        success = redeem(self.store, command, self.owner)
        self.assertIn('فعال شد', success)
        self.assertIn('لغو اعلان', success)
        self.assertNotIn('090000', success)
        self.assertNotIn('فعال شد', redeem(self.store, command, 'tg:901:14'))
        self.assertEqual(self.status(), 'waiting')
        self.assertFalse(self.store.list_appointments())
        self.assertIsNone(self.store.get_customer_by_telegram(10))
        self.assertEqual(self.watch.cancel(self.owner), 1)
        self.assertEqual(self.status(), 'cancelled')
        self.assertIsNone(self.watch.claim(self.owner))

    def test_once_only_across_connections_and_delivery_marks_contacted(self):
        command = self.invite()
        peer = Store(self.store.path)
        peer.now = self.store.now
        def use(i):
            return redeem((self.store, peer)[i % 2], command, 'tg:901:' + str(i + 10))
        with ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(use, range(6)))
        self.assertEqual(sum('فعال شد' in reply for reply in outcomes), 1)
        owner, = self.watch.owners()
        claim = self.watch.claim(owner)
        self.assertEqual(self.status(), 'sending')
        self.assertTrue(self.watch.finish(claim['token'], 'sent'))
        self.assertFalse(self.watch.finish(claim['token'], 'sent'))
        self.assertEqual(self.status(), 'sent')
        self.assertEqual(self.desk.waitlist()[0]['status'], 'contacted')
        self.assertIsNone(self.watch.claim(owner))

    def test_invite_expires_rotates_and_can_be_revoked(self):
        old = self.invite()
        with self.assertRaises(StoreError):
            self.invite()
        new = self.invite(2)
        self.assertNotIn('فعال شد', redeem(self.store, old, self.owner))
        self.now += timedelta(minutes=15)
        self.assertNotIn('فعال شد', redeem(self.store, new, self.owner))
        self.assertEqual(self.status(), 'invite_expired')
        newer = self.invite(3)
        withdraw(self.desk, self.eid, 4, actor_role='receptionist')
        self.assertNotIn('فعال شد', redeem(self.store, newer, self.owner))
        self.assertFalse(self.watch.active(self.owner))
        with self.assertRaises(StoreError):
            self.invite(4)

    def test_rollback_after_redeem_failure_leaves_invitation_valid(self):
        command = self.invite()
        with patch.object(AvailabilityWatch, 'subscribe', side_effect=StoreError('personal detail')):
            self.assertNotIn('personal detail', redeem(self.store, command, self.owner))
        self.assertIn('فعال شد', redeem(self.store, command, self.owner))

    def test_conflicting_existing_customer_links_block_both_directions(self):
        command = self.invite()
        self.store.upsert_customer('آزمایش', '09000000002', telegram_id=10)
        self.assertNotIn('فعال شد', redeem(self.store, command, self.owner))
        self.store.upsert_customer('نمونه', self.entry['phone'], telegram_id=13)
        self.assertNotIn('فعال شد', redeem(self.store, command, 'tg:901:14'))
        self.assertIn('فعال شد', redeem(self.store, command, 'tg:901:13'))

    def test_closing_or_reopening_does_not_restore_invite_or_cancel_reservation(self):
        command = self.invite()
        self.desk.update_waitlist(self.eid, expected_version=2, actor_role='manager', status='cancelled')
        self.desk.update_waitlist(self.eid, expected_version=3, actor_role='manager', status='waiting')
        self.assertNotIn('فعال شد', redeem(self.store, command, self.owner))
        command = self.invite(4)
        self.assertIn('فعال شد', redeem(self.store, command, self.owner))
        with self.assertRaises(StoreError):
            self.invite(6)
        self.desk.update_waitlist(self.eid, expected_version=6, actor_role='manager', status='contacted')
        self.assertEqual(self.status(), 'cancelled')
        self.assertIsNone(self.watch.claim(self.owner))
        with self.assertRaises(StoreError):
            self.invite(7)

    def test_active_alert_can_be_withdrawn_without_changing_request(self):
        self.now += timedelta(days=1)
        command = self.invite()
        self.assertIn('فعال شد', redeem(self.store, command, self.owner))
        self.assertEqual(self.watch.active(self.owner)[0]['day'], '2026-10-02')
        withdraw(self.desk, self.eid, 3, actor_role='manager')
        self.assertEqual(self.status(), 'cancelled')
        self.assertEqual(self.desk.waitlist()[0]['status'], 'waiting')
        self.assertFalse(self.watch.active(self.owner))

    def test_expired_request_and_unconfirmed_hours_cannot_offer_invites(self):
        self.store.update_settings({'business_hours_confirmed': False})
        with self.assertRaises(StoreError):
            self.invite()
        self.store.update_settings({'business_hours_confirmed': True})
        self.now += timedelta(days=6)
        with self.assertRaises(StoreError):
            self.invite()


class InvitationAPI(unittest.TestCase):
    def test_invitation_requires_authenticated_actor_csrf_and_live_bot(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(Config(data_dir=Path(tmp), offline=True))
            store, bot = app.state.store, app.state.telegram
            store.update_settings({'business_hours_confirmed': True})
            day = (store.now().date() + timedelta(days=1)).isoformat()
            entry = app.state.desk.add_waitlist(
                customer_name='نمونه', phone='09000000001', service_id='haircut', date_from=day, date_to=day,
                actor_role='receptionist', idempotency_key=uuid.uuid4().hex)
            base = '/api/desk/waitlist/' + entry['id']
            path = base + '/invite'
            self.assertTrue(receptionist_allowed('POST', path))
            self.assertTrue(receptionist_allowed('POST', base + '/withdraw'))
            self.assertFalse(receptionist_allowed('GET', path))
            self.assertFalse(receptionist_allowed('POST', path + '/other'))
            body = {'expected_version': 1}
            with TestClient(app) as client:
                self.assertEqual(client.post(path, json=body).status_code, 401)
                headers = manager_headers(client)
                self.assertEqual(client.post(path, json=body).status_code, 403)
                self.assertEqual(client.post(path, json=body, headers=headers).status_code, 400)
                with patch.object(bot, 'status', return_value={'running': True, 'username': 'demo_bot'}), patch.object(bot, '_bot_id', 901):
                    for extra in ({'telegram_id': 3}, {'bot_id': 99}, {'actor_role': 'manager'}, {'expected_version': True}):
                        self.assertEqual(client.post(path, json={**body, **extra}, headers=headers).status_code, 422)
                    response = client.post(path, json=body, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                result = response.json()
                self.assertEqual(result['bot_username'], 'demo_bot')
                invitation = result['command']
                self.assertNotIn(invitation, client.get('/api/desk/waitlist').text)
                self.assertEqual(client.post(base + '/withdraw', json={'expected_version': result['version']},
                                             headers=headers).status_code, 200)
                self.assertNotIn('فعال شد', redeem(store, invitation, 'tg:901:10'))
