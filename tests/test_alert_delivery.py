"""Cross-channel alert checks with synthetic clients and a fake Telegram transport."""
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
from public_demo import alerts
from public_demo.app import create_app, COOKIE
from public_demo.config import DemoConfig
from public_demo.seed import seed
from public_demo.telegram import TelegramGateway, EXPECTED_USERNAME
from salon.assistant import Assistant
from salon.store import Store
from salon.telegram import TelegramRunner, TelegramRequestError
from salon.watch import AvailabilityWatch
from tests.test_demo_telegram import FakeTelegram, update


REQUEST = 'اگر فردا ساعت ۱۶ برای کوتاهی خالی شد خبرم کن'


def fill(store):
    start = (store.now() + timedelta(days=1)).replace(hour=16, minute=0, second=0, microsecond=0)
    return store.create_appointment(store.upsert_customer('آزمایش')['id'], 'haircut', start)['id']


class DemoAlerts(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.config = DemoConfig(data_dir=Path(work.name) / 'data', telegram_username=EXPECTED_USERNAME)
        self.app = create_app(self.config)
        self.reg = self.app.state.registry
        self.client = TestClient(self.app, base_url='https://aionex-ai.com')
        self.addCleanup(self.client.close)
        self.headers = {'X-CSRF-Token': self.client.get('/demo/api/bootstrap').json()['csrf_token']}
        self.tenant = self.reg.resolve(self.client.cookies.get(COOKIE))
        self.store = self.tenant.store
        self.booking = fill(self.store)

    def send(self, message):
        response = self.client.post('/demo/api/demo/web-chat', headers=self.headers,
                                    json={'message': message, 'consent': True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def status(self):
        return self.client.get('/demo/api/demo/alerts').json()

    def enroll(self):
        code = self.send(REQUEST)['watch_confirm']
        self.assertTrue(self.send('تایید اعلان ' + code)['watch_active'])

    def test_explicit_code_does_not_change_booking_and_arrives_once_after_restart(self):
        unavailable = self.send('فردا ساعت ۱۶ برای کوتاهی وقت دارید؟')
        self.assertIn('خبرم کن', unavailable['answer'])
        preview = self.send('خبرم کن')
        self.assertIn('۱۶:۰۰', preview['answer'])
        self.assertFalse(self.status()['watch_active'])
        self.assertIn('معتبر نیست', self.send('تایید اعلان 00000')['answer'])
        self.assertFalse(self.status()['watch_active'])
        self.assertTrue(self.send('تایید اعلان ' + preview['watch_confirm'])['watch_active'])
        self.assertEqual(self.store.get_appointment(self.booking)['status'], 'confirmed')
        asyncio.run(alerts.dispatch(self.reg))
        self.assertEqual(self.status()['last_alert'], 0)
        self.store.cancel_appointment(self.booking)
        reopened = create_app(self.config).state.registry
        asyncio.run(alerts.dispatch(reopened))
        asyncio.run(alerts.dispatch(self.reg))
        self.assertFalse(self.status()['watch_active'])
        self.assertGreater(self.status()['last_alert'], 0)
        rows = self.store.get_messages(alerts.SESSION)
        self.assertEqual(sum('وقت آزاد پیدا شد' in m['content'] for m in rows), 1)
        self.assertIn('۱۶:۰۰', rows[-1]['content'])
        self.assertEqual(self.store.get_appointment(self.booking)['status'], 'cancelled')
        with TestClient(self.app, base_url='https://aionex-ai.com') as other:
            self.assertEqual(other.get('/demo/api/demo/alerts').status_code, 401)
            other.get('/demo/api/bootstrap')
            self.assertEqual(other.get('/demo/api/demo/alerts').json(), {'watch_active':False,'last_alert':0})

    def test_unindexed_consent_recovered_on_restart(self):
        self.enroll()
        with self.reg.connection(True) as db:
            db.execute("DELETE FROM watch_routes")
        self.store.cancel_appointment(self.booking)
        reopened = create_app(self.config).state.registry
        alerts.repair_routes(reopened)
        alerts.repair_routes(reopened)
        asyncio.run(alerts.dispatch(reopened))
        self.assertGreater(self.status()['last_alert'], 0)
        self.assertFalse(self.status()['watch_active'])

    def test_cancel_and_expired_confirmations(self):
        code = self.send(REQUEST)['watch_confirm']
        old = self.store.now()
        self.store.now = lambda: old + timedelta(minutes=11)
        self.assertIn('معتبر نیست', self.send('تایید اعلان ' + code)['answer'])
        self.assertFalse(self.status()['watch_active'])
        self.enroll()
        self.assertFalse(self.send('لغو اعلان')['watch_active'])
        self.store.cancel_appointment(self.booking)
        asyncio.run(alerts.dispatch(self.reg))
        self.assertEqual(self.status()['last_alert'], 0)

    def test_already_available_does_not_subscribe(self):
        code = self.send(REQUEST)['watch_confirm']
        self.store.cancel_appointment(self.booking)
        self.assertIn('همین حالا آزاد', self.send('تایید اعلان ' + code)['answer'])
        self.assertFalse(self.status()['watch_active'])

    def test_anonymous_web_cannot_opt_in_linked_telegram(self):
        self.reg.set_consent(self.tenant, True)
        link = self.reg.issue_link(self.tenant.id)
        self.reg.consume_link(link['url'].split('start=')[1], 123)
        r = self.client.post('/demo/api/customer-chat', headers=self.headers,
                             json={'message': REQUEST,'consent':True})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('watch_confirm', r.json())
        self.enroll()
        self.assertEqual(AvailabilityWatch(self.store).owners(), [alerts.WEB])

    async def paired(self, stop=None):
        self.reg.set_consent(self.tenant, True)
        def pair():
            link = self.reg.issue_link(self.tenant.id)
            self.reg.consume_link(link['url'].split('start=')[1], 45)
        pair()
        api = FakeTelegram()
        gateway = TelegramGateway(self.reg, '', self.config.data_dir / 'fake.sqlite3', api=api)
        await gateway.start(consent=True)
        try:
            async def post(i, text):
                await gateway.enqueue(update(i, 45, text))
                await gateway._queue.join()
                return [p['text'] for m,p in api.calls if m=='sendMessage'][-1]
            answer = await post(1, REQUEST)
            await post(2, re.search('تایید اعلان [۰-۹]+', answer)[0])
            self.assertEqual(len(AvailabilityWatch(self.store).owners()), 1)
            if stop == 'rebind':
                pair()
            elif stop == 'revoke':
                self.reg.set_consent(self.tenant, False)
            self.store.cancel_appointment(self.booking)
            await alerts.dispatch(self.reg, gateway)
            await alerts.dispatch(self.reg, gateway)
            sent = [p for m,p in api.calls if m=='sendMessage' and 'وقت آزاد پیدا شد' in p['text']]
            self.assertEqual([x['chat_id'] for x in sent], [] if stop else [45])
        finally:
            await gateway.stop()

    def test_telegram_stays_in_bound_demo(self):
        asyncio.run(self.paired())

    def test_repairing_invalidates_old_alerts(self):
        asyncio.run(self.paired('rebind'))

    def test_consent_revocation_stops_delivery(self):
        asyncio.run(self.paired('revoke'))


class PrivateTelegramAlerts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store._keeper.close)
        seed(self.store)
        self.booking = fill(self.store)
        self.bot = Assistant(self.store, SimpleNamespace(search=lambda *a, **k: []), {'offline':True})
        self.runner = TelegramRunner(self.bot, {'offline':False})
        self.runner._bot_id = 71
        self.runner._min_user_interval = 0
        self.runner._ensure_delivery_transport = AsyncMock(return_value=71)
        self.runner._call = AsyncMock(return_value={'message_id':200})
        self.runner.status = Mock(return_value={'running':True})
        self.addAsyncCleanup(self.runner.stop)
        self.w = AvailabilityWatch(self.store)
        reply = await self.send(1, REQUEST)
        self.assertIn('تایید اعلان', reply)
        await self.send(2, re.search('تایید اعلان [۰-۹]+', reply)[0])
        self.assertEqual(self.w.owners(), ['tg:71:45'])
        self.runner._call.reset_mock()

    async def send(self, uid, text):
        await self.runner._handle_update(update(uid, 45, text), self.runner._delivery_key(uid), {})
        return self.runner._call.await_args.kwargs['text'] if self.runner._call.await_args else None

    async def test_desk_invite_through_bot_to_confirmed_delivery(self):
        from salon.desk import Desk
        from salon.watch_invites import issue
        await self.send(3, 'لغو اعلان')
        day = (self.store.now() + timedelta(days=1)).date().isoformat()
        desk = Desk(self.store)
        entry = desk.add_waitlist(customer_name='مشتری آزمایشی', phone='09000000001', service_id='haircut',
                                  date_from=day, date_to=day, actor_role='manager', idempotency_key='sample-waitlist-123')
        command = issue(desk, entry['id'], entry['version'], actor_role='manager', bot_id=71)['command']
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.assertIn('فعال شد', await self.send(4, command))
        with self.store.connection() as db:
            self.assertNotIn(command.split()[1], str(list(db.iterdump())))
        self.runner._call.reset_mock()
        self.assertEqual(await self.runner.dispatch_alerts(), 1)
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.runner._call.assert_awaited_once()
        self.assertEqual(self.runner._call.await_args.kwargs['chat_id'], 45)
        self.assertEqual(desk.waitlist()[0]['status'], 'contacted')

    async def test_withdrawal_while_reserving_outgoing_prevents_send(self):
        self.store.cancel_appointment(self.booking)
        reserve = self.runner.live_chat.reserve_outgoing

        def withdraw(*args, **kwargs):
            result = reserve(*args, **kwargs)
            self.w.cancel('tg:71:45')
            return result

        self.runner.live_chat.reserve_outgoing = withdraw
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.runner._call.assert_not_awaited()

    async def test_time_spent_syncing_counts_against_confirmation_window(self):
        await self.send(3, 'لغو اعلان')
        reply = await self.send(4, REQUEST)
        old = self.store.now()

        def slow_sync():
            self.store.now = lambda: old + timedelta(minutes=11)
            return True

        self.bot._sync_before_confirmation = slow_sync
        self.assertIn('مهلت', await self.send(5, re.search('تایید اعلان [۰-۹]+', reply)[0]))
        self.assertFalse(self.w.owners())

    async def test_real_flow_parallel_sweeps_once(self):
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.store.cancel_appointment(self.booking)
        counts = await asyncio.gather(*(self.runner.dispatch_alerts() for _ in range(6)))
        self.assertEqual(sum(counts), 1)
        self.runner._call.assert_awaited_once()
        self.assertEqual(self.runner._call.await_args.kwargs['chat_id'], 45)
        self.assertIn('۱۶:۰۰', self.runner._call.await_args.kwargs['text'])
        self.assertEqual(self.w.owners(), [])

    async def test_suppressed_after_takeover_and_manual_opt_out(self):
        conv = self.bot.live_chat.get_by_chat(71, 45)
        self.bot.live_chat.set_mode(conv['id'], 'manual')
        self.store.cancel_appointment(self.booking)
        await self.runner.dispatch_alerts()
        self.assertEqual(self.w.owners(), ['tg:71:45'])
        await self.send(3, 'لغو اعلان')
        self.assertEqual(self.w.owners(), [])
        self.runner._call.assert_not_awaited()

    async def test_ambiguous_delivery_is_not_replayed(self):
        self.store.cancel_appointment(self.booking)
        self.runner._call.side_effect = TimeoutError()
        await self.runner.dispatch_alerts()
        await self.runner.dispatch_alerts()
        self.runner._call.assert_awaited_once()
        self.assertEqual(self.w.owners(), [])

    async def test_rate_limit_retries_only_after_backoff(self):
        self.store.cancel_appointment(self.booking)
        self.runner._call.side_effect = [TelegramRequestError('sendMessage',429), {'message_id':721}]
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.assertTrue(self.w.active('tg:71:45'))
        now = self.store.now()
        self.store.now = lambda: now + timedelta(minutes=16)
        self.assertEqual(await self.runner.dispatch_alerts(), 1)

    async def test_telegram_retry_after_persists_beyond_a_restart(self):
        self.store.cancel_appointment(self.booking)
        self.runner._call.side_effect = [TelegramRequestError('sendMessage', 429, 120), {'message_id': 722}]
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.runner._watch_paused_until = 0  # Simulate a fresh transport.
        now = self.store.now()
        self.store.now = lambda: now + timedelta(seconds=90)
        self.assertEqual(await self.runner.dispatch_alerts(), 0)
        self.store.now = lambda: now + timedelta(seconds=121)
        self.assertEqual(await self.runner.dispatch_alerts(), 1)

    async def test_incomplete_remote_calendar_is_not_available(self):
        self.bot.calendar = SimpleNamespace(status=lambda: {'authorized':True,'last_sync_at':'yesterday'},
                                            sync=lambda: {'complete':False})
        self.store.cancel_appointment(self.booking)
        await self.runner.dispatch_alerts()
        self.runner._call.assert_not_awaited()
        self.assertEqual(self.w.owners(), ['tg:71:45'])
