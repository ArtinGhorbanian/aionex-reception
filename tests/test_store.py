"""Offline tests against isolated databases; never production customer records."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace

from salon.store import Store, StoreError, SlotUnavailable, normalize_phone, normalize_text, resolve_date
from salon.calendar_sync import CalendarSync, CalendarError


class FakeRequest:
    def __init__(self, operation):
        self.operation = operation

    def execute(self, **kwargs):
        return self.operation()


class FakeGoogle:
    """Deterministic remote API stub: no HTTP transport or credentials involved."""
    def __init__(self):
        self.remote = {}
        self.timeout_after_insert = False
        self.bad_response = False
        self.before_response = None
        self.insert_count = 0

    def events(self):
        return self

    def list(self, **kwargs):
        def execute():
            start = datetime.fromisoformat(kwargs["timeMin"])
            end = datetime.fromisoformat(kwargs["timeMax"])
            items = [deepcopy(e) for e in self.remote.values()
                if datetime.fromisoformat(e["start"]["dateTime"]) < end
                and datetime.fromisoformat(e["end"]["dateTime"]) > start
                and (kwargs.get("showDeleted") or e.get("status") != "cancelled")]
            return {"items": items}
        return FakeRequest(execute)

    def insert(self, **kwargs):
        def execute():
            self.insert_count += 1
            body = deepcopy(kwargs["body"])
            self.remote[body["id"]] = body
            if self.timeout_after_insert:
                self.timeout_after_insert = False
                raise CalendarError("نتیجه درخواست آزمایشی دریافت نشد.")
            return self._response(body)
        return FakeRequest(execute)

    def update(self, **kwargs):
        def execute():
            body = deepcopy(kwargs["body"])
            self.remote[kwargs["eventId"]] = body
            return self._response(body)
        return FakeRequest(execute)

    def delete(self, **kwargs):
        def execute():
            self.remote[kwargs["eventId"]]["status"] = "cancelled"
            return None
        return FakeRequest(execute)

    def _response(self, body):
        if self.before_response:
            callback, self.before_response = self.before_response, None
            callback()
        result = deepcopy(body)
        if self.bad_response:
            result["end"]["dateTime"] = result["start"]["dateTime"]
        return result


class FakeCalendar(CalendarSync):
    def __init__(self, store, directory, fake=None):
        super().__init__(store, SimpleNamespace(calendar_credentials={"GOOGLE_TOKEN": "offline-test-token"},
                         data_dir=directory, offline=False))
        self.fake = fake or FakeGoogle()

    @contextmanager
    def _client(self):
        yield self.fake

    def _get_event(self, client, event_id):
        return deepcopy(client.remote.get(event_id))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.fixed_now = datetime(2026, 9, 15, 8, 0, tzinfo=self.store.timezone)
        self.store.now = lambda: self.fixed_now
        self.customer = self.store.upsert_customer("مشتری آزمایشی", "09120000001")
        self.store.update_settings({"work_days": list(range(7))})

    def tearDown(self):
        self.temp.cleanup()

    def book(self, hour=10, **kwargs):
        return self.store.create_appointment(self.customer["id"], "haircut",
            self.fixed_now.replace(hour=hour).isoformat(), **kwargs)

    def test_fresh_store_never_invents_customers_visits_or_revenue(self):
        fresh = Store(Path(self.temp.name) / "fresh.sqlite3")
        overview = fresh.overview()
        self.assertEqual(overview["customers_total"], 0)
        self.assertEqual(overview["today"]["attended_customers"], 0)
        self.assertEqual(overview["today"]["revenue_toman"], 0)
        self.assertEqual(overview["appointments"], [])
        self.assertEqual(fresh.list_staff(), [])
        self.assertTrue(all(item["price_toman"] is None for item in fresh.list_services()))

    def test_persian_arabic_digits_and_phone_identity(self):
        self.assertEqual(normalize_phone("۰۹۱۲ ۰۰۰ ۰۰۰۱"), "+989120000001")
        self.assertEqual(normalize_text("كوتاهي ١٢۳"), "کوتاهی 123")
        updated = self.store.upsert_customer("نام اصلاح‌شده", "+989120000001")
        self.assertEqual(updated["id"], self.customer["id"])
        self.assertEqual(len(self.store.list_customers()), 1)
        self.assertEqual(resolve_date("فردا", now=self.fixed_now).isoformat(), "2026-09-16")
        self.assertEqual(resolve_date("۲۰۲۶/۰۹/۱۷", now=self.fixed_now).isoformat(), "2026-09-17")

    def test_telegram_cannot_take_over_existing_phone_identity(self):
        with self.assertRaises(StoreError):
            self.store.upsert_customer("نام دیگر", "09120000001", telegram_id="new-chat")
        self.assertIsNone(self.store.get_customer(self.customer["id"])["telegram_id"])

    def test_overlap_rejected_but_touching_endpoints_allowed(self):
        first = self.book()
        with self.assertRaises(SlotUnavailable):
            self.store.create_appointment(self.customer["id"], "haircut", "2026-09-15T10:30:00+03:30")
        second = self.book(hour=11)
        self.assertNotEqual(first["id"], second["id"])

    def test_concurrent_process_connections_cannot_double_book(self):
        peers = [Store(self.path), Store(self.path)]
        for peer in peers:
            peer.now = lambda: self.fixed_now
        barrier = threading.Barrier(2)
        def reserve(peer):
            barrier.wait()
            try:
                peer.create_appointment(self.customer["id"], "haircut", "2026-09-15T10:00:00+03:30")
                return "booked"
            except SlotUnavailable:
                return "occupied"
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(reserve, peers))
        self.assertCountEqual(outcomes, ["booked", "occupied"])
        self.assertEqual(len(self.store.list_appointments("2026-09-15")), 1)

    def test_different_staff_allows_different_customers(self):
        self.store.upsert_staff({"id": "one", "name": "همکار یک"})
        self.store.upsert_staff({"id": "two", "name": "همکار دو"})
        second_customer = self.store.upsert_customer("مشتری دوم", "09120000002")
        self.book(staff_id="one")
        self.store.create_appointment(second_customer["id"], "haircut", "2026-09-15T10:00:00+03:30", staff_id="two")
        with self.assertRaises(SlotUnavailable):
            self.store.create_appointment(self.customer["id"], "haircut", "2026-09-15T10:00:00+03:30", staff_id="two")

    def test_cancellation_releases_slot_and_excludes_reservation_count(self):
        original = self.book()
        self.store.cancel_appointment(original["id"])
        self.book()
        stats = self.store.daily_stats("2026-09-15")
        self.assertEqual(stats["reserved"], 1)
        self.assertEqual(stats["cancelled"], 1)

    def test_recorded_attendance_and_money_are_separate_from_reservations(self):
        appointment = self.book()
        self.assertEqual(self.store.overview()["today"]["attended_customers"], 0)
        with self.assertRaises(StoreError):
            self.store.update_appointment(appointment["id"], status="completed")
        self.fixed_now = self.fixed_now.replace(hour=12)
        self.store.update_appointment(appointment["id"], status="completed")
        stats = self.store.daily_stats()
        self.assertEqual(stats["attended_customers"], 1)
        self.assertEqual(stats["payments_unrecorded"], 1)
        self.assertEqual(stats["revenue_toman"], 0)
        self.store.update_appointment(appointment["id"], paid_amount_toman="۲۵۰٬۰۰۰")
        stats = self.store.daily_stats()
        self.assertEqual(stats["payments_unrecorded"], 0)
        self.assertEqual(stats["revenue_toman"], 250000)

    def test_day_bounds_are_tehran_not_utc(self):
        # 21:00 UTC on Sep 14 is 00:30 Sep 15 in Tehran.
        self.store.create_appointment(self.customer["id"], "haircut", "2026-09-14T21:00:00Z", allow_past=True)
        # 21:00 UTC on Sep 15 belongs to tomorrow locally.
        self.store.create_appointment(self.customer["id"], "haircut", "2026-09-15T21:00:00Z", allow_past=True)
        overview = self.store.overview()
        self.assertEqual(overview["today"]["reserved"], 1)
        self.assertEqual(overview["tomorrow"]["reserved"], 1)
        self.assertEqual(overview["appointments"][0]["time"], "00:30")
        self.assertEqual(overview["appointments"][0]["start_at_utc"], "2026-09-14T21:00:00+00:00")

    def test_relative_today_uses_timezone_at_midnight(self):
        instant = datetime(2026, 9, 15, 22, 0, tzinfo=timezone.utc)
        self.assertEqual(resolve_date("امروز", now=instant).isoformat(), "2026-09-16")

    def test_idempotency_does_not_duplicate_and_rejects_changed_request(self):
        a = self.book(idempotency_key="fixed-booking-intent")
        b = self.book(idempotency_key="fixed-booking-intent")
        self.assertEqual(a["id"], b["id"])
        with self.assertRaises(StoreError):
            self.book(hour=13, idempotency_key="fixed-booking-intent")

    def test_reschedule_collision_leaves_original_unchanged(self):
        first = self.book()
        second = self.book(hour=12)
        with self.assertRaises(SlotUnavailable):
            self.store.update_appointment(second["id"], start_at=first["start_at"])
        self.assertEqual(self.store.get_appointment(second["id"])["time"], "12:00")

    def test_available_slots_excludes_busy_periods(self):
        self.book()
        slots = self.store.available_slots("امروز", "haircut")
        times = {slot["time"] for slot in slots}
        self.assertIn("09:00", times)
        self.assertNotIn("09:30", times)
        self.assertNotIn("10:00", times)
        self.assertIn("11:00", times)

    def test_calendar_import_is_idempotent_and_not_customer_data(self):
        event = {"id": "external-test", "summary": "جلسه آزمایشی تقویم",
                 "start": {"dateTime": "2026-09-15T10:00:00+03:30"},
                 "end": {"dateTime": "2026-09-15T11:00:00+03:30"}}
        self.store.import_calendar_event(event)
        self.store.import_calendar_event(event)
        self.assertEqual(len(self.store.list_calendar_blocks()), 1)
        self.assertEqual(len(self.store.list_customers()), 1)
        self.assertEqual(self.store.daily_stats()["total_appointments"], 0)
        with self.assertRaises(SlotUnavailable):
            self.book()
        self.store.import_calendar_event({"id": "external-test", "status": "cancelled"})
        self.assertEqual(self.store.list_calendar_blocks(), [])
        self.book()

    def test_unknown_calendar_conflict_does_not_prevent_recording_actual_attendance(self):
        appointment = self.book()
        self.store.upsert_calendar_block("external", appointment["start_at"], appointment["end_at"])
        self.fixed_now = self.fixed_now.replace(hour=12)
        self.store.update_appointment(appointment["id"], status="completed", paid_amount_toman=100)
        self.assertEqual(self.store.daily_stats()["revenue_toman"], 100)

    def test_linked_calendar_import_does_not_double_count(self):
        appointment = self.book()
        self.store.mark_calendar_sync(appointment["id"], "synced", "google:primary:linked-test")
        event = {"id": "linked-test", "start": {"dateTime": appointment["start_at"]},
                 "end": {"dateTime": appointment["end_at"]}}
        self.store.import_calendar_event(event)
        self.store.import_calendar_event(event)
        self.assertEqual(self.store.daily_stats()["total_appointments"], 1)
        self.assertEqual(self.store.list_calendar_blocks(), [])

    def test_stale_remote_event_cannot_overwrite_pending_local_reschedule(self):
        appointment = self.book()
        self.store.mark_calendar_sync(appointment["id"], "synced", "google:primary:linked-test")
        self.store.update_appointment(appointment["id"], start_at="2026-09-15T12:00:00+03:30")
        result = self.store.import_calendar_event({"id": "linked-test", "start": {"dateTime": appointment["start_at"]},
            "end": {"dateTime": appointment["end_at"]}})
        self.assertEqual(result["kind"], "pending_local")
        self.assertEqual(self.store.get_appointment(appointment["id"])["time"], "12:00")
        self.assertNotIn("10:00", {s["time"] for s in self.store.available_slots("امروز", "haircut")})
        self.store.mark_calendar_sync(appointment["id"], "synced")
        self.assertIn("10:00", {s["time"] for s in self.store.available_slots("امروز", "haircut")})

    def test_conflicting_remote_reschedule_remains_blocked_without_overwriting_local(self):
        first = self.book()
        self.book(hour=12)
        self.store.mark_calendar_sync(first["id"], "synced", "google:primary:moved")
        result = self.store.import_calendar_event({"id": "moved", "start": {"dateTime": "2026-09-15T12:30:00+03:30"},
            "end": {"dateTime": "2026-09-15T13:30:00+03:30"}})
        self.assertEqual(result["kind"], "schedule_conflict")
        self.assertEqual(self.store.get_appointment(first["id"])["time"], "10:00")
        self.assertNotIn("13:00", {s["time"] for s in self.store.available_slots("امروز", "haircut")})

    def test_catalog_edits_and_conversation_state_persist(self):
        self.store.upsert_service({"id": "haircut", "price_toman": 500000, "duration_minutes": 45})
        self.store.set_session("test-chat", {"stage": "confirm", "verified": {"service_id": "haircut"}})
        self.store.add_message("test-chat", "user", "رزرو")
        self.store.add_message("test-chat", "assistant", "کدام خدمت؟")
        reopened = Store(self.path)
        self.assertEqual(reopened.get_session("test-chat")["stage"], "confirm")
        self.assertEqual([m["role"] for m in reopened.get_messages("test-chat")], ["user", "assistant"])
        service = next(s for s in reopened.list_services() if s["id"] == "haircut")
        self.assertEqual(service["price_toman"], 500000)
        self.assertFalse(service["is_default"])

    def test_settings_prevalidation_has_no_mutation(self):
        before = self.store.settings()
        with self.assertRaises(StoreError):
            self.store.validate_settings({"salon_name": "نام دیگر", "opening_time": "25:00"})
        self.assertEqual(self.store.settings(), before)
        valid = self.store.validate_settings({"salon_name": "نام معتبر"})
        self.assertEqual(valid["salon_name"], "نام معتبر")
        self.assertEqual(self.store.settings(), before)

    def test_calendar_retry_after_remote_timeout_is_idempotent_across_instances(self):
        appointment = self.book()
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.fake.timeout_after_insert = True
        with self.assertRaises(CalendarError):
            adapter.push_appointment(appointment["id"])
        self.assertEqual(self.store.get_appointment(appointment["id"])["calendar_sync_status"], "error")
        reopened = FakeCalendar(self.store, self.temp.name, adapter.fake)
        result = reopened.push_appointment(appointment["id"])
        self.assertTrue(result["synced"])
        self.assertEqual(adapter.fake.insert_count, 1)
        self.assertEqual(len(adapter.fake.remote), 1)

    def test_calendar_cancellation_is_propagated_and_retry_safe(self):
        appointment = self.book()
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.push_appointment(appointment["id"])
        self.store.cancel_appointment(appointment["id"])
        adapter.push_appointment(appointment["id"])
        again = adapter.push_appointment(appointment["id"])
        self.assertTrue(again["synced"])
        self.assertTrue(again["cancelled"])
        self.assertEqual(next(iter(adapter.fake.remote.values()))["status"], "cancelled")
        self.assertEqual(self.store.get_appointment(appointment["id"])["status"], "cancelled")

    def test_calendar_wrong_time_response_never_claims_success(self):
        appointment = self.book()
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.fake.bad_response = True
        with self.assertRaises(CalendarError):
            adapter.push_appointment(appointment["id"])
        self.assertEqual(self.store.get_appointment(appointment["id"])["calendar_sync_status"], "error")

    def test_concurrent_local_edit_cannot_be_marked_synced_by_stale_response(self):
        appointment = self.book()
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.fake.before_response = lambda: self.store.update_appointment(appointment["id"], start_at="2026-09-15T12:00:00+03:30")
        result = adapter.push_appointment(appointment["id"])
        self.assertFalse(result["synced"])
        current = self.store.get_appointment(appointment["id"])
        self.assertEqual(current["time"], "12:00")
        self.assertEqual(current["calendar_sync_status"], "pending")
        self.assertTrue(adapter.push_appointment(appointment["id"])["synced"])

    def test_manual_sync_retries_failed_writes_and_reports_unsynced(self):
        appointment = self.book()
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.fake.timeout_after_insert = True
        with self.assertRaises(CalendarError):
            adapter.push_appointment(appointment["id"])
        self.assertEqual(adapter.status()["unsynced_appointments"], 1)
        result = adapter.sync()
        self.assertEqual(result["outgoing_synced"], 1)
        self.assertEqual(result["outgoing_failed"], 0)
        self.assertEqual(result["unsynced_appointments"], 0)
        self.assertEqual(self.store.daily_stats()["reserved"], 1)
        self.assertEqual(self.store.list_calendar_blocks(), [])

    def test_offline_mode_cannot_activate_calendar_from_old_runtime_token(self):
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.sync()
        self.assertTrue(adapter.status()["authorized"])
        adapter.config.offline = True
        self.assertFalse(adapter.status()["authorized"])
        self.assertFalse(adapter.status()["connected"])

    def test_changing_calendar_identity_requires_explicit_new_sync(self):
        adapter = FakeCalendar(self.store, self.temp.name)
        adapter.sync()
        self.assertIsNotNone(adapter.status()["last_sync_at"])
        adapter.calendar_id = "different-calendar"
        self.assertIsNone(adapter.status()["last_sync_at"])


if __name__ == "__main__":
    unittest.main()
