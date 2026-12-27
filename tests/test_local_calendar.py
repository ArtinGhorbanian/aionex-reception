"""Local-calendar facts and interoperable private exports, entirely offline."""
from datetime import datetime, timedelta
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from salon.local_calendar import LocalCalendar
from salon.store import Store, StoreError, SlotUnavailable


class LocalCalendarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "salon.db")
        self.store.now = lambda: datetime(2026, 9, 16, 14, 0, tzinfo=self.store.timezone)
        self.calendar = LocalCalendar(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def customer(self):
        return self.store.upsert_customer("نام محرمانه آزمایش", "09123456789", notes="اطلاعات محرمانه مشتری")

    def book(self, start="2026-09-17T10:00:00+03:30", *, status="confirmed", service_id="haircut"):
        return self.store.create_appointment(self.customer()["id"], service_id, start, allow_past=True,
                                             status=status, notes="یادداشت خصوصی نوبت")

    def test_status_and_refresh_need_no_network_credentials_or_authorization(self):
        class ForbiddenConfig:
            def __getattribute__(self, name):
                raise AssertionError("Local calendar must not inspect credentials")
        adapter = LocalCalendar(self.store, ForbiddenConfig())
        with patch("socket.socket.connect", side_effect=AssertionError("No network permitted")):
            status = adapter.status()
            refreshed = adapter.sync()
        self.assertEqual(status["provider"], "local")
        self.assertTrue(status["configured"])
        self.assertTrue(status["connected"])
        self.assertTrue(status["authorized"])
        self.assertTrue(status["automatic"])
        self.assertFalse(status["requires_auth"])
        self.assertIsNone(status["last_sync_at"])
        self.assertTrue(refreshed["complete"])
        self.assertEqual(refreshed["appointments_count"], 0)
        self.assertEqual(self.store.list_customers(), [])

    def test_replacing_external_calendar_preserves_every_existing_record_and_marker(self):
        appointment = self.book()
        self.store.mark_calendar_sync(appointment["id"], "error", "google:legacy-calendar:old-event")
        self.store.upsert_calendar_block("google:legacy-calendar:old-busy", "2026-09-18T10:00:00+03:30",
                                         "2026-09-18T11:00:00+03:30", "عنوان قدیمی محرمانه")
        def snapshot():
            with self.store.connection() as db:
                return {table: [tuple(row) for row in db.execute("SELECT * FROM " + table)]
                        for table in ("appointments", "customers", "calendar_blocks")}
        before = snapshot()
        adapter = LocalCalendar(self.store)
        self.assertEqual(adapter.status()["preserved_blocks_count"], 1)
        self.assertTrue(adapter.sync()["complete"])
        self.assertTrue(adapter.push_appointment(appointment["id"])["synced"])
        adapter.month(1405, 6)
        adapter.export_ics("2026-09-01", "2026-09-30")
        self.assertEqual(snapshot(), before)
        with self.assertRaises(SlotUnavailable):
            self.book("2026-09-18T10:00:00+03:30")
        with self.assertRaises(StoreError):
            adapter.push_appointment(987654321)

    def test_jalali_leap_month_and_common_month_bounds(self):
        leap = self.calendar.month(1403, 12)
        common = self.calendar.month(1404, 12)
        self.assertEqual(len(leap["days"]), 30)
        self.assertEqual(leap["end_date"], "2025-03-20")
        self.assertEqual(leap["days"][-1]["jalali_day"], 30)
        self.assertEqual(len(common["days"]), 29)
        self.assertEqual(common["end_date"], "2026-03-20")
        self.assertEqual(leap["weekday_system"], "saturday_zero")
        self.assertEqual(leap["weekdays"][0], "شنبه")
        for day in leap["days"]:
            self.assertEqual(day["weekday"], (datetime.fromisoformat(day["date"]).weekday() + 2) % 7)

    def test_default_month_has_one_today_and_requires_both_optional_parameters(self):
        month = self.calendar.month()
        self.assertEqual((month["year"], month["month"]), (1405, 6))
        self.assertEqual([day["date"] for day in month["days"] if day["is_today"]], ["2026-09-16"])
        self.assertEqual(month["title"], "شهریور ۱۴۰۵")
        for args in ((1405, None), (None, 6), (1405, 13), (True, 6), (-1, 1)):
            with self.subTest(args=args), self.assertRaises(StoreError):
                self.calendar.month(*args)

    def test_local_midnight_counts_and_spanning_busy_blocks(self):
        # Both UTC timestamps are on September 16, but the second is tomorrow
        # in Tehran. They touch at 00:00 local time and do not overlap.
        self.book("2026-09-16T19:30:00Z")
        self.book("2026-09-16T20:30:00Z")
        self.book("2026-09-17T04:00:00+03:30", status="cancelled")
        self.store.upsert_calendar_block("old-busy", "2026-09-16T23:30:00+03:30", "2026-09-18T00:00:00+03:30")
        month = self.calendar.month(1405, 6)
        days = {day["date"]: day for day in month["days"]}
        self.assertEqual(days["2026-09-16"]["appointment_count"], 1)
        self.assertEqual(days["2026-09-17"]["appointment_count"], 2)
        self.assertEqual(days["2026-09-17"]["reserved"], 1)
        self.assertEqual(days["2026-09-17"]["cancelled"], 1)
        self.assertEqual(days["2026-09-16"]["blocked_count"], 1)
        self.assertEqual(days["2026-09-17"]["blocked_count"], 1)
        self.assertEqual(days["2026-09-18"]["blocked_count"], 0)
        self.assertNotIn("customer_name", str(month))
        self.assertNotIn("نام محرمانه", str(month))

    def test_month_reports_and_export_do_not_truncate_after_2000_appointments(self):
        customer_id = self.customer()["id"]
        start = datetime(2026, 9, 1, tzinfo=self.store.timezone)
        created = self.store._utc(self.store.now())
        rows = []
        for index in range(2105):
            instant = start + timedelta(minutes=5 * index)
            rows.append((customer_id, "haircut", self.store._utc(instant), self.store._utc(instant + timedelta(minutes=5)),
                         "confirmed", created, created))
        with self.store.connection(write=True) as db:
            db.executemany("""INSERT INTO appointments(customer_id,service_id,start_at,end_at,status,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?)""", rows)
        month = self.calendar.month(1405, 6)
        self.assertEqual(sum(day["appointment_count"] for day in month["days"]), 2105)
        self.assertEqual(sum(day["reserved"] for day in month["days"]), 2105)
        self.assertEqual(month["totals"]["total_appointments"], 2105)
        self.assertEqual(month["totals"]["reserved_customers"], 1)
        self.assertEqual(self.store.report_stats()["reserved"], 2105)
        exported = self.calendar.export_ics("2026-09-01", "2026-09-10")
        self.assertEqual(exported.count(b"BEGIN:VEVENT\r\n"), 2105)

    def test_ics_utc_private_content_utf8_folding_and_text_escaping(self):
        name = "مو, پوست; ترمیم\\مو\r\nسطر دوم " + "زیبایی " * 15
        self.store.upsert_service({"id": "export-service", "name": name, "duration_minutes": 60})
        self.book(service_id="export-service")
        payload = self.calendar.export_ics("2026-09-17", "2026-09-17")
        self.assertIsInstance(payload, bytes)
        self.assertTrue(payload.startswith(b"BEGIN:VCALENDAR\r\n"))
        self.assertTrue(payload.endswith(b"END:VCALENDAR\r\n"))
        self.assertNotIn(b"\n", payload.replace(b"\r\n", b""))
        for line in payload.split(b"\r\n"):
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")  # Physical folds never split multibyte letters.
        text = payload.replace(b"\r\n ", b"").decode("utf-8")
        self.assertIn("DTSTART:20260917T063000Z", text)
        self.assertIn("DTEND:20260917T073000Z", text)
        self.assertIn("SUMMARY:مو\\, پوست\\; ترمیم\\\\مو\\nسطر دوم", text)
        self.assertIn("CLASS:PRIVATE", text)
        for private in ("نام محرمانه", "اطلاعات محرمانه", "یادداشت خصوصی", "09123456789", "+989123456789"):
            self.assertNotIn(private, text)

    def test_ics_uid_is_stable_when_appointment_is_cancelled(self):
        appointment = self.book()
        first = self.calendar.export_ics("2026-09-17", "2026-09-17").replace(b"\r\n ", b"").decode()
        self.store.cancel_appointment(appointment["id"])
        cancelled = self.calendar.export_ics("2026-09-17", "2026-09-17").replace(b"\r\n ", b"").decode()
        first_uid = re.search(r"^UID:(.+)$", first, re.M).group(1)
        cancelled_uid = re.search(r"^UID:(.+)$", cancelled, re.M).group(1)
        self.assertEqual(first_uid, cancelled_uid)
        self.assertIn("STATUS:CANCELLED", cancelled)
        self.assertIn("TRANSP:TRANSPARENT", cancelled)
        self.assertIn("X-SALON-STATUS:CANCELLED", cancelled)

    def test_preserved_busy_blocks_export_without_original_titles_or_identifiers(self):
        self.store.upsert_calendar_block("google:private-address@example.invalid:external-private-id",
            "2026-09-17T00:15:00+03:30", "2026-09-17T01:00:00+03:30", "نام مشتری و شماره محرمانه")
        text = self.calendar.export_ics("2026-09-17", "2026-09-17").replace(b"\r\n ", b"").decode()
        self.assertIn("DTSTART:20260916T204500Z", text)
        self.assertIn("X-SALON-SOURCE:PRESERVED-BUSY", text)
        self.assertIn("SUMMARY:زمان مسدودشده از تقویم قبلی", text)
        for private in ("نام مشتری", "شماره محرمانه", "private-address", "external-private-id"):
            self.assertNotIn(private, text)

    def test_export_bounds_are_explicit_and_never_silently_truncated(self):
        self.assertTrue(self.calendar.export_ics("2024-01-01", "2024-12-31"))  # 366 inclusive days.
        for start, end in (("2024-01-01", "2025-01-01"), ("2026-09-18", "2026-09-17"), ("2026-09-17", None)):
            with self.subTest(start=start, end=end), self.assertRaises(StoreError):
                self.calendar.export_ics(start, end)


if __name__ == "__main__":
    unittest.main()
