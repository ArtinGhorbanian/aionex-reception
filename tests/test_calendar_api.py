"""Authenticated local-calendar routes, tested in-process and fully offline."""
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.config import Config
from tests.auth_helper import manager_headers


class LocalCalendarAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # Deliberately fake values detect accidental API/export disclosure. No
        # real environment files or provider credentials are loaded by this test.
        self.private_values = ("synthetic-private-openai-value", "synthetic-private-telegram-value",
                               "synthetic-private-google-value")
        self.config = Config(data_dir=Path(self.temp.name), offline=True,
            openai_api_key=self.private_values[0], telegram_token=self.private_values[1],
            calendar_credentials={"GOOGLE_TOKEN": self.private_values[2]})
        self.app = create_app(self.config)
        self.store = self.app.state.store
        self.store.now = lambda: datetime(2026, 9, 16, 12, 0, tzinfo=self.store.timezone)
        self.client = TestClient(self.app)
        self.headers = manager_headers(self.client)

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def book(self):
        customer = self.store.upsert_customer("نام خصوصی مشتری آزمایش", "09123456789", notes="یادداشت خصوصی مشتری")
        return self.store.create_appointment(customer["id"], "haircut", "2026-09-17T10:00:00+03:30",
            allow_past=True, notes="یادداشت خصوصی نوبت")

    def assert_no_credentials(self, content):
        for value in self.private_values:
            self.assertNotIn(value, content)

    def test_calendar_read_and_refresh_routes_require_manager_session(self):
        stranger = TestClient(self.app)
        try:
            self.assertEqual(stranger.get("/api/calendar/month").status_code, 401)
            self.assertEqual(stranger.get("/api/calendar/export.ics", params={
                "start_date": "2026-09-17", "end_date": "2026-09-17"}).status_code, 401)
            self.assertEqual(stranger.post("/api/calendar/sync").status_code, 401)
        finally:
            stranger.close()
        self.assertEqual(self.client.post("/api/calendar/sync").status_code, 403)

    def test_default_jalali_month_reports_real_local_counts_without_customer_names(self):
        self.book()
        response = self.client.get("/api/calendar/month")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual((payload["year"], payload["month"]), (1405, 6))
        self.assertEqual(payload["weekday_system"], "saturday_zero")
        self.assertEqual(payload["weekdays"][0], "شنبه")
        tomorrow = next(day for day in payload["days"] if day["date"] == "2026-09-17")
        self.assertEqual(tomorrow["appointment_count"], 1)
        self.assertEqual(tomorrow["reserved"], 1)
        self.assertEqual(payload["totals"]["total_appointments"], 1)
        self.assertNotIn("نام خصوصی مشتری", response.text)
        self.assertNotIn("09123456789", response.text)
        self.assert_no_credentials(response.text)

    def test_explicit_month_parameters_reach_jalali_leap_month(self):
        response = self.client.get("/api/calendar/month", params={"year": 1403, "month": 12})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(len(payload["days"]), 30)
        self.assertEqual(payload["end_date"], "2025-03-20")
        self.assertEqual(payload["days"][-1]["jalali_day"], 30)

    def test_incomplete_invalid_or_non_numeric_month_parameters_rejected(self):
        for parameters, expected in (({"year": 1405}, 400), ({"month": 6}, 400),
                                     ({"year": 1405, "month": 13}, 400),
                                     ({"year": 1405, "month": 0}, 400),
                                     ({"year": "invalid", "month": 6}, 422)):
            with self.subTest(parameters=parameters):
                response = self.client.get("/api/calendar/month", params=parameters)
                self.assertEqual(response.status_code, expected, response.text)
                self.assertIn("detail", response.json())

    def test_export_is_private_ics_attachment_with_correct_utc_time(self):
        self.book()
        response = self.client.get("/api/calendar/export.ics", params={
            "start_date": "2026-09-17", "end_date": "2026-09-17"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/calendar", response.headers["content-type"])
        self.assertIn("charset=utf-8", response.headers["content-type"])
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn("salon-calendar.ics", response.headers["content-disposition"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.content.startswith(b"BEGIN:VCALENDAR\r\n"))
        self.assertTrue(response.content.endswith(b"END:VCALENDAR\r\n"))
        unfolded = response.content.replace(b"\r\n ", b"").decode("utf-8")
        self.assertIn("DTSTART:20260917T063000Z", unfolded)
        self.assertIn("SUMMARY:کوتاهی و براشینگ", unfolded)
        self.assertIn("CLASS:PRIVATE", unfolded)
        for private in ("نام خصوصی مشتری", "یادداشت خصوصی", "09123456789", "+989123456789"):
            self.assertNotIn(private, unfolded)
        self.assert_no_credentials(unfolded)

    def test_export_requires_paired_bounds_and_rejects_oversized_range(self):
        for parameters, expected in (({}, 422), ({"start_date": "2026-09-17"}, 422),
            ({"end_date": "2026-09-17"}, 422),
            ({"start_date": "2024-01-01", "end_date": "2025-01-01"}, 400),
            ({"start_date": "2026-09-18", "end_date": "2026-09-17"}, 400),
            ({"start_date": "not-a-date", "end_date": "2026-09-17"}, 400)):
            with self.subTest(parameters=parameters):
                response = self.client.get("/api/calendar/export.ics", params=parameters)
                self.assertEqual(response.status_code, expected, response.text)
                self.assertIn("detail", response.json())
                self.assertNotIn("content-disposition", response.headers)

    def test_refresh_works_offline_without_provider_transport_or_marker_changes(self):
        appointment = self.book()
        self.store.mark_calendar_sync(appointment["id"], "error", "google:old-calendar:old-event")
        self.store.upsert_calendar_block("google:old-calendar:busy-event", "2026-09-18T10:00:00+03:30",
                                         "2026-09-18T11:00:00+03:30", "رویداد محفوظ")
        before = self.store.get_appointment(appointment["id"])
        self.assertTrue(self.config.offline)
        with ExitStack() as guards:
            guards.enter_context(patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("No external HTTP")))
            guards.enter_context(patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=AssertionError("No external async HTTP")))
            guards.enter_context(patch("http.client.HTTPConnection.request", side_effect=AssertionError("No Google HTTP")))
            guards.enter_context(patch("http.client.HTTPSConnection.request", side_effect=AssertionError("No Google HTTPS")))
            response = self.client.post("/api/calendar/sync", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["provider"], "local")
        self.assertTrue(payload["complete"])
        self.assertTrue(payload["connected"])
        self.assertFalse(payload["requires_auth"])
        self.assertIsNone(payload["last_sync_at"])
        self.assertEqual(payload["preserved_blocks_count"], 1)
        self.assertEqual(self.store.get_appointment(appointment["id"]), before)
        self.assertEqual(len(self.store.list_calendar_blocks()), 1)
        self.assert_no_credentials(response.text)

    def test_integrations_reports_local_calendar_without_authentication(self):
        response = self.client.get("/api/integrations")
        self.assertEqual(response.status_code, 200, response.text)
        status = response.json()["calendar"]
        self.assertEqual(status["provider"], "local")
        self.assertTrue(status["automatic"])
        self.assertTrue(status["configured"])
        self.assertTrue(status["connected"])
        self.assertFalse(status["requires_auth"])
        self.assert_no_credentials(response.text)

    def test_voice_chat_source_is_accepted_but_does_not_supply_a_new_role(self):
        with patch.object(self.app.state.assistant, "respond", return_value={"answer": "پاسخ آزمایش"}) as respond:
            response = self.client.post("/api/chat", headers=self.headers, json={
                "message": "فردا چند نوبت داریم؟", "session_id": "voice-test", "input_source": "voice"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["answer"], "پاسخ آزمایش")
        self.assertEqual(respond.call_args.args[:2], ("فردا چند نوبت داریم؟", "manager-voice-test"))
        self.assertEqual(respond.call_args.kwargs["role"], "manager")

    def test_invalid_voice_source_is_rejected_before_assistant_runs(self):
        with patch.object(self.app.state.assistant, "respond") as respond:
            for source in ("admin", "voice<script>", None, 42):
                with self.subTest(source=source):
                    response = self.client.post("/api/chat", headers=self.headers, json={
                        "message": "گزارش نوبت‌ها", "input_source": source})
                    self.assertEqual(response.status_code, 422, response.text)
            respond.assert_not_called()


if __name__ == "__main__":
    unittest.main()
