from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from salon.assistant import Assistant
from salon.knowledge import KnowledgeBase
from salon.store import Store


class ManagerLanguageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "salon.db")
        self.store.now = lambda: datetime(2026, 9, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        self.store.update_settings({"business_hours_confirmed": True, "work_days": list(range(7))})
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی", "duration_minutes": 60, "price_toman": 400000})
        self.customer = self.store.upsert_customer("مریم رضایی")
        self.tomorrow_customer = self.store.upsert_customer("سارا احمدی")
        self.store.create_appointment(self.customer["id"], "haircut", "2026-09-16T09:00:00+03:30", allow_past=True, status="completed", paid_amount_toman=300000)
        self.store.create_appointment(self.customer["id"], "haircut", "2026-09-16T16:00:00+03:30")
        self.store.create_appointment(self.tomorrow_customer["id"], "haircut", "2026-09-17T10:00:00+03:30")
        self.store.create_appointment(self.customer["id"], "haircut", "2026-09-19T10:00:00+03:30")
        self.store.create_appointment(self.customer["id"], "haircut", "2025-09-19T10:00:00+03:30", allow_past=True)
        self.knowledge = KnowledgeBase(Path(self.temp.name) / "knowledge.db")
        self.assistant = Assistant(self.store, self.knowledge, {})

    def tearDown(self):
        self.temp.cleanup()

    def ask(self, text, session="manager-test"):
        return self.assistant.respond(text, session, role="manager")

    def test_exact_user_upcoming_question_and_customer_followup_keep_future_scope(self):
        first = self.ask("رزروهای چند روز بعد رو به من بگو، اصلا ببین رزرویی داریم یا نه.")
        self.assertEqual(first["data"]["reserved"], 2)
        self.assertEqual(first["scope"][0]["start_date"], "2026-09-17")
        self.assertIsNone(first["scope"][0]["end_date"])
        self.assertIn("۲۶ شهریور ۱۴۰۵", first["answer"])
        self.assertIn("به بعد", first["answer"])
        second = self.ask("بررسی کن ببین مشتری داریم یا نه")
        self.assertTrue(second["context_inherited"])
        self.assertEqual(second["scope"], first["scope"])
        self.assertEqual(second["data"]["reserved_customers"], 2)
        self.assertIn("بله", second["answer"])
        self.assertNotIn("۰ مشتری", second["answer"])
        # Context is durable and independent of the model/history window.
        restored = Assistant(self.store, self.knowledge, {})
        again = restored.respond("مشتری داریم؟", "manager-test", role="manager")
        self.assertEqual(again["scope"], first["scope"])

    def test_tomorrow_followup_transcription_variants_select_tomorrow(self):
        self.ask("رزروهای چند روز بعد")
        for text in ("برای فرداشی", "برای فردا چی"):
            result = self.ask(text)
            self.assertEqual(result["scope"][0]["start_date"], "2026-09-17")
            self.assertEqual(result["scope"][0]["end_date"], "2026-09-17")
            self.assertEqual(result["data"]["reserved_customers"], 1)
            self.assertIn("سارا احمدی", result["answer"])

    def test_unrecognized_phrase_clarifies_without_running_any_report(self):
        self.ask("رزروهای فردا")
        previous = self.store.get_session("manager:manager-test")
        with patch.object(self.store, "report_stats", wraps=self.store.report_stats) as report:
            result = self.ask("منوی پاسخ")
            self.assertTrue(result["clarification_required"])
            self.assertNotIn("data", result)
            report.assert_not_called()
        self.assertEqual(self.store.get_session("manager:manager-test"), previous)

    def test_jalali_named_mixed_and_spoken_dates_resolve_actual_appointments(self):
        for text in ("رزروهای 28 شهریور", "رزروهای ۱۴۰۵/۰۶/۲8", "رزروهای بیست و هشت شش هزار و چهارصد و پنج"):
            with self.subTest(text=text):
                result = self.ask(text)
                self.assertEqual(result["data"]["reserved"], 1)
                self.assertEqual(result["scope"][0]["start_date"], "2026-09-19")
                self.assertIn("۲۸ شهریور ۱۴۰۵", result["answer"])
        current = self.ask("رزروهای 28 شهریور")
        self.assertIn("سال جاری", current["answer"])
        historical = self.ask("رزروهای 28 شهریور 1404")
        self.assertEqual(historical["scope"][0]["start_date"], "2025-09-19")
        self.assertIn("۲۸ شهریور ۱۴۰۴", historical["answer"])
        self.assertNotIn("سال جاری", historical["answer"])

    def test_invalid_dates_do_not_query_today_or_corrupt_previous_scope(self):
        self.ask("رزروهای فردا")
        for text in ("رزروهای ۱۴۰۵/۱۳/۲۸", "مشتری ۳۲ شهریور داشتیم؟", "رزروهای 28/6"):
            with self.subTest(text=text), patch.object(self.store, "report_stats", wraps=self.store.report_stats) as report:
                result = self.ask(text)
                self.assertTrue(result["clarification_required"])
                self.assertNotIn("data", result)
                report.assert_not_called()
        self.assertEqual(self.ask("مشتری داریم؟")["scope"][0]["start_date"], "2026-09-17")

    def test_manager_sessions_do_not_share_period_or_topic(self):
        self.ask("رزروهای چند روز بعد", "alice")
        bob = self.ask("مشتری داریم؟", "bob")
        alice = self.ask("مشتری داریم؟", "alice")
        self.assertEqual(bob["scope"][0]["start_date"], "2026-09-16")
        self.assertFalse(bob["context_inherited"])
        self.assertEqual(alice["scope"][0]["start_date"], "2026-09-17")
        self.assertTrue(alice["context_inherited"])

    def test_today_general_customers_distinguishes_reservations_from_arrivals(self):
        result = self.ask("امروز مشتری داریم؟")
        self.assertIn("۱ نوبت فعال", result["answer"])
        self.assertIn("مراجعهٔ واقعی ثبت‌شده: ۱ مشتری", result["answer"])
        future = self.ask("فردا مشتری داریم؟")
        self.assertIn("۱ مشتری یکتا", future["answer"])
        self.assertNotIn("مراجعهٔ واقعی", future["answer"])

    def test_ranges_months_and_finance_use_real_period_totals(self):
        tomorrow_to_weekend = self.ask("رزروهای از فردا تا سه روز بعد")
        self.assertEqual(tomorrow_to_weekend["data"]["reserved"], 2)
        self.assertEqual(tomorrow_to_weekend["scope"][0]["end_date"], "2026-09-19")
        income = self.ask("درآمد این ماه چقدر است؟")
        self.assertEqual(income["data"]["revenue_toman"], 300000)
        self.assertEqual(income["scope"][0]["start_date"], "2026-08-23")
        self.assertIn("۳۰۰,۰۰۰", income["answer"])

    def test_upcoming_counts_are_full_and_details_are_capped_after_status_filter(self):
        for day, hour in ((17, 12), (17, 14), (17, 16), (19, 12), (19, 14), (19, 16)):
            self.store.create_appointment(self.customer["id"], "haircut", f"2026-09-{day:02d}T{hour:02d}:00:00+03:30")
        cancelled = self.store.create_appointment(self.customer["id"], "haircut", "2026-09-17T09:00:00+03:30")
        self.store.cancel_appointment(cancelled["id"])
        result = self.ask("رزروهای آینده")
        self.assertEqual(result["data"]["reserved"], 8)
        self.assertEqual(len(result["appointments"]), 5)
        self.assertTrue(all(a["status"] != "cancelled" for a in result["appointments"]))
        self.assertIn("۳ نوبت فعال دیگر", result["answer"])
        self.assertEqual(result["data"]["reserved_customers"], 2)

    def test_customer_still_cannot_access_manager_facts(self):
        before = self.store.list_appointments()
        result = self.assistant.respond("برای فردا چند تا مشتری داریم؟", "customer", telegram_id=900)
        self.assertNotIn("data", result)
        self.assertEqual(self.store.list_appointments(), before)
        self.assertEqual(self.store.get_session("manager:customer"), {})


if __name__ == "__main__":
    unittest.main()
