"""Staff qualifications and cleanup occupancy on isolated ledgers only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from zoneinfo import ZoneInfo

from salon.assistant import Assistant
from salon.desk import Desk
from salon.knowledge import KnowledgeBase
from salon.store import Store, StoreError, SlotUnavailable, StaffSelectionRequired, ServiceChanged


class CapacityFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'salon.db'
        self.store = Store(self.path)
        self.store.now = lambda: datetime(2026, 9, 15, 8, tzinfo=ZoneInfo('Asia/Tehran'))
        self.store.update_settings({'work_days': list(range(7)), 'business_hours_confirmed': True})
        for ident, name in [('a', 'آزاده'), ('b', 'بهاره')]:
            self.store.upsert_staff({'id': ident, 'name': name})
        self.service = self.store.upsert_service({'id': 'haircut', 'name': 'کوتاهی', 'duration_minutes': 60,
            'price_toman': 400000, 'buffer_after_minutes': 30, 'allowed_staff_ids': ['a', 'b']})
        self.one = self.store.upsert_customer('مریم', '09123456789')
        self.two = self.store.upsert_customer('نرگس', '09123456788')

    def tearDown(self):
        self.temp.cleanup()

    def book(self, hour='10:00', **kwargs):
        return self.store.create_appointment(**{'customer_id': self.one['id'], 'service_id': 'haircut',
            'start_at': '2026-09-16T' + hour + ':00+03:30', 'staff_id': 'a', **kwargs})

    def times(self, **kwargs):
        return [slot['time'] for slot in self.store.available_slots('2026-09-16', 'haircut', 'a', **kwargs)]


class CapacityTests(CapacityFixture, unittest.TestCase):
    def test_explicit_qualified_active_staff_is_required(self):
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['a']})
        for member in (None, 'b'):
            with self.subTest(staff=member):
                with self.assertRaises(StaffSelectionRequired):
                    self.book(staff_id=member)
                with self.assertRaises(StaffSelectionRequired):
                    self.store.available_slots('2026-09-16', 'haircut', member)
        self.store.upsert_staff({'id': 'a', 'name': 'آزاده', 'active': False})
        with self.assertRaises(StoreError):
            self.book()
        self.assertEqual(self.store.list_services()[0]['allowed_staff_ids'], ['a'])

    def test_catalog_partial_update_keeps_capacity_rules(self):
        changed = self.store.upsert_service({'id': 'haircut', 'name': 'کوتاهی تازه'})
        self.assertEqual(changed['allowed_staff_ids'], ['a', 'b'])
        self.assertEqual(changed['buffer_after_minutes'], 30)
        with self.assertRaises(StoreError):
            self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['missing']})
        for invalid in (-1, 241, True, 2.5, None):
            with self.assertRaises(StoreError):
                self.store.upsert_service({'id': 'haircut', 'buffer_after_minutes': invalid})
        self.assertEqual(self.store.list_services()[0]['buffer_after_minutes'], 30)

    def test_existing_unrestricted_service_still_allows_unassigned_staff(self):
        service = next(item for item in self.store.list_services() if item['id'] == 'nails')
        self.assertEqual((service['allowed_staff_ids'], service['buffer_after_minutes']), ([], 0))
        self.assertIsNone(self.book(service_id='nails', staff_id=None)['staff_id'])

    def test_cleanup_blocks_both_ends_but_exact_boundary_is_bookable(self):
        booked = self.book()
        self.assertEqual(booked['end_at'][11:16], '11:00')
        self.assertEqual(booked['occupied_until'][11:16], '11:30')
        times = self.times()
        self.assertNotIn('09:00', times)  # New cleanup would overlap 10:00.
        self.assertNotIn('11:00', times)  # Existing cleanup lasts to 11:30.
        self.assertIn('11:30', times)
        for clock in ('09:00', '11:00'):
            with self.assertRaises(SlotUnavailable):
                self.book(clock, customer_id=self.two['id'])
        self.assertEqual(self.book('11:30', customer_id=self.two['id'])['time'], '11:30')

    def test_cleanup_is_per_staff_but_unassigned_capacity_remains_conservative(self):
        self.book()
        self.book(staff_id='b', customer_id=self.two['id'])
        with self.assertRaises(SlotUnavailable):
            self.book(service_id='nails', staff_id=None, customer_id=self.two['id'])

    def test_customer_cannot_book_overlapping_distinct_specialists(self):
        self.book()
        with self.assertRaises(SlotUnavailable):
            self.book(staff_id='b')

    def test_cleanup_must_fit_inside_opening_hours(self):
        self.assertNotIn('19:00', self.times())
        with self.assertRaises(StoreError):
            self.book('19:00')
        self.assertEqual(self.book('18:30')['occupied_until'][11:16], '20:00')

    def test_catalog_changes_do_not_rewrite_committed_duration_price_or_cleanup(self):
        booked = self.book(idempotency_key='existing')
        self.store.upsert_service({'id': 'haircut', 'duration_minutes': 90, 'price_toman': 900000, 'buffer_after_minutes': 90})
        same = self.store.get_appointment(booked['id'])
        self.assertEqual((same['duration_minutes'], same['price_toman'], same['buffer_after_minutes']), (60, 400000, 30))
        self.assertEqual(self.book(idempotency_key='existing')['id'], booked['id'])
        moved = self.store.update_appointment(booked['id'], start_at='2026-09-16T12:00:00+03:30')
        self.assertEqual((moved['end_at'][11:16], moved['occupied_until'][11:16]), ('13:00', '13:30'))
        self.assertIn('18:30', self.times(appointment_id=booked['id']))
        self.assertNotIn('18:30', self.times())

    def test_changing_service_uses_new_duration_price_and_buffer(self):
        booked = self.book()
        self.store.upsert_service({'id': 'nails', 'buffer_after_minutes': 45, 'price_toman': 700000})
        changed = self.store.update_appointment(booked['id'], service_id='nails')
        self.assertEqual((changed['duration_minutes'], changed['price_toman'], changed['buffer_after_minutes']), (90, 700000, 45))

    def test_reactivation_cannot_ignore_new_eligibility_or_cleanup_collision(self):
        original = self.book()
        self.store.cancel_appointment(original['id'])
        self.book('11:00', customer_id=self.two['id'])
        with self.assertRaises(SlotUnavailable):
            self.store.update_appointment(original['id'], status='confirmed')
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['b']})
        with self.assertRaises(StaffSelectionRequired):
            self.store.update_appointment(original['id'], status='confirmed')
        self.assertEqual(self.store.get_appointment(original['id'])['status'], 'cancelled')

    def test_catalog_restriction_change_never_cancels_existing_booking(self):
        original = self.book()
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['b']})
        self.store.upsert_staff({'id': 'a', 'name': 'آزاده', 'active': False})
        updated = self.store.update_appointment(original['id'], notes='با مشتری هماهنگ شد')
        self.assertEqual(updated['status'], 'confirmed')
        with self.assertRaises(StaffSelectionRequired):
            self.store.update_appointment(original['id'], start_at='2026-09-16T14:00:00+03:30')
        self.assertEqual(self.store.get_appointment(original['id'])['time'], '10:00')

    def test_closure_cannot_take_cleanup_time_and_booking_cannot_cross_closure(self):
        desk = Desk(self.store)
        original = self.book()
        args = {'start_at': '2026-09-16T11:00:00+03:30', 'end_at': '2026-09-16T12:00:00+03:30',
                'title': 'مرخصی', 'staff_id': 'a', 'actor_role': 'manager', 'idempotency_key': 'closure-capacity-one'}
        with self.assertRaises(SlotUnavailable):
            desk.create_closure(**args)
        self.store.cancel_appointment(original['id'])
        desk.create_closure(**args)
        with self.assertRaises(SlotUnavailable):
            self.book()
        self.assertNotIn('10:00', self.times())
        self.book(staff_id='b', customer_id=self.two['id'])

    def test_simultaneous_booking_and_closure_commit_exactly_one(self):
        desk = Desk(self.store)
        ready = threading.Barrier(2)
        def make_booking():
            ready.wait(3)
            try:
                self.book()
                return 'booked'
            except SlotUnavailable:
                return 'rejected'
        def make_closure():
            ready.wait(3)
            try:
                desk.create_closure(start_at='2026-09-16T11:00:00+03:30', end_at='2026-09-16T12:00:00+03:30',
                    title='مرخصی', staff_id='a', actor_role='manager', idempotency_key='race-closure-buffer')
                return 'closed'
            except SlotUnavailable:
                return 'rejected'
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(make_booking), pool.submit(make_closure)]
            outcomes = [item.result(10) for item in futures]
        self.assertEqual(outcomes.count('rejected'), 1)
        self.assertEqual(len(self.store.list_appointments()) + len(desk.closures()), 1)

    def test_database_trigger_protects_writers_that_do_not_use_store_validation(self):
        booked = self.book()
        self.store.cancel_appointment(booked['id'])
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['b']})
        with closing(sqlite3.connect(self.path)) as raw, raw:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'staff_eligibility'):
                raw.execute("UPDATE appointments SET status='confirmed' WHERE id=?", (booked['id'],))
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['a', 'b']})
        self.book('11:00', customer_id=self.two['id'])
        with closing(sqlite3.connect(self.path)) as raw, raw:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'slot_overlap'):
                raw.execute("UPDATE appointments SET status='confirmed' WHERE id=?", (booked['id'],))

    def test_booking_review_detects_capacity_change(self):
        snapshot = Assistant._service_snapshot(self.service)
        self.store.upsert_service({'id': 'haircut', 'buffer_after_minutes': 45})
        with self.assertRaises(ServiceChanged):
            self.book(expected_service=snapshot)
        self.assertEqual(self.store.list_appointments(), [])

    def test_independent_sqlite_writer_races_cleanup_boundary_safely(self):
        ready = threading.Barrier(2)
        def controlled_writer():
            ready.wait(3)
            try:
                self.book()
                return 'booked'
            except SlotUnavailable:
                return 'rejected'
        def independent_writer():
            ready.wait(3)
            try:
                # Independent connection intentionally bypasses Store's Python
                # connection lock, as a separate worker process would.
                with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                    db.execute('''INSERT INTO appointments(customer_id,service_id,staff_id,start_at,end_at,status,
                        created_at,updated_at,buffer_after_minutes) VALUES (?,?,?,?,?,'confirmed',?,?,30)''',
                        (self.two['id'], 'haircut', 'a', '2026-09-16T07:30:00+00:00', '2026-09-16T08:30:00+00:00',
                         '2026-09-15T04:30:00+00:00', '2026-09-15T04:30:00+00:00'))
                return 'booked'
            except sqlite3.IntegrityError as exc:
                self.assertIn('slot_overlap', str(exc))
                return 'rejected'
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(controlled_writer), pool.submit(independent_writer)]
            self.assertCountEqual([item.result(10) for item in futures], ['booked', 'rejected'])
        self.assertEqual(len(self.store.list_appointments()), 1)

    def test_legacy_ledger_migration_retains_existing_booking(self):
        old = self.book()
        with closing(sqlite3.connect(self.path)) as db, db:
            for trigger in ('no_slot_overlap_insert', 'no_slot_overlap_update', 'desk_closure_guard_insert', 'desk_closure_guard_update'):
                db.execute(f'DROP TRIGGER {trigger}')
            db.execute('DROP TABLE service_staff')
            db.execute('ALTER TABLE services DROP COLUMN buffer_after_minutes')
            db.execute('ALTER TABLE appointments DROP COLUMN buffer_after_minutes')
        upgraded = Store(self.path)
        restored = upgraded.get_appointment(old['id'])
        self.assertEqual((restored['customer_id'], restored['duration_minutes'], restored['price_toman']),
                         (old['customer_id'], 60, 400000))
        self.assertEqual(restored['buffer_after_minutes'], 0)
        self.assertEqual(restored['occupied_until'], restored['end_at'])
        service = upgraded.list_services()[0]
        self.assertEqual((service['buffer_after_minutes'], service['allowed_staff_ids']), (0, []))

    def test_waitlist_allows_unassigned_preference_but_rejects_ineligible_specialist(self):
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['a']})
        desk = Desk(self.store)
        request = dict(customer_name='مشتری انتظار', phone='09123456000', service_id='haircut',
            date_from='2026-09-16', date_to='2026-09-20', actor_role='receptionist')
        with self.assertRaises(StaffSelectionRequired):
            desk.add_waitlist(**request, staff_id='b', idempotency_key='waitlist-ineligible')
        self.assertEqual(desk.waitlist(), [])
        self.assertEqual(desk.audit(), [])
        unassigned = desk.add_waitlist(**request, idempotency_key='waitlist-no-preference')
        assigned = desk.add_waitlist(**request, staff_id='a', idempotency_key='waitlist-qualified')
        self.assertIsNone(unassigned['staff_id'])
        self.assertEqual(assigned['staff_id'], 'a')
        self.assertEqual(self.store.list_appointments(), [])

    def test_waitlist_retry_recovers_original_request_after_qualification_change(self):
        desk = Desk(self.store)
        request = dict(customer_name='مشتری انتظار', phone='09123456000', service_id='haircut', staff_id='a',
            date_from='2026-09-16', date_to='2026-09-20', actor_role='receptionist', idempotency_key='waitlist-retry-original')
        old = desk.add_waitlist(**request)
        self.store.upsert_service({'id': 'haircut', 'allowed_staff_ids': ['b']})
        self.assertEqual(desk.add_waitlist(**request)['id'], old['id'])
        with self.assertRaises(StaffSelectionRequired):
            desk.add_waitlist(**{**request, 'idempotency_key': 'waitlist-new-disallowed', 'phone': '09123456001'})
        self.assertEqual(len(desk.waitlist()), 1)


class BotCapacityTests(CapacityFixture, unittest.TestCase):
    # Isolated conversation coverage shares fixtures, not business mutations.
    def setUp(self):
        super().setUp()
        self.kb = KnowledgeBase(Path(self.temp.name) / 'knowledge.db')
        self.assistant = Assistant(self.store, self.kb, {})

    def ask(self, text):
        return self.assistant.respond(text, 'capacity-test', telegram_id=999)

    def review(self):
        choice = self.ask('رزرو کوتاهی برای فردا')
        self.assertEqual([item['id'] for item in choice['staff_choices']], ['a', 'b'])
        self.assertIn('زمان', self.ask('۲')['answer'])
        self.assertIn('نام', self.ask('۱۰:۰۰')['answer'])
        self.ask('ندا رضایی')
        result = self.ask('۰۹۱۲۳۴۵۶۷۸۰')
        self.assertIn('متخصص: بهاره', result['answer'])
        return result

    def test_bot_asks_explicit_staff_and_commits_only_selected_staff(self):
        self.review()
        self.assertEqual(self.store.list_appointments(), [])
        result = self.ask('تایید نهایی')
        self.assertEqual(result['actions'][0]['type'], 'appointment_created')
        self.assertEqual(self.store.list_appointments()[0]['staff_id'], 'b')

    def test_bot_does_not_treat_requested_time_as_staff_selection(self):
        self.ask('رزرو کوتاهی برای فردا')
        reply = self.ask('۱۰:۰۰')
        self.assertIn('متخصص', reply['answer'])
        self.assertFalse(self.store.get_session('customer:telegram:999')['booking'].get('staff_id'))

    def test_bot_requires_new_choice_if_specialist_is_disabled_before_confirmation(self):
        self.review()
        self.store.upsert_staff({'id': 'b', 'name': 'بهاره', 'active': False})
        reply = self.ask('تایید نهایی')
        self.assertEqual([item['id'] for item in reply['staff_choices']], ['a'])
        self.assertEqual(self.store.list_appointments(), [])
        draft = self.store.get_session('customer:telegram:999')['booking']
        self.assertNotIn('start_at', draft)
        self.assertNotIn('staff_id', draft)

    def test_number_never_switches_to_different_specialist_after_choices_change(self):
        self.ask('رزرو کوتاهی برای فردا')
        self.store.upsert_staff({'id': 'a', 'name': 'آزاده', 'active': False})
        reply = self.ask('۱')
        self.assertEqual([item['id'] for item in reply['staff_choices']], ['b'])
        self.assertFalse(self.store.get_session('customer:telegram:999')['booking'].get('staff_id'))
        self.assertIn('زمان', self.ask('۱')['answer'])

    def test_bot_can_change_specialist_without_losing_customer_identity(self):
        self.review()
        reply = self.ask('تغییر متخصص')
        self.assertIn('staff_choices', reply)
        self.ask('آزاده')
        revised = self.ask('۱۱:۳۰')
        self.assertIn('متخصص: آزاده', revised['answer'])
        self.assertIn('ندا رضایی', revised['answer'])
        self.assertEqual(self.store.list_appointments(), [])


if __name__ == '__main__':
    unittest.main()
