"""New offline regressions for realistic public-demo conversations and delivery."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from public_demo.ai import DemoAssistant, ModelGateway
from public_demo.budget import Budget
from public_demo.telegram import TelegramGateway
from salon.knowledge import KnowledgeBase
from salon.store import Store
from tests.test_demo_telegram import FakeRegistry, FakeTelegram, update


class Provider:
    def __init__(self):
        self.chat = SimpleNamespace(completions=self)
        self.calls = []
        self.answer = "برای انتخاب رنگ مو، نتیجه طبیعی را ترجیح می‌دهید یا تغییر بیشتر؟"
        self.sources = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = {"answer": self.answer, "source_ids": self.sources}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))])


class DebugDialogueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        folder = Path(self.temp.name)
        self.store = Store(folder / "salon.sqlite3")
        self.store.now = lambda: datetime(2026, 9, 21, 8, tzinfo=ZoneInfo("Asia/Tehran"))
        self.store.update_settings({"business_hours_confirmed": True})
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی و براشینگ", "duration_minutes": 60, "price_toman": 400000})
        self.knowledge = KnowledgeBase(folder / "knowledge.sqlite3")
        self.provider = Provider()
        self.budget = Budget(folder / "budget.sqlite3")
        self.assistant = DemoAssistant(self.store, self.knowledge, {}, tenant_id="test-tenant", gateway=ModelGateway(self.budget, client=self.provider))

    def tearDown(self):
        self.temp.cleanup()

    def test_formatted_factual_price_is_not_rejected(self):
        self.provider.answer = "قیمت ثبت‌شدهٔ کوتاهی و براشینگ ۴۰۰٬۰۰۰ تومان است."
        self.provider.sources = ["service:haircut"]
        result = self.assistant.respond("برای انتخاب رنگ مو کمک میخواهم", "customer")
        self.assertEqual(result["model_status"], "connected")

    def test_business_policy_after_consultation_reads_uploaded_evidence(self):
        self.knowledge.import_text("قوانین سالن.txt", "قانون لغو نوبت در سالن: لغو نوبت تا ۲۴ ساعت قبل بدون جریمه است.")
        self.assistant.respond("برای مراقبت روزمره از موهای خشک چه پیشنهادی دارید؟", "customer")
        count = len(self.provider.calls)
        result = self.assistant.respond("چطور لغو نوبت سالن بدون جریمه است؟", "customer")
        self.assertIn("بدون جریمه", result["answer"])
        self.assertEqual(len(self.provider.calls), count)

    def test_numbers_embedded_in_document_ids_do_not_validate_made_up_claims(self):
        self.knowledge.search = lambda *a, **kw: [{"id": "123456789:1", "name": "راهنمای سالن", "text": "برای انتخاب رنگ مو درباره نتیجه مطلوب خود توضیح دهید.", "coverage": 0}]
        self.provider.answer = "سالن برای هر مشتری ۱۲۳۴۵۶۷۸۹ تومان تخفیف می‌دهد."
        self.provider.sources = ["123456789:1"]
        result = self.assistant.respond("برای انتخاب رنگ مو کمک میخواهم", "customer")
        self.assertEqual(result["model_status"], "invalid_response")

    def test_customer_can_cancel_using_advertised_code_word(self):
        for text in ["رزرو کوتاهی برای فردا", "۱۰:۰۰", "مریم رضایی", "۰۹۱۲۳۴۵۶۷۸۹", "تایید نهایی"]:
            result = self.assistant.respond(text, "customer", telegram_id=42)
        appointment_id = result["actions"][0]["id"]
        result = self.assistant.respond(f"لغو نوبت کد {appointment_id}", "customer", telegram_id=42)
        self.assertIn("تایید لغو", result["answer"])
        result = self.assistant.respond("تایید لغو", "customer", telegram_id=42)
        self.assertEqual(result["actions"][0]["type"], "appointment_cancelled")
        self.assertEqual(self.provider.calls, [])

    def test_unpaired_web_customer_only_owns_their_server_recorded_booking(self):
        for text in ["رزرو کوتاهی برای فردا", "۱۰:۰۰", "مریم رضایی", "۰۹۱۲۳۴۵۶۷۸۹", "تایید نهایی"]:
            result = self.assistant.respond(text, "browser-one")
        appointment_id = result["actions"][0]["id"]
        foreign = self.assistant.respond(f"لغو نوبت کد {appointment_id}", "browser-two")
        self.assertNotIn("تایید لغو", foreign["answer"])
        own = self.assistant.respond("نوبت های من", "browser-one")
        self.assertIn("کوتاهی", own["answer"])
        self.assertNotIn("کوتاهی", self.assistant.respond("نوبت های من", "browser-two")["answer"])
        own = self.assistant.respond(f"لغو نوبت کد {appointment_id}", "browser-one")
        self.assertIn("تایید لغو", own["answer"])
        self.assertEqual(self.assistant.respond("تایید لغو", "browser-one")["actions"][0]["type"], "appointment_cancelled")
        self.assertEqual(self.provider.calls, [])

    def test_same_phone_does_not_merge_web_conversation_booking_permissions(self):
        ids = []
        for session, hour in [("browser-one", "۱۰:۰۰"), ("browser-two", "۱۲:۰۰")]:
            for text in ["رزرو کوتاهی برای فردا", hour, "مریم رضایی", "۰۹۱۲۳۴۵۶۷۸۹", "تایید نهایی"]:
                result = self.assistant.respond(text, session)
            ids.append(result["actions"][0]["id"])
        self.assertEqual(len(self.store.list_customers()), 1)
        listing = self.assistant.respond("نوبت های من", "browser-two")["answer"]
        self.assertNotIn("۱۰:۰۰", listing)
        self.assertIn("۱۲:۰۰", listing)
        result = self.assistant.respond(f"لغو نوبت کد {ids[0]}", "browser-two")
        self.assertNotIn("تایید لغو", result["answer"])
        # A second own booking remains visible/cancellable, not only the latest.
        for text in ["رزرو کوتاهی برای فردا", "۱۴:۰۰", "تایید نهایی"]:
            result = self.assistant.respond(text, "browser-one")
        self.assertEqual(result["actions"][0]["type"], "appointment_created")
        listing = self.assistant.respond("نوبت های من", "browser-one")["answer"]
        self.assertIn("۱۰:۰۰", listing)
        self.assertIn("۱۴:۰۰", listing)
        self.assertNotIn("۱۲:۰۰", listing)
        self.assertIn("تایید لغو", self.assistant.respond(f"لغو نوبت کد {ids[0]}", "browser-one")["answer"])
        self.assertEqual(self.assistant.respond("تایید لغو", "browser-one")["actions"][0]["type"], "appointment_cancelled")


class DebugDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = FakeRegistry()
        self.api = FakeTelegram()
        self.gateway = TelegramGateway(self.registry, "", Path(self.temp.name) / "telegram.sqlite3", api=self.api)
        await self.gateway.start(consent=True)
        self.registry.links[10] = self.registry.first

    async def asyncTearDown(self):
        await self.gateway.stop()
        self.temp.cleanup()

    async def test_no_private_reply_after_consent_revoked_during_generation(self):
        def respond(*args, **kwargs):
            self.registry.links.pop(10, None)
            self.registry.first.store = SimpleNamespace(get_session=lambda key: {"accepted": False})
            return {"answer": "PRIVATE_PREVIOUS_WORKSPACE_REPLY"}
        self.registry.first.assistant.respond = respond
        await self.gateway.enqueue(update(1, 10, "سلام"))
        await asyncio.wait_for(self.gateway._queue.join(), 2)
        sent = [params["text"] for method, params in self.api.calls if method == "sendMessage"]
        self.assertNotIn("PRIVATE_PREVIOUS_WORKSPACE_REPLY", sent)

    async def test_owned_transport_is_recreated_after_stop_and_start(self):
        class ClosingTelegram(FakeTelegram):
            closed = False

            async def call(self, method, params):
                if self.closed:
                    raise RuntimeError("client closed")
                return await super().call(method, params)

            async def close(self):
                self.closed = True

        await self.gateway.stop()
        clients = []

        def make_client(token):
            client = ClosingTelegram()
            clients.append(client)
            return client

        self.gateway = TelegramGateway(self.registry, "test-only-token", Path(self.temp.name) / "restart.sqlite3")
        with patch("public_demo.telegram.TelegramAPI", side_effect=make_client):
            self.assertTrue((await self.gateway.start(consent=True))["running"])
            await self.gateway.stop()
            self.assertTrue((await self.gateway.start(consent=True))["running"])
            self.assertEqual(len(clients), 2)
        self.assertTrue(clients[0].closed)

    async def test_no_private_reply_after_relink_during_generation(self):
        def respond(*args, **kwargs):
            self.registry.links[10] = self.registry.second
            return {"answer": "PRIVATE_PREVIOUS_WORKSPACE_REPLY"}
        self.registry.first.assistant.respond = respond
        await self.gateway.enqueue(update(1, 10, "سلام"))
        await asyncio.wait_for(self.gateway._queue.join(), 2)
        sent = [params["text"] for method, params in self.api.calls if method == "sendMessage"]
        self.assertNotIn("PRIVATE_PREVIOUS_WORKSPACE_REPLY", sent)


if __name__ == "__main__":
    unittest.main()
