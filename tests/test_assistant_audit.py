"""Regressions for actual conversational failures found during the agent audit."""
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from salon.assistant import Assistant
from salon.store import Store


class AssistantAuditTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.now = datetime(2026, 9, 30, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        self.store.now = lambda: self.now
        self.store.update_settings({"business_hours_confirmed": True, "work_days": list(range(7)), "phone": "02112345678"})
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی مو", "duration_minutes": 60, "price_toman": 400000})
        self.assistant = Assistant(self.store, SimpleNamespace(search=lambda *a, **k: []), {"offline": True})

    def tearDown(self):
        self.store._keeper.close()

    def ask(self, text, user=101):
        return self.assistant.respond(text, "audit", telegram_id=user)

    def confirm_preview(self):
        self.ask("رزرو کوتاهی برای فردا")
        self.ask("۱۰:۰۰")
        self.ask("مریم رضایی")
        return self.ask("۰۹۱۲۳۴۵۶۷۸۹")

    def appointment(self, user=101):
        customer = self.store.upsert_customer("مریم رضایی", telegram_id=user)
        return self.store.create_appointment(customer["id"], "haircut", "2026-10-01T10:00:00+03:30")

    def test_advertised_and_natural_cancel_commands_always_require_confirmation(self):
        row = self.appointment()
        for text in (f"لغو نوبت کد {row['id']}", f"لغو نوبت شماره {row['id']}",
                     f"نوبت شماره {row['id']} رو لغو کن", f"کنسل کردن رزرو #{row['id']}"):
            with self.subTest(text=text):
                result = self.ask(text)
                self.assertIn("تایید لغو", result["answer"])
                self.assertNotIn("شماره سالن", result["answer"])
                self.assertEqual(self.store.get_appointment(row["id"])["status"], "confirmed")
        result = self.ask("تایید لغو")
        self.assertEqual(result["actions"], [{"type": "appointment_cancelled", "id": row["id"]}])

    def test_cancel_can_leave_consultation_without_touching_booking_draft(self):
        row = self.appointment()
        self.ask("رزرو کوتاهی برای پس فردا")
        self.ask("راهنمایی و مشاوره")
        before = self.store.get_session("customer:telegram:101")["booking"].copy()
        self.assertIn("تایید لغو", self.ask(f"لغو نوبت کد {row['id']}")["answer"])
        self.ask("تایید لغو")
        self.assertEqual(self.store.get_session("customer:telegram:101")["booking"], before)

    def test_natural_cancel_cannot_select_another_customers_booking(self):
        row = self.appointment(user=202)
        self.store.upsert_customer("مشتری دیگر", telegram_id=101)
        result = self.ask(f"نوبت شماره {row['id']} رو لغو کن")
        self.assertIn("پیدا نشد", result["answer"])
        self.assertNotIn("cancel_id", self.store.get_session("customer:telegram:101"))
        self.assertEqual(self.store.get_appointment(row["id"])["status"], "confirmed")

    def test_changed_price_and_duration_need_fresh_explicit_consent(self):
        self.confirm_preview()
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی مو", "duration_minutes": 90, "price_toman": 600000})
        result = self.ask("تایید نهایی")
        self.assertIn("تغییر کرده", result["answer"])
        self.assertIn("۶۰۰,۰۰۰", result["answer"])
        self.assertIn("۹۰ دقیقه", result["answer"])
        self.assertEqual(self.store.list_appointments(), [])
        self.assertEqual(self.store.list_customers(), [])
        self.assertEqual(self.ask("تایید نهایی")["actions"], [])
        result = self.ask("تایید نهایی ۲")
        row = self.store.get_appointment(result["actions"][0]["id"])
        self.assertEqual(row["price_toman"], 600000)
        self.assertEqual(row["duration_minutes"], 90)

    def test_concurrent_catalogue_change_is_rejected_by_transaction_then_repreviewed(self):
        self.confirm_preview()
        original = self.assistant._sync_before_confirmation

        def racing_update(*args, **kwargs):
            self.store.upsert_service({"id": "haircut", "name": "کوتاهی مو", "duration_minutes": 60, "price_toman": 700000})
            return original(*args, **kwargs)

        with patch.object(self.assistant, "_sync_before_confirmation", side_effect=racing_update):
            result = self.ask("تایید نهایی")
        self.assertIn("۷۰۰,۰۰۰", result["answer"])
        self.assertEqual(self.store.list_appointments(), [])
        self.assertEqual(result["actions"], [])
        self.assertTrue(result["booking_review_required"])
        self.assertEqual(self.store.list_customers(), [])
        self.assertEqual(self.ask("تایید نهایی ۲")["actions"][0]["type"], "appointment_created")

    def test_inactive_selected_service_is_removed_without_crashing_or_booking(self):
        self.confirm_preview()
        self.store.upsert_service({"id": "nails", "name": "مانیکور", "duration_minutes": 60})
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی مو", "active": False})
        result = self.ask("تایید نهایی")
        self.assertIn("دیگر برای رزرو فعال نیست", result["answer"])
        self.assertNotIn("service_id", self.store.get_session("customer:telegram:101")["booking"])
        self.assertEqual(self.store.list_appointments(), [])

    def test_committed_booking_is_recovered_after_session_save_failure_and_catalogue_change(self):
        self.confirm_preview()
        original = self.store.set_session

        def fail_receipt_save(key, state):
            if state.get("last_appointment_id"):
                raise RuntimeError("simulated session write failure after appointment commit")
            return original(key, state)

        with patch.object(self.store, "set_session", side_effect=fail_receipt_save):
            with self.assertRaises(RuntimeError):
                self.ask("تایید نهایی")
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی مو", "duration_minutes": 90, "price_toman": 900000, "active": False})
        result = self.ask("تغییر ساعت")
        self.assertTrue(result["booking_recovered"])
        self.assertIn("۴۰۰,۰۰۰", result["answer"])
        self.assertNotIn("۹۰۰,۰۰۰", result["answer"])
        self.assertEqual(len(self.store.list_appointments()), 1)
        self.assertNotIn("booking", self.store.get_session("customer:telegram:101"))

    def test_recovery_verifies_telegram_owner(self):
        self.confirm_preview()
        stolen = self.store.get_session("customer:telegram:101")["booking"].copy()
        self.ask("تایید نهایی")
        self.store.set_session("customer:telegram:202", {"booking": stolen})
        result = self.ask("تایید نهایی", user=202)
        self.assertNotIn("booking_recovered", result)
        self.assertNotIn("۴۰۰,۰۰۰", result["answer"])
        self.assertEqual(len(self.store.list_appointments()), 1)

    def test_targeted_time_edit_keeps_identity_and_requires_new_confirmation(self):
        self.confirm_preview()
        before = self.store.get_session("customer:telegram:101")["booking"].copy()
        self.assertIn("زمان‌های آزاد", self.ask("تغییر ساعت")["answer"])
        result = self.ask("۱۱:۰۰")
        self.assertIn("تایید نهایی", result["answer"])
        after = self.store.get_session("customer:telegram:101")["booking"]
        for field in ("name", "phone", "service_id", "day", "request_id"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(after["start_at"][11:16], "11:00")
        self.assertEqual(self.store.list_appointments(), [])
        self.assertEqual(self.ask("تایید نهایی")["actions"], [])
        self.assertEqual(self.ask("تایید نهایی ۲")["actions"][0]["type"], "appointment_created")

    def test_targeted_day_and_service_edits_keep_contact_details(self):
        self.confirm_preview()
        self.assertIn("چه روزی", self.ask("تغییر روز")["answer"])
        self.ask("پس فردا")
        self.ask("۱۱:۰۰")
        self.store.upsert_service({"id": "nails", "name": "مانیکور", "duration_minutes": 30, "price_toman": 200000})
        self.assertIn("کدام خدمت", self.ask("تغییر خدمت")["answer"])
        self.ask("مانیکور")
        self.ask("۱۲:۰۰")
        booking = self.store.get_session("customer:telegram:101")["booking"]
        self.assertEqual(booking["service_id"], "nails")
        self.assertEqual(booking["day"], "2026-10-02")
        self.assertEqual(booking["name"], "مریم رضایی")
        self.assertEqual(booking["phone"], "09123456789")
        self.assertEqual(self.store.list_appointments(), [])

    def test_stale_manager_date_does_not_leak_into_new_day_report(self):
        first = self.assistant.respond("رزروهای فردا", "manager", role="manager")
        self.assertEqual(first["scope"][0]["start_date"], "2026-10-01")
        self.now += timedelta(days=3)
        result = self.assistant.respond("مشتری داریم؟", "manager", role="manager")
        self.assertEqual(result["scope"][0]["start_date"], "2026-10-03")
        self.assertFalse(result["context_inherited"])
        self.assertIn("چون روزی مشخص نکردید", result["answer"])

    def test_expired_short_followup_clarifies_without_querying_wrong_date(self):
        self.assistant.respond("رزروهای فردا", "manager", role="manager")
        self.now += timedelta(minutes=31)
        with patch.object(self.store, "report_stats", wraps=self.store.report_stats) as stats:
            result = self.assistant.respond("چطور؟", "manager", role="manager")
        self.assertTrue(result["clarification_required"])
        stats.assert_not_called()


if __name__ == "__main__":
    unittest.main()
