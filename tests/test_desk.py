"""Reception workflows use isolated local databases and never send messages."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
import uuid

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.config import Config
from salon.desk import Desk
from salon.local_calendar import LocalCalendar
from salon.store import Store, StoreError, SlotUnavailable


class DeskTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.now = datetime(2026, 10, 1, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        self.store.update_settings({'work_days': list(range(7))})
        self.desk = Desk(self.store)
        self.customer = self.store.upsert_customer('مشتری آزمایشی', '09120000001')
        self.first = self.store.upsert_staff({'id': 'staff-a', 'name': 'همکار الف'})
        self.second = self.store.upsert_staff({'id': 'staff-b', 'name': 'همکار ب'})

    def tearDown(self):
        self.store._keeper.close()

    def close(self, start=10, end=11, **kwargs):
        return self.desk.create_closure(start_at=self.now.replace(hour=start), end_at=self.now.replace(hour=end),
            title='مرخصی', idempotency_key=kwargs.pop('idempotency_key', uuid.uuid4().hex), actor_role='manager', **kwargs)

    def book(self, hour=10, **kwargs):
        return self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=hour), **kwargs)

    def wait(self, **kwargs):
        data = {'customer_name': 'مشتری آزمایشی', 'phone': '09120000001', 'service_id': 'haircut',
                'date_from': self.now.date().isoformat(), 'date_to': (self.now.date()+timedelta(days=2)).isoformat(),
                'idempotency_key': uuid.uuid4().hex, 'actor_role': 'receptionist'}
        return self.desk.add_waitlist(**(data | kwargs))

    def test_salon_closure_filters_slots_and_guards_create_and_reschedule(self):
        self.close()
        self.assertNotIn('10:00', [s['time'] for s in self.store.available_slots(self.now.date(), 'haircut')])
        self.assertIn('11:00', [s['time'] for s in self.store.available_slots(self.now.date(), 'haircut')])
        with self.assertRaises(SlotUnavailable):
            self.book()
        booking = self.book(12)
        with self.assertRaises(SlotUnavailable):
            self.store.update_appointment(booking['id'], start_at=self.now.replace(hour=10))
        self.assertEqual(self.store.get_appointment(booking['id'])['time'], '12:00')

    def test_staff_time_off_preserves_other_staff_but_blocks_unassigned(self):
        self.close(staff_id='staff-a')
        for staff in ('staff-a', None):
            with self.assertRaises(SlotUnavailable):
                self.book(staff_id=staff)
            self.assertNotIn('10:00', [s['time'] for s in self.store.available_slots(self.now.date(), 'haircut', staff)])
        self.assertIn('10:00', [s['time'] for s in self.store.available_slots(self.now.date(), 'haircut', 'staff-b')])
        self.assertEqual(self.book(staff_id='staff-b')['staff_id'], 'staff-b')

    def test_existing_booking_rejects_closure_without_mutation(self):
        booking = self.book(staff_id='staff-a')
        for staff in ('staff-a', None):
            with self.assertRaises(SlotUnavailable):
                self.close(staff_id=staff)
        self.assertEqual(self.desk.closures(), [])
        self.assertEqual(self.desk.audit(), [])
        self.assertEqual(self.store.get_appointment(booking['id'])['status'], 'confirmed')
        self.close(staff_id='staff-b')

    def test_cancellation_can_release_time_then_reactivation_is_blocked(self):
        booking = self.book()
        self.store.cancel_appointment(booking['id'])
        self.close()
        with self.assertRaises(SlotUnavailable):
            self.store.update_appointment(booking['id'], status='confirmed')

    def test_closure_retry_delete_and_old_calendar_are_independent(self):
        key = uuid.uuid4().hex
        closure = self.close(idempotency_key=key)
        self.assertEqual(self.close(idempotency_key=key)['id'], closure['id'])
        with self.assertRaises(StoreError):
            self.close(12, 13, idempotency_key=key)
        self.store.upsert_calendar_block('google-original', self.now.replace(hour=12), self.now.replace(hour=13))
        self.assertTrue(self.desk.delete_closure(closure['id'], actor_role='manager'))
        self.assertFalse(self.desk.delete_closure(closure['id'], actor_role='manager'))
        with self.assertRaises(StoreError):
            self.close(idempotency_key=key)
        self.assertEqual(len(self.store.list_calendar_blocks()), 1)
        self.book()
        with self.assertRaises(SlotUnavailable):
            self.book(12)
        self.assertEqual(len(self.desk.audit()), 2)

    def test_roles_and_invalid_window_do_not_write(self):
        with self.assertRaises(StoreError):
            self.desk.create_closure(start_at=self.now, end_at=self.now+timedelta(hours=1), title='x',
                idempotency_key=uuid.uuid4().hex, actor_role='receptionist')
        with self.assertRaises(StoreError):
            self.close(11, 10)
        with self.assertRaises(StoreError):
            self.close(staff_id='unknown')
        self.assertEqual(self.desk.audit(), [])

    def test_waitlist_is_not_reservation_and_is_idempotent_with_phone_normalization(self):
        key = uuid.uuid4().hex
        entry = self.wait(idempotency_key=key)
        retry = self.wait(idempotency_key=key, phone='+989120000001')
        self.assertEqual(entry['id'], retry['id'])
        self.assertEqual(entry['phone'], '+989120000001')
        self.assertEqual(self.store.list_appointments(), [])
        self.assertEqual(len(self.desk.audit()), 1)
        with self.assertRaises(StoreError):
            self.wait()
        with self.assertRaises(StoreError):
            self.wait(idempotency_key=key, notes='تغییر')

    def test_waitlist_validates_service_staff_dates_and_phone(self):
        for invalid in ({'phone': ''}, {'service_id': 'missing'}, {'staff_id': 'missing'},
                        {'date_to': '2026-09-30'}, {'date_from': '2026-09-30'}, {'date_to': '2028-01-01'}):
            with self.assertRaises(StoreError):
                self.wait(**invalid)
        self.assertEqual(self.desk.waitlist(), [])

    def test_waitlist_concurrent_edits_use_version_and_audit_without_contact_data(self):
        entry = self.wait()
        changed = self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='receptionist', status='contacted', notes='تماس انجام شد')
        self.assertEqual(changed['version'], 2)
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='cancelled')
        self.assertEqual(self.desk.waitlist()[0]['status'], 'contacted')
        self.assertNotIn('0912', str(self.desk.audit()))
        self.assertNotIn('تماس انجام شد', str(self.desk.audit()))

    def test_booking_link_requires_matching_booking_and_tracks_later_cancellation(self):
        entry = self.wait(staff_id='staff-a')
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked')
        booking = self.book(staff_id='staff-b')
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=booking['id'])
        self.store.update_appointment(booking['id'], staff_id='staff-a')
        result = self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='receptionist', status='booked', appointment_id=booking['id'])
        self.assertEqual(result['appointment_id'], booking['id'])
        self.assertFalse(result['booking_needs_review'])
        self.store.cancel_appointment(booking['id'])
        self.assertTrue(self.desk.waitlist('booked')[0]['booking_needs_review'])

    def test_wrong_customer_service_or_date_cannot_be_linked(self):
        entry = self.wait()
        other = self.store.upsert_customer('مشتری دیگر', '09120000002')
        wrong = self.store.create_appointment(other['id'], 'haircut', self.now.replace(hour=10))
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=wrong['id'])
        later = self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=10)+timedelta(days=3))
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=later['id'])
        wrong_service = self.store.create_appointment(self.customer['id'], 'nails', self.now.replace(hour=12))
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=wrong_service['id'])

    def test_waitlist_reopening_never_cancels_linked_appointment(self):
        entry = self.wait()
        booking = self.book()
        self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=booking['id'])
        reopened = self.desk.update_waitlist(entry['id'], expected_version=2, actor_role='manager', status='waiting')
        self.assertIsNone(reopened['appointment_id'])
        self.assertEqual(self.store.get_appointment(booking['id'])['status'], 'confirmed')

    def test_rescheduled_booking_outside_waitlist_range_is_flagged(self):
        entry = self.wait()
        booking = self.book()
        self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='booked', appointment_id=booking['id'])
        self.store.update_appointment(booking['id'], start_at=self.now.replace(hour=10)+timedelta(days=3))
        result = self.desk.waitlist()[0]
        self.assertTrue(result['booking_needs_review'])
        self.assertNotIn('appointment_phone', result)

    def test_month_and_calendar_export_include_closures_without_private_reasons(self):
        calendar = LocalCalendar(self.store)
        whole = self.close(10, 11)
        self.close(12, 13, staff_id='staff-a')
        day = next(d for d in calendar.month()['days'] if d['date'] == self.now.date().isoformat())
        self.assertEqual((day['blocked_count'], day['closure_count'], day['staff_timeoff_count']), (2, 1, 1))
        self.assertEqual(calendar.status()['preserved_blocks_count'], 0)
        content = calendar.export_ics().decode('utf-8')
        self.assertEqual(content.count('X-SALON-SOURCE:AVAILABILITY'), 2)
        self.assertIn('X-SALON-SCOPE:STAFF', content)
        self.assertNotIn('همکار الف', content)
        self.desk.delete_closure(whole['id'], actor_role='manager')
        self.assertIn('STATUS:CANCELLED', calendar.export_ics().decode('utf-8'))

    def test_expiry_and_reopen_duplicate(self):
        entry = self.wait()
        self.desk.update_waitlist(entry['id'], expected_version=1, actor_role='manager', status='cancelled')
        self.wait()
        with self.assertRaises(StoreError):
            self.desk.update_waitlist(entry['id'], expected_version=2, actor_role='manager', status='waiting')
        self.now += timedelta(days=4)
        self.assertTrue(self.desk.waitlist('waiting')[0]['expired'])
        self.assertFalse(self.desk.waitlist('cancelled')[0]['expired'])


class DeskPersistenceTests(unittest.TestCase):
    def test_disk_reopen_and_two_store_booking_closure_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'salon.sqlite3'
            store = Store(path)
            now = datetime(2026, 10, 1, 8, tzinfo=store.timezone)
            store.now = lambda: now
            store.update_settings({'work_days': list(range(7))})
            customer = store.upsert_customer('آزمایش', '09120000001')
            desk = Desk(store)
            entry = desk.add_waitlist(customer_name='آزمایش', phone='09120000001', service_id='haircut',
                date_from='2026-10-01', date_to='2026-10-02', idempotency_key=uuid.uuid4().hex, actor_role='manager')
            peer = Store(path)
            peer.now = lambda: now
            peer_desk = Desk(peer)
            self.assertEqual(peer_desk.waitlist()[0]['id'], entry['id'])
            barrier = threading.Barrier(2)

            def closure():
                barrier.wait(timeout=5)
                try:
                    peer_desk.create_closure(start_at=now.replace(hour=10), end_at=now.replace(hour=11), title='تعطیل',
                        idempotency_key=uuid.uuid4().hex, actor_role='manager')
                    return 'closure'
                except SlotUnavailable:
                    return 'blocked'

            def booking():
                barrier.wait(timeout=5)
                try:
                    store.create_appointment(customer['id'], 'haircut', now.replace(hour=10))
                    return 'booking'
                except SlotUnavailable:
                    return 'blocked'

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(closure), pool.submit(booking)]
                results = [future.result(timeout=20) for future in futures]
            self.assertEqual(results.count('blocked'), 1)
            self.assertEqual(len(desk.closures()) + len(store.list_appointments()), 1)


class DeskAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data_dir=Path(self.temp.name), offline=True))
        self.manager = TestClient(self.app)
        csrf = self.manager.get('/api/bootstrap').json()['csrf_token']
        setup = self.manager.post('/api/auth/setup', json={'password': 'Desk-manager-test-123!'}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(setup.status_code, 200, setup.text)
        self.mheaders = {'X-CSRF-Token': setup.json()['csrf_token']}
        self.app.state.accounts.set_receptionist('Desk-reception-test-123!')
        self.reception = TestClient(self.app)
        csrf = self.reception.get('/api/bootstrap').json()['csrf_token']
        login = self.reception.post('/api/auth/login', json={'role': 'receptionist', 'password': 'Desk-reception-test-123!'}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(login.status_code, 200, login.text)
        self.rheaders = {'X-CSRF-Token': login.json()['csrf_token']}
        self.now = self.app.state.store.now()

    def tearDown(self):
        self.manager.close()
        self.reception.close()
        self.temp.cleanup()

    def test_closure_and_audit_writes_require_manager_and_csrf(self):
        body = {'start_at': (self.now+timedelta(days=1)).isoformat(), 'end_at': (self.now+timedelta(days=1,hours=1)).isoformat(),
                'title': 'مرخصی', 'idempotency_key': uuid.uuid4().hex}
        self.assertEqual(self.reception.get('/api/desk/closures').status_code, 200)
        self.assertEqual(self.reception.post('/api/desk/closures', json=body, headers=self.rheaders).status_code, 403)
        self.assertEqual(self.reception.get('/api/desk/audit').status_code, 403)
        self.assertEqual(self.manager.post('/api/desk/closures', json=body).status_code, 403)
        response = self.manager.post('/api/desk/closures', json=body, headers=self.mheaders)
        self.assertEqual(response.status_code, 200, response.text)
        cid = response.json()['closure']['id']
        self.assertEqual(self.reception.delete('/api/desk/closures/'+cid, headers=self.rheaders).status_code, 403)
        self.assertEqual(self.manager.delete('/api/desk/closures/'+cid, headers=self.mheaders).status_code, 200)
        self.assertEqual(len(self.manager.get('/api/desk/audit').json()['events']), 2)

    def test_waitlist_reception_access_stale_version_and_untrusted_role(self):
        body = {'customer_name': 'آزمایش', 'phone': '09120000001', 'service_id': 'haircut',
                'date_from': self.now.date().isoformat(), 'date_to': (self.now.date()+timedelta(days=2)).isoformat(),
                'idempotency_key': uuid.uuid4().hex}
        self.assertEqual(self.reception.post('/api/desk/waitlist', json={**body, 'actor_role': 'manager'}, headers=self.rheaders).status_code, 422)
        result = self.reception.post('/api/desk/waitlist', json=body, headers=self.rheaders)
        self.assertEqual(result.status_code, 200, result.text)
        eid = result.json()['entry']['id']
        path = '/api/desk/waitlist/'+eid
        result = self.reception.patch(path, json={'status': 'contacted', 'expected_version': 1}, headers=self.rheaders)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['entry']['version'], 2)
        self.assertEqual(self.manager.patch(path, json={'status': 'cancelled', 'expected_version': 1}, headers=self.mheaders).status_code, 400)
        self.assertEqual(len(self.reception.get('/api/desk/waitlist').json()['entries']), 1)
        with TestClient(self.app) as anonymous:
            anonymous.get('/api/bootstrap')
            self.assertEqual(anonymous.get('/api/desk/waitlist').status_code, 401)


if __name__ == '__main__':
    unittest.main()
