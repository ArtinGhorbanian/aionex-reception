"""Synthetic calendars and transport receipts. No network, contact or model calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from salon.desk import Desk
from salon.store import Store, StoreError
from salon.temporal import jalali_label
from salon.watch import AvailabilityWatch


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store._keeper.close)
        self.now = datetime(2026, 10, 1, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        self.day = self.now.date()
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        self.owner = 'tg:101:45'
        self.watch = AvailabilityWatch(self.store)

    def occupy(self, start=10, staff=None):
        customer = self.store.upsert_customer('آزمایشی', telegram_id=77)
        return self.store.create_appointment(customer['id'], 'haircut', self.now.replace(hour=start), staff_id=staff)

    def subscribe(self, **kw):
        return self.watch.subscribe(**dict(dict(owner=self.owner, service_id='haircut',
            day=self.day, consent=True, start='10:00', end='10:00'), **kw))

    def pause(self):
        appointment = self.occupy()
        row = self.subscribe()
        self.store.cancel_appointment(appointment['id'])
        return row

    def test_unsubscribed_databases_are_untouched(self):
        self.assertEqual(self.watch.owners(), [])
        self.assertEqual(self.watch.active(self.owner), [])
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertEqual(self.watch.cancel(self.owner), 0)
        self.assertEqual(self.watch.desk_statuses([]), {})
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='availability_watch'").fetchone())

    def test_requires_explicit_consent_owner_future_time_and_confirmed_schedule(self):
        for bad in [dict(consent=1), dict(consent=False), dict(consent='yes'), dict(owner=None),
                    dict(owner='  '), dict(day=None), dict(day='yesterday'), dict(start='08:00', end='08:00'),
                    dict(start='10:15', end='10:15'), dict(start='12:30'), dict(end='24:00'),
                    dict(service_id='invalid'), dict(staff_id='invalid'), dict(day=self.day + timedelta(days=61)),
                    dict(date_to=self.day + timedelta(days=1)), dict(desk_entry_id='missing')]:
            with self.subTest(bad=bad), self.assertRaises(StoreError):
                self.subscribe(**bad)
        self.store.update_settings({'business_hours_confirmed': False})
        with self.assertRaises(StoreError):
            self.subscribe()
        self.assertEqual(self.watch.owners(), [])

    def test_immediate_free_reply_no_future_push(self):
        response = self.subscribe(start='۱۰:۰۰', end='۱۰:۰۰')
        self.assertEqual(response['status'], 'available')
        self.assertEqual(response['slot']['time'], '10:00')
        self.assertIsNone(response['id'])
        self.assertFalse(response['created'])
        self.assertFalse(self.watch.active(self.owner))
        self.assertFalse(self.store.list_appointments(self.day))

    def test_by_owner_isolation_duplicates_and_cancel(self):
        appointment = self.occupy()
        first = self.subscribe()
        self.assertTrue(first['created'])
        again = self.subscribe()
        self.assertFalse(again['created'])
        self.assertEqual(first['id'], again['id'])
        other = self.subscribe(owner='tg:102:45')
        self.assertEqual(self.watch.owners('tg:101:'), [self.owner])
        self.assertEqual(self.watch.owners('tg:%:'), [])
        self.assertEqual(self.watch.cancel('tg:102:45', first['id']), 0)
        self.assertEqual(self.watch.cancel(self.owner), 1)
        self.assertEqual(self.watch.cancel(self.owner), 0)
        self.assertEqual(self.store.get_appointment(appointment['id'])['status'], 'confirmed')
        self.store.cancel_appointment(appointment['id'])
        self.assertIsNone(self.watch.claim(self.owner))
        notice = self.watch.claim('tg:102:45')
        self.assertEqual(notice['id'], other['id'])
        self.assertIn('۱۰:۰۰', notice['message'])
        self.assertIn(jalali_label(self.day), notice['message'])
        self.assertTrue(self.watch.finish(notice['token']))
        self.assertFalse(self.watch.finish(notice['token']))
        self.assertIsNone(self.watch.claim('tg:102:45'))

    def test_full_day_with_default_or_explicit_clocks_is_one_watch(self):
        desk = Desk(self.store)
        desk.create_closure(start_at=self.now.replace(hour=9), end_at=self.now.replace(hour=20),
                            idempotency_key=uuid4().hex, actor_role='manager', title='بسته')
        first = self.subscribe(start=None, end=None)
        again = self.subscribe(start='00:00', end='23:59')
        self.assertTrue(first['created'])
        self.assertFalse(again['created'])
        self.assertEqual(first['id'], again['id'])
        self.assertEqual(len(self.watch.active(self.owner)), 1)

    def test_expiry_at_slot_not_next_day(self):
        self.pause()
        self.now = self.now.replace(hour=10)
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertEqual(self.watch.owners(), [])
        self.assertEqual(self.watch.active(self.owner), [])

    def test_invalid_claim_retry_and_ambiguous_interruption(self):
        self.pause()
        notice = self.watch.claim(self.owner)
        self.assertFalse(self.watch.finish('unknown-token'))
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertEqual(self.watch.active(self.owner)[0]['status'], 'sending')
        self.assertNotIn('token', self.watch.active(self.owner)[0])
        self.now += timedelta(minutes=3)
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertFalse(self.watch.finish(notice['token'], 'retry'))
        self.assertEqual(self.watch.active(self.owner), [])

    def test_only_confirmed_rejection_retries_with_backoff_and_finite_attempts(self):
        self.pause()
        for delay in (35, 60, 240):
            notice = self.watch.claim(self.owner)
            self.assertTrue(self.watch.finish(notice['token'], 'retry', retry_after=35))
            self.now += timedelta(seconds=delay-1)
            self.assertFalse(self.watch.owners())
            self.assertIsNone(self.watch.claim(self.owner))
            self.now += timedelta(seconds=1)
        notice = self.watch.claim(self.owner)
        self.assertTrue(self.watch.finish(notice['token'], 'retry'))
        self.now += timedelta(minutes=10)
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertFalse(self.watch.active(self.owner))

    def test_recheck_on_retry_including_calendar_staff_and_business_settings(self):
        self.store.upsert_staff({'id': 'a', 'name': 'همکار الف'})
        self.store.upsert_staff({'id': 'b', 'name': 'همکار ب'})
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['a', 'b']})
        appointment = self.occupy(staff='a')
        free = self.subscribe()
        self.assertEqual(free['slot']['staff_id'], 'b')
        self.subscribe(staff_id='a')
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.cancel_appointment(appointment['id'])
        notice = self.watch.claim(self.owner)
        self.assertIn('همکار الف', notice['message'])
        self.assertTrue(self.watch.finish(notice['token'], 'retry'))
        self.now += timedelta(seconds=20)
        self.store.update_settings({'business_hours_confirmed': False})
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.update_settings({'business_hours_confirmed': True})
        self.store.upsert_staff({'id': 'a', 'name': 'همکار الف', 'active': False})
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.upsert_staff({'id': 'a', 'name': 'همکار الف'})
        self.store.upsert_calendar_block('busy', self.now.replace(hour=10), self.now.replace(hour=11))
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.delete_calendar_block('busy')
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['b']})
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['a']})
        self.assertEqual(self.watch.claim(self.owner)['slot']['staff_id'], 'a')

    def test_closure_duration_buffer_and_competing_booking(self):
        desk = Desk(self.store)
        closure = desk.create_closure(start_at=self.now.replace(hour=10), end_at=self.now.replace(hour=11),
            idempotency_key=uuid4().hex, actor_role='manager', title='بسته')
        self.subscribe()
        self.assertIsNone(self.watch.claim(self.owner))
        desk.delete_closure(closure['id'], actor_role='manager')
        booked = self.occupy(start=11)
        self.store.upsert_service({'id': 'haircut', 'duration_minutes': 90})
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.upsert_service({'id': 'haircut', 'duration_minutes': 60, 'buffer_after_minutes': 15})
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.upsert_service({'id': 'haircut', 'buffer_after_minutes': 0})
        second = self.occupy()
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.cancel_appointment(second['id'])
        self.assertEqual(self.watch.claim(self.owner)['slot']['time'], '10:00')
        self.assertEqual(self.store.get_appointment(booked['id'])['status'], 'confirmed')

    def test_different_staff_cannot_double_book_one_customer(self):
        for sid in ('a', 'b'):
            self.store.upsert_staff({'id': sid, 'name': sid})
        booking = self.occupy(staff='a')
        self.assertTrue(self.subscribe(owner='tg:101:77', staff_id='b')['created'])
        self.assertIsNone(self.watch.claim('tg:101:77'))
        self.store.cancel_appointment(booking['id'])
        self.assertEqual(self.watch.claim('tg:101:77')['slot']['staff_id'], 'b')

    def test_inclusive_range_with_alternative_and_rescheduled_booking(self):
        booking = self.occupy()
        self.assertTrue(self.subscribe(start='09:30', end='10:30')['created'])
        self.store.update_appointment(booking['id'], start_at=self.now.replace(hour=9))
        self.assertEqual(self.watch.claim(self.owner)['slot']['time'], '10:00')

    def test_rollback_of_first_subscription_includes_schema(self):
        with self.assertRaises(RuntimeError):
            with self.store.atomic():
                self.occupy()
                self.subscribe()
                raise RuntimeError
        self.test_unsubscribed_databases_are_untouched()

    def desk_entry(self, **changes):
        desk = Desk(self.store)
        row = desk.add_waitlist(**dict(dict(customer_name='مشتری', phone='09120000004', service_id='haircut',
            date_from=self.day, date_to=self.day + timedelta(days=2),
            idempotency_key=uuid4().hex, actor_role='manager'), **changes))
        return desk, row

    def test_operator_verified_contact_multiday_and_atomic_audit(self):
        desk, row = self.desk_entry()
        details = dict(desk_entry_id=row['id'], date_to=row['date_to'])
        with self.assertRaises(StoreError):
            self.subscribe(**details)
        self.store.upsert_customer('مشتری', row['phone'], telegram_id=45)
        for kwargs in (dict(owner='tg:101:46'), dict(owner='demo:101:45'), dict(owner='web:45'),
                       dict(service_id='nails'), dict(date_to=self.day)):
            with self.assertRaises(StoreError):
                self.subscribe(**(details | kwargs))
        self.occupy()
        self.subscribe(**details)
        self.assertEqual(self.watch.desk_status(row['id']), 'waiting')
        notice = self.watch.claim(self.owner)
        self.assertEqual(notice['slot']['start_at'][:10], (self.day+timedelta(days=1)).isoformat())
        self.assertNotIn(row['phone'], str(notice))
        self.assertEqual(self.watch.desk_status(row['id']), 'sending')
        self.assertTrue(self.watch.finish(notice['token']))
        self.assertEqual(self.watch.desk_statuses([row['id'], 'missing']), {row['id']: 'sent'})
        entry = desk.waitlist()[0]
        self.assertEqual(entry['status'], 'contacted')
        self.assertEqual(entry['version'], 2)
        self.assertEqual(desk.audit()[0]['actor_role'], 'system')
        self.assertNotIn(row['phone'], str(desk.audit()))
        self.assertNotIn(self.owner, str(desk.audit()))
        self.assertIsNone(self.watch.claim(self.owner))

    def test_invitation_rechecks_identity_change_before_delivery(self):
        _, row = self.desk_entry()
        self.subscribe(desk_entry_id=row['id'], date_to=row['date_to'], invited=True)
        self.store.upsert_customer('مشتری دیگر', row['phone'], telegram_id=89)
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertEqual(self.watch.desk_status(row['id']), 'cancelled')
        with self.assertRaises(StoreError):
            self.subscribe(desk_entry_id=row['id'], date_to=row['date_to'], invited=True)

    def test_cancellation_before_send_no_contact_or_automatic_reopening(self):
        desk, row = self.desk_entry()
        self.subscribe(desk_entry_id=row['id'], date_to=row['date_to'], invited=True)
        desk.update_waitlist(row['id'], status='cancelled', expected_version=1, actor_role='manager')
        self.assertIsNone(self.watch.claim(self.owner))
        self.assertEqual(self.watch.desk_status(row['id']), 'cancelled')
        self.assertFalse(self.watch.owners())

    def test_claim_survives_process_restart_and_contention(self):
        with TemporaryDirectory() as d:
            stores = [Store(Path(d) / 'watch.sqlite3') for _ in range(2)]
            for store in stores:
                store.now = lambda: self.now
            stores[0].update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
            customer = stores[0].upsert_customer('آزمایشی', telegram_id=77)
            a = stores[0].create_appointment(customer['id'], 'haircut', self.now.replace(hour=10))
            watches = list(map(AvailabilityWatch, stores))
            def subscribe(i):
                return watches[i%2].subscribe(self.owner, 'haircut', self.day, consent=True, start='10:00', end='10:00')
            with ThreadPoolExecutor(6) as pool:
                rows = list(pool.map(subscribe, range(6)))
                self.assertEqual(sum(r['created'] for r in rows), 1)
                stores[0].cancel_appointment(a['id'])
                notices = list(pool.map(lambda i: watches[i%2].claim(self.owner), range(6)))
            self.assertEqual(sum(bool(n) for n in notices), 1)
            n = next(n for n in notices if n)
            reopened = Store(Path(d) / 'watch.sqlite3')
            reopened.now = lambda: self.now
            self.assertIsNone(AvailabilityWatch(reopened).claim(self.owner))
            self.assertTrue(AvailabilityWatch(reopened).finish(n['token']))
            self.assertIsNone(watches[0].claim(self.owner))

    def test_invite_excludes_user_booked_by_phone_under_other_staff(self):
        for sid in ('a', 'b'):
            self.store.upsert_staff({'id': sid, 'name': sid})
        _, row = self.desk_entry(staff_id='b', date_to=self.day)
        customer = self.store.upsert_customer('آزمایشی', row['phone'])
        booking = self.store.create_appointment(customer['id'], 'haircut', self.now.replace(hour=10), staff_id='a')
        self.subscribe(desk_entry_id=row['id'], staff_id='b', invited=True)
        self.assertIsNone(self.watch.claim(self.owner))
        self.store.cancel_appointment(booking['id'])
        self.assertEqual(self.watch.claim(self.owner)['slot']['staff_id'], 'b')

    def test_demo_telegram_generation_isolation(self):
        for sid in ('a', 'b'):
            self.store.upsert_staff({'id': sid, 'name': sid})
        owner = 'demo:901:77:initial'
        booking = self.occupy(staff='a')
        self.assertTrue(self.subscribe(owner=owner, staff_id='b')['created'])
        self.assertIsNone(self.watch.claim(owner))
        self.store.cancel_appointment(booking['id'])
        self.assertIsNone(self.watch.claim('demo:901:77:relinked'))
        self.assertIsNotNone(self.watch.claim(owner))

    def test_definite_failure_and_uncertainty_never_retry_or_mark_contacted(self):
        for outcome in ('failed', 'unknown'):
            with self.subTest(outcome=outcome):
                desk, row = self.desk_entry(phone='0912000000' + ('3' if outcome == 'failed' else '5'))
                self.subscribe(desk_entry_id=row['id'], date_to=row['date_to'], invited=True)
                notice = self.watch.claim(self.owner)
                self.assertTrue(self.watch.finish(notice['token'], outcome))
                self.assertEqual(self.watch.desk_status(row['id']), outcome)
                self.assertIsNone(self.watch.claim(self.owner))
                self.assertTrue(all(entry['status'] == 'waiting' for entry in desk.waitlist()))

    def test_unrelated_calendar_stays_untouched_until_desk_request_enters_booking_horizon(self):
        first = self.day + timedelta(days=61)
        _, row = self.desk_entry(date_from=first, date_to=first)
        self.subscribe(day=first, desk_entry_id=row['id'], invited=True)
        self.assertIsNone(self.watch.claim(self.owner))
        self.now += timedelta(days=1)
        self.assertEqual(self.watch.claim(self.owner)['slot']['start_at'][:10], first.isoformat())

    def test_withdrawing_watch_between_claim_and_receipt_invalidates_receipt(self):
        _, row = self.desk_entry()
        self.subscribe(desk_entry_id=row['id'], date_to=row['date_to'], invited=True)
        notice = self.watch.claim(self.owner)
        self.assertEqual(self.watch.cancel_desk(row['id']), 1)
        self.assertFalse(self.watch.finish(notice['token']))
        self.assertEqual(self.watch.desk_status(row['id']), 'cancelled')
        self.assertFalse(self.watch.active(self.owner))
