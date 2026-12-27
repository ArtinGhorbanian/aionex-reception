"""Offline concurrency and ownership checks for the shared receptionist."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from salon.assistant import Assistant
from salon.consultation import MODEL
from salon.knowledge import KnowledgeBase
from salon.store import Store


class FakeModel:
    def __init__(self, on_request=None):
        self.on_request = on_request
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.on_request:
            self.on_request(kwargs)
        payload = {"topic_id": "choosing_hair_color"}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))])


class MultiuserAssistantTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "salon.db")
        self.store.now = lambda: datetime(2026, 9, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        self.store.update_settings({"business_hours_confirmed": True})
        self.store.upsert_service({"id": "haircut", "name": "کوتاهی و براشینگ", "duration_minutes": 60, "price_toman": 400000})
        self.knowledge = KnowledgeBase(Path(self.temp.name) / "knowledge.db")
        self.assistant = Assistant(self.store, self.knowledge, {})

    def tearDown(self):
        self.temp.cleanup()

    def ask(self, text, user_id=101):
        # Deliberately reuse the untrusted UI/session label for all customers.
        return self.assistant.respond(text, "same-label", telegram_id=user_id)

    def prepare_booking(self, user_id, name, phone, hour="۱۰:۰۰"):
        self.assertIn("زمان", self.ask("رزرو کوتاهی برای فردا", user_id)["answer"])
        self.assertIn("نام", self.ask(hour, user_id)["answer"])
        self.assertIn("شماره", self.ask(name, user_id)["answer"])
        self.assertIn("تایید نهایی", self.ask(phone, user_id)["answer"])

    def test_slow_customer_model_does_not_block_another_customer_or_manager(self):
        entered, release = threading.Event(), threading.Event()

        def slow_request(request):
            entered.set()
            if not release.wait(10):
                raise AssertionError("test did not release the slow request")

        self.assistant.config = {"openai_api_key": "offline-test-only", "chat_model": "fake-model"}
        self.assistant._client = FakeModel(slow_request)
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.ask, "برای رنگ مو کمک می‌خواهم", 101)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(self.ask, "خدمات", 202)
                manager = pool.submit(self.assistant.respond, "امروز چند مشتری داشتیم؟", "telegram:101", role="manager")
                self.assertIn("کوتاهی", second.result(timeout=4)["answer"])
                self.assertEqual(manager.result(timeout=4)["role"], "manager")
                self.assertFalse(first.done())
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["model_status"], "connected")
        self.assertEqual(self.assistant._client.calls[0]["model"], MODEL)

    def test_same_customer_turns_are_serialized_and_history_stays_in_order(self):
        first_entered, release_first, second_entered = threading.Event(), threading.Event(), threading.Event()
        second_submitted = threading.Event()
        original = self.assistant._customer

        def customer(text, *args):
            if text == "سلام":
                first_entered.set()
                if not release_first.wait(10):
                    raise AssertionError("first request was not released")
            else:
                second_entered.set()
            return original(text, *args)

        def second_turn():
            second_submitted.set()
            return self.ask("خدمات", 101)

        with patch.object(self.assistant, "_customer", side_effect=customer), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.ask, "سلام", 101)
            try:
                self.assertTrue(first_entered.wait(5))
                second = pool.submit(second_turn)
                self.assertTrue(second_submitted.wait(2))
                self.assertFalse(second_entered.wait(0.2))
                self.assertFalse(second.done())
            finally:
                release_first.set()
            first.result(timeout=5)
            second.result(timeout=5)
        history = self.store.get_messages("customer:telegram:101")
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "user", "assistant"])
        self.assertEqual([m["content"] for m in history if m["role"] == "user"], ["سلام", "خدمات"])

    def test_parallel_histories_and_reservations_belong_to_their_telegram_user(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.prepare_booking, 101, "مریم رضایی", "09123456789", "۱۰:۰۰")
            second = pool.submit(self.prepare_booking, 202, "سارا احمدی", "09351234567", "۱۲:۰۰")
            first.result(timeout=10)
            second.result(timeout=10)
            a = pool.submit(self.ask, "تایید نهایی", 101)
            b = pool.submit(self.ask, "تایید نهایی", 202)
            a_id = a.result(timeout=10)["actions"][0]["id"]
            b_id = b.result(timeout=10)["actions"][0]["id"]
        self.assertEqual(self.store.get_appointment(a_id)["telegram_id"], "101")
        self.assertEqual(self.store.get_appointment(b_id)["telegram_id"], "202")
        for user_id, own_name, other_name in ((101, "مریم رضایی", "سارا احمدی"), (202, "سارا احمدی", "مریم رضایی")):
            history = json.dumps(self.store.get_messages(f"customer:telegram:{user_id}"), ensure_ascii=False)
            self.assertIn(own_name, history)
            self.assertNotIn(other_name, history)
            self.assertNotIn("booking", self.store.get_session(f"customer:telegram:{user_id}"))
        self.assertNotEqual(a_id, b_id)

    def test_customer_cannot_read_or_cancel_someone_elses_booking(self):
        owner = self.store.upsert_customer("مریم رضایی", phone="09123456789", telegram_id=101)
        own_row = self.store.create_appointment(owner["id"], "haircut", "2026-09-17T10:00:00+03:30")
        other = self.store.upsert_customer("سارا احمدی", phone="09351234567", telegram_id=202)
        other_row = self.store.create_appointment(other["id"], "haircut", "2026-09-17T12:00:00+03:30")
        own_listing = self.ask("نوبت‌های من", 202)
        self.assertIn("۱۲:۰۰", own_listing["answer"])
        self.assertNotIn("۱۰:۰۰", own_listing["answer"])
        denied = self.ask(f"لغو نوبت {own_row['id']}", 202)
        self.assertEqual(denied["actions"], [])
        self.ask("تایید لغو", 202)
        self.assertEqual(self.store.get_appointment(own_row["id"])["status"], "confirmed")
        self.assertEqual(self.store.get_appointment(other_row["id"])["status"], "confirmed")

    def test_simultaneous_confirmation_of_same_slot_has_only_one_winner(self):
        self.prepare_booking(101, "مریم رضایی", "09123456789")
        self.prepare_booking(202, "سارا احمدی", "09351234567")
        # Both requests arrive at the boundary before BEGIN IMMEDIATE serializes writes.
        at_booking = threading.Barrier(2)
        original_sync = self.assistant._sync_before_confirmation

        def competing_sync():
            ready = original_sync()
            at_booking.wait(timeout=5)
            return ready

        with patch.object(self.assistant, "_sync_before_confirmation", side_effect=competing_sync), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.ask, "تایید نهایی", user_id) for user_id in (101, 202)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(sum(bool(result["actions"]) for result in results), 1)
        self.assertEqual(len(self.store.list_appointments()), 1)
        self.assertEqual(len(self.store.list_customers()), 1)
        self.assertTrue(any("قابل ثبت نیست" in result["answer"] for result in results))

    def test_duplicate_concurrent_confirmation_for_same_customer_is_idempotent(self):
        self.prepare_booking(101, "مریم رضایی", "09123456789")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.ask("تایید نهایی", 101), range(2)))
        self.assertEqual(sum(bool(result["actions"]) for result in results), 1)
        self.assertEqual(len(self.store.list_appointments()), 1)

    def test_lazy_model_client_initialized_once_and_requests_run_in_parallel(self):
        both_generating = threading.Barrier(2)
        fake = FakeModel(lambda request: both_generating.wait(timeout=5))
        self.assistant.config = {"openai_api_key": "offline-test-only", "chat_model": "expensive-fake-model", "fine_tuned_model": "ft:expensive-fake-model"}
        with patch("openai.OpenAI", return_value=fake) as constructor, ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self.ask, "برای رنگ مو کمک می‌خواهم", 101)
            b = pool.submit(self.ask, "برای آرایش مو کمک می‌خواهم", 202)
            self.assertEqual(a.result(timeout=10)["model_status"], "connected")
            self.assertEqual(b.result(timeout=10)["model_status"], "connected")
            self.assertEqual(constructor.call_count, 1)
        self.assertEqual(len(fake.calls), 2)
        for request in fake.calls:
            self.assertEqual(request["model"], MODEL)
            self.assertEqual(request["max_completion_tokens"], 80)
            self.assertFalse(request["store"])
            self.assertEqual(len(request["messages"]), 2)
            self.assertEqual(json.loads(request["messages"][1]["content"])["previous_topic"], None)

    def test_session_registry_releases_idle_entries_after_success_and_failure(self):
        self.assistant._max_session_lanes = 2
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda uid: self.ask("سلام", uid), range(100, 130)))
        self.assertEqual(len(self.assistant._session_lanes), 0)
        with patch.object(self.assistant, "_customer", side_effect=ValueError("offline test failure")):
            with self.assertRaises(ValueError):
                self.ask("سلام", 101)
        self.assertEqual(len(self.assistant._session_lanes), 0)
        self.assertIn("سلام", self.ask("سلام", 101)["answer"])


if __name__ == "__main__":
    unittest.main()
