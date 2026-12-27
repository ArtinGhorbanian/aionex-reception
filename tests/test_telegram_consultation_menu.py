from pathlib import Path
import tempfile
import time
import unittest

from salon.store import Store
from salon.telegram import TelegramRunner


class MenuAssistant:
    def __init__(self, store):
        self.store = store
        self.calls = []
        self.answer = "برای انتخاب خدمات سالن راهنمایی‌تان می‌کنم."

    def respond(self, text, session_id, **kwargs):
        self.calls.append((text, session_id, kwargs))
        return {"answer": self.answer}


class TelegramConsultationMenuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "salon.db")
        self.assistant = MenuAssistant(self.store)
        self.runner = TelegramRunner(self.assistant, {"offline": True})
        self.runner._min_user_interval = 0
        self.sent = []

        async def capture_call(method, **payload):
            self.assertEqual(method, "sendMessage")
            self.sent.append(payload)
            return True

        # No provider client is created: every delivery is captured in memory.
        self.runner._call = capture_call

    async def asyncTearDown(self):
        await self.runner.stop()
        self.temp.cleanup()

    def update(self, text=None):
        message = {"date": int(time.time()), "chat": {"id": 741, "type": "private"},
                   "from": {"id": 741}}
        if text is not None:
            message["text"] = text
        return {"update_id": 1, "message": message}

    def assert_persistent_menu(self, payload):
        markup = payload["reply_markup"]
        self.assertEqual(markup["keyboard"], [
            ["خدمات", "رزرو"], ["نوبت‌های من", "انصراف"], ["راهنمایی و مشاوره", "پشتیبانی"],
        ])
        self.assertTrue(markup["resize_keyboard"])
        self.assertTrue(markup["is_persistent"])
        self.assertFalse(markup.get("one_time_keyboard", False))

    async def test_consultation_button_reaches_customer_assistant_and_keeps_menu(self):
        await self.runner._handle_update(self.update("راهنمایی و مشاوره"), "consultation-menu", {})
        self.assertEqual(self.assistant.calls, [
            ("راهنمایی و مشاوره", "telegram:741", {"role": "customer", "telegram_id": 741}),
        ])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["chat_id"], 741)
        self.assert_persistent_menu(self.sent[0])

    async def test_every_part_of_long_answer_keeps_all_six_menu_actions(self):
        self.assistant.answer = "راهنمایی سالن. " * 620
        await self.runner._handle_update(self.update("خدمات"), "long-menu", {})
        self.assertGreater(len(self.sent), 1)
        self.assertEqual("".join(payload["text"] for payload in self.sent), self.assistant.answer)
        for payload in self.sent:
            self.assert_persistent_menu(payload)

    async def test_input_guidance_and_cached_retry_keep_consultation_available(self):
        await self.runner._handle_update(self.update(), "non-text-menu", {})
        await self.runner._handle_update(self.update("الف" * 8001), "oversize-menu", {})
        await self.runner._handle_update(self.update("رزرو"), "cached-menu", {
            "answer": "پاسخ ذخیره‌شده", "done": False, "next_part": 0,
        })
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(len(self.sent), 3)
        for payload in self.sent:
            self.assert_persistent_menu(payload)


if __name__ == "__main__":
    unittest.main()
