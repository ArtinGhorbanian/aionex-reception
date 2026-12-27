"""Memory-only private chat and watch tests. No polling, HTTP or model."""
import asyncio
from contextlib import nullcontext
from datetime import datetime
import sqlite3
import threading
from types import SimpleNamespace
import unittest

from public_demo.telegram import TelegramGateway
from salon.store import Store
from salon.watch import AvailabilityWatch
from salon.watch_chat import current_owner
from tests.test_demo_telegram import FakeTelegram, update


class AlertStopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = store = Store(':memory:')
        self.addCleanup(store._keeper.close)
        store.now = lambda: datetime(2026, 10, 1, 8, tzinfo=store.timezone)
        store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        customer = store.upsert_customer('آزمایشی', telegram_id=77)
        self.appointment = store.create_appointment(customer['id'], 'haircut', store.now().replace(hour=10))
        store.set_session('demo:consent', {'accepted': True})
        self.owner = 'demo:12345:55:current'
        self.preview = 'watch-preview:' + self.owner
        store.set_session(self.preview, {'code': '12345'})
        self.watch = AvailabilityWatch(store)
        self.subscribe(self.owner)
        self.turns = []
        self.tenant = SimpleNamespace(id='one', store=store, assistant=SimpleNamespace(respond=self.respond))
        registry = SimpleNamespace(connection=store.connection, lease=nullcontext,
                                   resolve_telegram=lambda user: self.tenant if user == 55 else None,
                                   record_interaction=lambda *a: None)
        with store.connection(True) as db:
            db.execute("CREATE TABLE tenants AS SELECT 'one' AS id, 9999999999 AS expires")
            db.execute("CREATE TABLE telegram_links AS SELECT '55' AS telegram_id, 'one' AS tenant_id")
            db.execute("CREATE TABLE watch_bindings AS SELECT *, 'current' AS generation FROM telegram_links")
        delivery = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(delivery.close)
        delivery.row_factory = sqlite3.Row

        class MemoryGateway(TelegramGateway):
            def connection(self):
                return nullcontext(delivery)

        self.api = FakeTelegram()
        self.gateway = MemoryGateway(registry, '', ':memory:', api=self.api)
        self.gateway.bot_id = 12345
        delivery.execute("INSERT INTO demo_telegram_bot(bot_id,username) VALUES(12345,'demo')")

    def subscribe(self, owner):
        self.watch.subscribe(owner, 'haircut', self.store.now().date(), start='10:00', end='10:00', consent=True)

    def respond(self, text, *args, **kwargs):
        self.turns.append(text)
        if text == 'خبرم کن':
            self.store.set_session(self.preview, {'code': '33333'})
            return {'answer': 'preview', 'watch_confirm': '33333'}
        if text == 'تایید اعلان 33333':
            self.subscribe(current_owner())
            return {'answer': 'active', 'watch_active': True}
        return {'answer': 'ordinary'}

    def run_worker(self):
        task = asyncio.create_task(self.gateway._worker())

        async def close():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(close)

    async def test_full_queue_stops_only_current_binding_and_invalidates_claim(self):
        for owner in ('demo:12345:55:old', 'web:demo-customer', 'demo:12345:77:other'):
            self.subscribe(owner)
        self.store.cancel_appointment(self.appointment['id'])
        claim = self.watch.claim(self.owner)
        self.gateway._queue = asyncio.Queue(maxsize=1)
        await self.gateway.enqueue(update(1, 66, 'سلام'))
        self.assertTrue(await self.gateway.enqueue(update(2, 55, 'لغو اعلان‌ها')))
        self.assertFalse(self.watch.can_send(self.owner, claim['token']))
        self.assertFalse(self.store.get_session(self.preview))
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(self.api.calls[0][1]['chat_id'], 55)
        for owner in ('demo:12345:55:old', 'web:demo-customer', 'demo:12345:77:other'):
            self.assertTrue(self.watch.active(owner))

    async def test_pending_and_per_minute_limits_do_not_revive_queued_alerts(self):
        for uid, text in enumerate(['خبرم کن', 'تایید اعلان 33333'] + ['خدمات'] * 20, 1):
            await self.gateway.enqueue(update(uid, 55, text))
        self.assertEqual(self.gateway._pending[55], 8)
        self.assertTrue(await self.gateway.enqueue(update(23, 55, '/stop')))
        self.assertFalse(await self.gateway.enqueue(update(23, 55, '/stop')))
        await self.gateway.enqueue(update(24, 55, '/unwatch'))
        self.assertEqual(len(self.api.calls), 1)
        self.run_worker()
        await asyncio.wait_for(self.gateway._queue.join(), 3)
        self.assertEqual(self.turns, ['خدمات'] * 6)
        self.assertFalse(self.watch.active(self.owner))
        self.assertFalse(self.store.get_session(self.preview))
        self.assertEqual(self.gateway._stop_through, {})
        self.subscribe(self.owner)
        self.assertTrue(self.watch.active(self.owner))  # The existing appointment still blocks the slot.

    async def test_in_progress_preview_cannot_return_after_stop_but_fresh_turn_can(self):
        started, release = threading.Event(), threading.Event()

        def delayed(*args, **kwargs):
            started.set()
            release.wait(3)
            return self.respond(*args, **kwargs)

        self.tenant.assistant.respond = delayed
        self.run_worker()
        await self.gateway.enqueue(update(1, 55, 'خبرم کن'))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        try:
            await self.gateway.enqueue(update(2, 55, '/stop@' + self.gateway.username))
        finally:
            release.set()
        await asyncio.wait_for(self.gateway._queue.join(), 3)
        self.assertFalse(self.store.get_session(self.preview))
        self.assertFalse(self.watch.active(self.owner))
        self.assertEqual(len(self.api.calls), 1)
        await self.gateway.enqueue(update(3, 55, 'خبرم کن'))
        await asyncio.wait_for(self.gateway._queue.join(), 3)
        self.assertEqual(self.store.get_session(self.preview), {'code': '33333'})

    async def test_stop_during_final_binding_check_suppresses_stale_confirmation_prompt(self):
        started, release = threading.Event(), threading.Event()
        resolve = self.gateway.registry.resolve_telegram

        def delayed(user):
            if self.turns and not started.is_set():
                started.set()
                release.wait(3)
            return resolve(user)

        self.gateway.registry.resolve_telegram = delayed
        self.run_worker()
        await self.gateway.enqueue(update(1, 55, 'خبرم کن'))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        try:
            await self.gateway.enqueue(update(2, 55, '/unwatch'))
        finally:
            release.set()
        await asyncio.wait_for(self.gateway._queue.join(), 3)
        self.assertFalse(self.store.get_session(self.preview))
        self.assertEqual(len(self.api.calls), 1)
        self.assertNotEqual(self.api.calls[0][1]['text'], 'preview')

    async def test_only_recent_verified_bound_private_sender_can_stop(self):
        invalid = [update(1, 55, '/stop', chat_type='group'), update(2, 55, '/stop', date=1),
                   update(3, 55, '/stop'), update(4, 55, '/stop'), update(5, 88, '/stop')]
        invalid[2]['message']['chat']['id'] = 999
        invalid[3]['message']['from']['is_bot'] = True
        for event in invalid:
            await self.gateway.enqueue(event)
        self.store.set_session('demo:consent', {'accepted': False})
        await self.gateway.enqueue(update(6, 55, 'لغو اعلان'))
        self.assertTrue(self.watch.active(self.owner))
        self.assertEqual(self.store.get_session(self.preview), {'code': '12345'})
        self.assertEqual(self.api.calls, [])
