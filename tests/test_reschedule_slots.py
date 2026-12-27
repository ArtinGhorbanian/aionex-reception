"""Moving a booking uses its committed duration and excludes only itself."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from salon.store import Store, StoreError


class RescheduleSlotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'salon.db')
        self.store.update_settings({'work_days':list(range(7)), 'business_hours_confirmed':True})
        self.day = (self.store.now() + timedelta(days=1)).replace(hour=10,minute=0,second=0,microsecond=0)
        self.customer = self.store.upsert_customer('آزمون زمان جابه‌جایی')

    def tearDown(self):
        self.temp.cleanup()

    def test_self_is_excluded_but_other_booking_and_original_duration_are_kept(self):
        appointment = self.store.create_appointment(self.customer['id'],'haircut',self.day.isoformat())
        other = self.store.create_appointment(self.customer['id'],'haircut',(self.day+timedelta(hours=1)).isoformat())
        self.store.upsert_service({'id':'haircut','name':'کوتاهی جدید','duration_minutes':30,'price_toman':100000})
        slots = self.store.available_slots(self.day.date(),'haircut',appointment_id=appointment['id'])
        times = {slot['time'] for slot in slots}
        self.assertIn('09:30', times)
        self.assertIn('10:00', times)
        self.assertNotIn('10:30', times)
        self.assertNotIn('11:00', times)
        selected = next(slot for slot in slots if slot['time']=='09:30')
        updated = self.store.update_appointment(appointment['id'],start_at=selected['start_at'])
        self.assertEqual(updated['price_toman'],appointment['price_toman'])
        self.assertEqual(updated['end_at'],selected['end_at'])
        self.assertEqual(self.store.get_appointment(other['id'])['start_at'],other['start_at'])

    def test_another_service_or_missing_appointment_cannot_reuse_exclusion(self):
        appointment=self.store.create_appointment(self.customer['id'],'haircut',self.day.isoformat())
        with self.assertRaises(StoreError):
            self.store.available_slots(self.day.date(),'nails',appointment_id=appointment['id'])
        with self.assertRaises(StoreError):
            self.store.available_slots(self.day.date(),'haircut',appointment_id=999999)


if __name__=='__main__':
    unittest.main()
