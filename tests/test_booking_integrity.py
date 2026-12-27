"""Booking contract regressions against an isolated, in-memory ledger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import threading
import unittest
from unittest.mock import patch

from salon.store import Store, StoreError, ServiceChanged


class BookingIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.instant = datetime(2026, 9, 15, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.instant
        self.store.update_settings({"work_days": list(range(7))})
        self.customer = self.store.upsert_customer("مشتری آزمایشی")
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی", "duration_minutes": 60,
                                   "price_toman": 400000})

    def tearDown(self):
        self.store._keeper.close()

    def book(self, **kwargs):
        return self.store.create_appointment(self.customer["id"], "haircut",
                                            "2026-09-15T10:00:00+03:30", **kwargs)

    def test_catalog_duration_edit_keeps_booked_duration_truthful_and_reschedule_stable(self):
        booked = self.book()
        self.store.upsert_service({"id": "haircut", "duration_minutes": 90, "price_toman": 600000})
        self.assertEqual(self.store.get_appointment(booked["id"])["duration_minutes"], 60)
        self.assertEqual(self.store.list_appointments("امروز")[0]["duration_minutes"], 60)
        moved = self.store.update_appointment(booked["id"], start_at="2026-09-15T12:00:00+03:30")
        self.assertEqual(moved["duration_minutes"], 60)
        self.assertEqual(moved["end_at"], "2026-09-15T13:00:00+03:30")
        self.assertEqual(moved["price_toman"], 400000)
        fresh = self.book()
        self.assertEqual(fresh["duration_minutes"], 90)
        self.assertEqual(fresh["price_toman"], 600000)

    def test_explicit_new_service_uses_its_current_duration_and_price(self):
        booked = self.book()
        self.store.upsert_service({"id": "new-service", "name": "خدمت دوم", "duration_minutes": 45,
                                   "price_toman": 500000})
        changed = self.store.update_appointment(booked["id"], service_id="new-service")
        self.assertEqual(changed["duration_minutes"], 45)
        self.assertEqual(changed["end_at"], "2026-09-15T10:45:00+03:30")
        self.assertEqual(changed["price_toman"], 500000)

    def test_cancellation_cannot_erase_a_concurrently_completed_visit(self):
        booked = self.book()
        self.instant = self.instant.replace(hour=12)
        snapshot_read = threading.Event()
        completed = threading.Event()
        original_get = self.store.get_appointment
        cancelling_thread = threading.get_ident()

        def interleaved_read(appointment_id):
            snapshot = original_get(appointment_id)
            if threading.get_ident() == cancelling_thread:
                snapshot_read.set()
                self.assertTrue(completed.wait(3))
            return snapshot

        def record_completion():
            # If cancellation reads a snapshot outside its write transaction,
            # the other manager completes that visit before cancellation writes.
            # An atomic cancellation may finish first; completion then remains.
            snapshot_read.wait(.1)
            try:
                self.store.update_appointment(booked["id"], status="completed", paid_amount_toman=400000)
            finally:
                completed.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(record_completion)
            with patch.object(self.store, "get_appointment", side_effect=interleaved_read):
                try:
                    self.store.cancel_appointment(booked["id"])
                except StoreError:
                    pass
            future.result(timeout=3)
        self.assertEqual(original_get(booked["id"])["status"], "completed")
        self.assertEqual(self.store.daily_stats()["revenue_toman"], 400000)

    def test_business_hours_reject_offset_seconds_and_fractional_times_without_mutation(self):
        original = self.store.settings()
        for invalid in ("09:00+02:00", "09:00Z", "09:00:00.5", "09:00:30", "0900"):
            with self.subTest(value=invalid), self.assertRaises(StoreError):
                self.store.update_settings({"opening_time": invalid})
            self.assertEqual(self.store.settings(), original)
        with self.assertRaises(StoreError):
            self.store.update_settings({"opening_time": "09:00+02:00", "closing_time": "20:00+02:00"})
        self.assertEqual(self.store.settings(), original)

    def test_working_hours_normalize_persian_digits_without_changing_local_time(self):
        saved = self.store.update_settings({"opening_time": " ۰۹:۳۰ ", "closing_time": "۲۰:۳۰:۰۰"})
        self.assertEqual(saved["opening_time"], "09:30")
        self.assertEqual(saved["closing_time"], "20:30")
        self.assertEqual(self.store.available_slots("امروز", "haircut")[0]["time"], "09:30")

    def test_concurrent_hours_edits_cannot_save_an_invalid_combined_window(self):
        original_validate = self.store.validate_settings
        validated = threading.Barrier(2)

        def interleaved_validation(changes):
            result = original_validate(changes)
            try:
                validated.wait(.2)
            except threading.BrokenBarrierError:
                pass
            return result

        def save(changes):
            try:
                self.store.update_settings(changes)
                return "saved"
            except StoreError:
                return "rejected"

        with patch.object(self.store, "validate_settings", side_effect=interleaved_validation):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(save, ({"opening_time": "19:00"}, {"closing_time": "10:00"})))
        self.assertCountEqual(results, ["saved", "rejected"])
        settings = self.store.settings()
        self.assertLess(settings["opening_time"], settings["closing_time"])

    def test_changed_service_snapshot_cannot_be_booked_without_new_confirmation(self):
        reviewed = {"name": "کوتاهی", "duration_minutes": 60, "price_toman": 400000}
        for key, changed in (("name", "نام جدید"), ("duration_minutes", 90), ("price_toman", 600000)):
            with self.subTest(field=key):
                self.store.upsert_service({"id": "haircut", **reviewed, key: changed})
                with self.assertRaises(ServiceChanged):
                    self.book(expected_service=reviewed)
                self.assertEqual(self.store.list_appointments("امروز"), [])
        self.store.upsert_service({"id": "haircut", **reviewed})
        result = self.book(expected_service=reviewed)
        self.assertEqual(result["price_toman"], reviewed["price_toman"])
        self.assertEqual(result["duration_minutes"], reviewed["duration_minutes"])

    def test_idempotent_retry_returns_committed_booking_after_catalog_edit(self):
        reviewed = {"name": "کوتاهی", "duration_minutes": 60, "price_toman": 400000}
        original = self.book(expected_service=reviewed, idempotency_key="reviewed-booking")
        self.store.upsert_service({"id": "haircut", "duration_minutes": 90, "price_toman": 600000})
        retry = self.book(expected_service=reviewed, idempotency_key="reviewed-booking")
        self.assertEqual(retry["id"], original["id"])
        self.assertEqual(retry["duration_minutes"], 60)
        self.assertEqual(retry["price_toman"], 400000)
        self.assertEqual(len(self.store.list_appointments("امروز")), 1)
        self.assertEqual(self.store.get_appointment_by_idempotency("reviewed-booking")["id"], original["id"])
        self.assertIsNone(self.store.get_appointment_by_idempotency("different-request"))
        self.assertIsNone(self.store.get_appointment_by_idempotency(None))

    def test_incomplete_service_snapshot_cannot_omit_a_price_check(self):
        with self.assertRaises(StoreError):
            self.book(expected_service={"duration_minutes": 60})
        self.assertEqual(self.store.list_appointments("امروز"), [])


if __name__ == "__main__":
    unittest.main()
