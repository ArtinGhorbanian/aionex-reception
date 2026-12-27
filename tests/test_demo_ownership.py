"""Ownership of temporary browser bookings across sessions and channels."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from public_demo.app import COOKIE, create_app
from public_demo.config import DemoConfig


class DemoOwnershipTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(DemoConfig(data_dir=Path(temp.name) / "state"))
        self.headers = {}
        for label in ("first", "other"):
            client = TestClient(self.app, base_url="https://aionex-ai.com")
            self.addCleanup(client.close)
            setattr(self, label, client)
            result = client.get("/demo/api/bootstrap")
            self.headers[client] = {"x-csrf-token": result.json()["csrf_token"]}
        self.tenant = self.app.state.registry.resolve(self.first.cookies.get(COOKIE))
        model = patch("public_demo.ai.ModelGateway._get_client", side_effect=AssertionError("Unexpected provider call"))
        model.start()
        self.addCleanup(model.stop)

    def chat(self, message, client=None):
        client = client or self.first
        response = client.post("/demo/api/demo/web-chat", headers=self.headers[client],
                               json={"message": message, "consent": True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def book(self, time, first=False):
        self.chat("رزرو کوتاهی برای فردا")
        preview = self.chat(time)
        if first:
            self.chat("مشتری آزمایشی")
            preview = self.chat("۰۹۰۰۰۰۰۰۰۰۲")
        self.assertIn("تایید نهایی", preview["answer"])
        result = self.chat("تایید نهایی")
        self.assertEqual(result["actions"][0]["type"], "appointment_created")
        return result["actions"][0]["id"]

    def test_browser_can_cancel_earlier_booking_only_in_its_own_session(self):
        earlier = self.book("۱۴:۰۰", first=True)
        later = self.book("۱۶:۰۰")
        self.assertNotEqual(earlier, later)
        answer = self.chat("نوبت‌های من")["answer"]
        for hour in ("۱۴:۰۰", "۱۶:۰۰"):
            self.assertIn(hour, answer)
        request = f"لغو نوبت کد {earlier}"
        self.assertNotIn("۱۴:۰۰", self.chat(request, self.other)["answer"])
        self.assertEqual(self.chat("تایید لغو", self.other)["actions"], [])
        self.assertEqual(self.other.get("/demo/api/appointments").json(), [])
        other_session = self.tenant.web_assistant.respond(request, "separate-browser")
        self.assertNotIn("۱۴:۰۰", other_session["answer"])
        self.assertIn("۱۴:۰۰", self.chat(request)["answer"])
        approved = self.chat("تایید لغو")
        self.assertEqual(approved["actions"], [{"type": "appointment_cancelled", "id": earlier}])
        self.assertEqual(self.tenant.store.get_appointment(earlier)["status"], "cancelled")
        self.assertEqual(self.tenant.store.get_appointment(later)["status"], "confirmed")

    def test_web_cannot_claim_telegram_contact_and_telegram_cannot_cancel_web_booking(self):
        self.chat("سلام")
        assistant = self.tenant.web_assistant

        def telegram(message):
            return assistant.respond(message, "demo-customer", telegram_id=101, channel="telegram")

        for message in ("رزرو کوتاهی برای فردا", "۱۲:۰۰", "مشتری تلگرام", "۰۹۰۰۰۰۰۰۰۰۱"):
            telegram(message)
        telegram_id = telegram("تایید نهایی")["actions"][0]["id"]
        self.assertNotIn("۱۲:۰۰", self.chat(f"لغو نوبت کد {telegram_id}")["answer"])
        for message in ("رزرو کوتاهی برای فردا", "۱۴:۰۰", "مشتری مرورگر", "۰۹۰۰۰۰۰۰۰۰۱"):
            self.chat(message)
        self.assertEqual(self.chat("تایید نهایی")["actions"], [])
        self.assertEqual(self.tenant.store.get_customer_by_telegram(101)["name"], "مشتری تلگرام")
        self.assertIn("تایید نهایی ۲", self.chat("۰۹۰۰۰۰۰۰۰۰۲")["answer"])
        browser_id = self.chat("تایید نهایی ۲")["actions"][0]["id"]
        self.assertNotIn("۱۴:۰۰", telegram(f"لغو نوبت کد {browser_id}")["answer"])
        self.assertIn("۱۲:۰۰", telegram(f"لغو نوبت کد {telegram_id}")["answer"])
        self.assertEqual(telegram("تایید لغو")["actions"], [{"type": "appointment_cancelled", "id": telegram_id}])
        self.assertEqual(self.tenant.store.get_appointment(browser_id)["status"], "confirmed")

    def test_duplicate_phone_cannot_rewrite_contact_or_transfer_permissions(self):
        original = self.book("۱۴:۰۰", first=True)
        assistant = self.tenant.web_assistant
        store = self.tenant.store
        customer_id = store.get_appointment(original)["customer_id"]
        before = store.get_customer(customer_id)
        for message in ("رزرو کوتاهی برای فردا", "۱۵:۰۰", "نام دیگری", "۰۹۰۰۰۰۰۰۰۰۲", "تایید نهایی"):
            denied = assistant.respond(message, "other-browser")
        self.assertEqual(denied["actions"], [])
        self.assertEqual(store.get_customer(customer_id), before)
        self.assertEqual(len(store.list_appointments()), 1)
        for message in ("رزرو کوتاهی برای فردا", "۱۶:۰۰", "مشتری آزمایشی", "۰۹۰۰۰۰۰۰۰۰۲", "تایید نهایی"):
            confirmed = assistant.respond(message, "new-browser")
        second = confirmed["actions"][0]["id"]
        self.assertEqual(store.get_appointment(second)["customer_id"], customer_id)
        self.assertEqual(store.get_customer(customer_id), before)
        self.assertNotIn("۱۴:۰۰", assistant.respond("نوبت‌های من", "new-browser")["answer"])
        self.assertNotIn("۱۶:۰۰", self.chat("نوبت‌های من")["answer"])
        self.assertNotIn("تایید لغو", self.chat(f"لغو نوبت کد {second}")["answer"])
