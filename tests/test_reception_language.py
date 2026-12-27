"""Persian customer conversations against an isolated, deterministic ledger."""
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from public_demo.ai import DemoAssistant
from public_demo.seed import seed
from salon.store import Store


class ReceptionLanguageTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store._keeper.close)
        self.now = datetime(2026, 9, 21, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        seed(self.store)
        self.bot = DemoAssistant(self.store, SimpleNamespace(search=lambda *a, **k: []),
                                 {}, tenant_id="test-workspace")
        provider = patch.object(self.bot.gateway, "_get_client", side_effect=AssertionError("unexpected provider call"))
        provider.start()
        self.addCleanup(provider.stop)

    def ask(self, text, session="browser"):
        return self.bot.respond(text, session)

    def block(self, hour):
        customer = self.store.upsert_customer("مشتری دیگر")
        return self.store.create_appointment(customer["id"], "haircut", f"2026-09-22T{hour}:00+03:30")

    def test_colloquial_price_duration_followup_and_choice_before_consent(self):
        quote = self.ask("کوتاهی مو چقدر درمیاد و چقدر طول می‌کشه؟")
        self.assertIn("۴۰۰,۰۰۰ تومان", quote["answer"])
        self.assertIn("۶۰ دقیقه", quote["answer"])
        self.assertNotIn("مانیکور", quote["answer"])
        self.assertEqual(self.store.list_appointments(), [])
        options = self.ask("فردا عصر چی؟")["available_times"]
        self.assertTrue(all("16:00" <= t < "20:00" for t in options))
        self.assertIn("نام", self.ask("دومی")["answer"])
        self.assertIn("شماره", self.ask("مشتری آزمایشی")["answer"])
        self.assertIn("تایید نهایی", self.ask("۰۹۰۰۰۰۰۰۰۰۲")["answer"])
        self.assertEqual(self.store.list_customers(), [])
        self.assertEqual(self.store.list_appointments(), [])
        saved = self.ask("تایید نهایی")["actions"][0]
        self.assertEqual(self.store.get_appointment(saved["id"])["start_at"][11:16], options[1])

    def test_missing_service_then_afternoon_and_spoken_half_hour(self):
        self.assertIn("کدام خدمت", self.ask("فردا بعدازظهر وقت خالی دارید؟")["answer"])
        options = self.ask("مانیکور")["available_times"]
        self.assertIn("17:30", options)
        self.assertTrue(all("12:00" <= t < "18:00" for t in options))
        self.assertIn("نام", self.ask("ساعت پنج و نیم عصر")["answer"])
        draft = self.store.get_session("customer:browser")["booking"]
        self.assertEqual(draft["start_at"][11:16], "17:30")

    def test_busy_slot_suggests_only_real_nearby_times_without_contact_disclosure(self):
        self.block("17:00")
        result = self.ask("فردا برای کوتاهی ساعت ۵ عصر وقت دارین؟")
        self.assertIn("در دسترس نیست", result["answer"])
        self.assertNotIn("مشتری دیگر", result["answer"])
        self.assertIn("16:00", result["available_times"])
        self.assertIn("18:00", result["available_times"])
        self.assertNotIn("17:00", result["available_times"])
        self.assertNotIn("16:30", result["available_times"])
        available = {s["time"] for s in self.store.available_slots("2026-09-22", "haircut")}
        self.assertTrue(set(result["available_times"]) <= available)
        self.assertEqual(result["actions"], [])

    def test_open_question_is_not_a_slot_selection(self):
        reply = self.ask("فردا برای کوتاهی ساعت ۵ عصر وقت دارین؟")
        self.assertIn("۱۷:۰۰ آزاد است", reply["answer"])
        self.assertNotIn("start_at", self.store.get_session("customer:browser")["booking"])
        self.assertEqual(self.store.list_customers(), [])

    def test_ordinal_never_silently_switches_when_slot_disappears(self):
        first = self.ask("فردا عصر برای کوتاهی وقت دارید؟")["available_times"][0]
        self.block(first)
        retry = self.ask("همون اولی رو می‌خوام")
        self.assertIn("در دسترس نیست", retry["answer"])
        self.assertNotIn(first, retry["available_times"])
        self.assertNotIn("start_at", self.store.get_session("customer:browser")["booking"])

    def test_conditional_waitlist_does_not_cancel_or_change_a_draft(self):
        for text in ("رزرو کوتاهی برای فردا", "۱۴:۰۰", "مشتری آزمایشی", "۰۹۰۰۰۰۰۰۰۰۲", "تایید نهایی"):
            result = self.ask(text)
        row = result["actions"][0]["id"]
        self.ask("فردا عصر برای کوتاهی وقت خالی دارید؟")
        before = self.store.get_session("customer:browser")
        for text in ("اگر کسی فردا نوبتش رو کنسل کرد به من خبر بده.",
                     f"اگر جا باز شد لغو نوبت کد {row} رو انجام بده", "منو تو لیست انتظار بذار"):
            response = self.ask(text)
            self.assertIn("فهرست انتظار", response["answer"])
            self.assertIn("نمی‌توانم", response["answer"])
            self.assertEqual(response["actions"], [])
            self.assertEqual(self.store.get_session("customer:browser"), before)
        self.assertEqual(self.store.get_appointment(row)["status"], "confirmed")

    def test_price_and_slots_combined_recheck_catalogue_and_hours(self):
        self.store.upsert_service({"id": "haircut", "price_toman": 720000, "duration_minutes": 120})
        result = self.ask("کوتاهی چقد می‌گیرین و فردا عصر وقت خالی دارین؟")
        self.assertIn("۷۲۰,۰۰۰", result["answer"])
        self.assertIn("۱۲۰ دقیقه", result["answer"])
        self.assertEqual(result["available_times"][-1], "18:00")
        self.store.update_settings({"business_hours_confirmed": False})
        self.assertNotIn("available_times", self.ask("برای مانیکور فردا عصر وقت دارین؟", "another"))

    def test_price_context_is_short_and_private(self):
        self.ask("مانیکور چقدر درمیاد؟")
        self.assertIn("کدام خدمت", self.ask("فردا عصر وقت دارید؟", "another")["answer"])
        self.now += timedelta(minutes=16)
        self.assertIn("کدام خدمت", self.ask("فردا عصر وقت دارید؟")["answer"])

    def test_numeric_and_spoken_ranges_do_not_discard_tomorrow(self):
        for index, phrase in enumerate(("فردا بین ساعت ۱۶ تا ۱۸ برای کوتاهی وقت داری؟",
                                        "فردا بین چهار تا شش عصر برای کوتاهی وقت دارین؟")):
            result = self.ask(phrase, str(index))
            self.assertEqual(result["available_times"], ["16:00", "16:30", "17:00", "17:30", "18:00"])
            self.assertEqual(self.store.get_session(f"customer:{index}")["booking"]["day"], "2026-09-22")

    def test_spoken_evening_selection_and_edit_never_treat_question_as_name(self):
        self.ask("کوتاهی و براشینگ فردا عصر جا دارید؟")
        self.ask("ساعت پنج")
        self.assertIn("تغییر ساعت", self.ask("شب وقت خالی دارید؟")["answer"])
        draft = self.store.get_session("customer:browser")["booking"]
        self.assertEqual(draft["start_at"][11:16], "17:00")
        self.assertNotIn("name", draft)
        self.assertIn("available_times", self.ask("تغییر ساعت"))

    def test_polite_availability_condition_is_not_a_waitlist_request(self):
        reply = self.ask("اگه برای کوتاهی فردا عصر وقت خالی دارید چه ساعت‌هایی دارید؟")
        self.assertIn("available_times", reply)
        self.assertNotIn("فهرست انتظار", reply["answer"])
        self.assertEqual(self.store.list_appointments(), [])
