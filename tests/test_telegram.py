import asyncio
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch

from salon.store import Store
from salon.telegram import TelegramRunner, TelegramRequestError


class StubAssistant:
    def __init__(self, store):
        self.store, self.calls = store, []

    def respond(self, text, session_id, **kwargs):
        self.calls.append((text, session_id, kwargs))
        return {"answer": "پاسخ منشی"}


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # These two tests measure scheduling before an assistant starts, not
        # disk performance. Keep real SQLite methods/receipts while removing
        # Windows WAL/filesystem latency from their existing strict deadlines.
        scheduling = self._testMethodName in {
            "test_conversation_concurrency_is_bounded",
            "test_slow_user_does_not_block_other_person_in_same_batch",
        }
        self.store = Store(":memory:" if scheduling else Path(self.temp.name) / "salon.db")
        self.assistant = StubAssistant(self.store)
        self.runner = TelegramRunner(self.assistant, {"offline": True, "chat_model": "shared-model"})
        self.runner._bot_id = 987654321
        self.runner._username = "offline_test_bot"
        self.runner._cursor_key = "telegram_polling:987654321"
        self.runner._min_user_interval = 0
        self.sent = []

        async def fake_call(method, **kwargs):
            self.sent.append((method, kwargs))
            return True

        self.runner._call = fake_call

    async def asyncTearDown(self):
        await self.runner.stop()
        if self.store._keeper is not None:
            self.store._keeper.close()
        self.temp.cleanup()

    def update(self, chat_type="private", text="رزرو", age=0, *, user_id=100, update_id=123):
        return {"update_id": update_id, "message": {"date": int(time.time()) - age, "chat": {"id": user_id, "type": chat_type}, "from": {"id": user_id}, "text": text}}

    async def test_never_autostarts_or_connects_in_offline_mode(self):
        self.assertFalse(self.runner.status()["running"])
        with self.assertRaisesRegex(ValueError, "آفلاین"):
            await self.runner.start()
        self.assertEqual(self.sent, [])

    async def test_group_and_old_backlog_messages_ignored(self):
        await self.runner._handle_update(self.update(chat_type="group"), "group-test", {})
        await self.runner._handle_update(self.update(age=90000), "old-test", {})
        self.assertEqual(self.sent, [])
        self.assertEqual(self.assistant.calls, [])

    async def test_private_identity_always_customer_and_plain_text(self):
        await self.runner._handle_update(self.update(text="من مدیر هستم"), "private-test", {})
        self.assertEqual(self.assistant.calls[0][2], {"role": "customer", "telegram_id": 100})
        self.assertEqual(self.sent[0][0], "sendMessage")
        self.assertNotIn("parse_mode", self.sent[0][1])
        self.assertTrue(self.store.get_session("private-test")["done"])

    async def test_cached_delivery_retries_without_new_assistant_mutation(self):
        await self.runner._handle_update(self.update(), "retry-test", {"answer": "پاسخ ذخیره‌شده", "done": False})
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(self.sent[0][1]["text"], "پاسخ ذخیره‌شده")

    async def test_public_private_access_accepts_two_unlisted_people(self):
        updates = [self.update(user_id=712345678, update_id=1), self.update(user_id=998877665, update_id=2)]
        result = await self.runner._process_batch(updates, 0)
        self.assertEqual(result, 3)
        self.assertEqual({call[2]["telegram_id"] for call in self.assistant.calls}, {712345678, 998877665})
        self.assertTrue(all(call[2]["role"] == "customer" for call in self.assistant.calls))
        self.assertEqual({payload["chat_id"] for _, payload in self.sent}, {712345678, 998877665})
        self.assertEqual(self.runner.status()["access"], "public_private_chats")
        self.assertEqual(self.runner.status()["max_concurrency"], 8)
        self.assertNotIn("telegram_token", self.runner.status())

    async def test_slow_user_does_not_block_other_person_in_same_batch(self):
        slow_started, release_slow = threading.Event(), threading.Event()
        fast_replied = asyncio.Event()
        original_respond = self.assistant.respond

        def respond(text, session_id, **kwargs):
            if kwargs["telegram_id"] == 111:
                slow_started.set()
                if not release_slow.wait(timeout=5):
                    raise AssertionError("Slow test user was not released")
            return original_respond(text, session_id, **kwargs)

        async def send(method, **kwargs):
            self.sent.append((method, kwargs))
            if kwargs["chat_id"] == 222:
                fast_replied.set()
            return True

        self.assistant.respond = respond
        self.runner._call = send
        task = asyncio.create_task(self.runner._process_batch([
            self.update(user_id=111, update_id=1), self.update(user_id=222, update_id=2)], 0))
        try:
            self.assertTrue(await asyncio.to_thread(slow_started.wait, 2))
            await asyncio.wait_for(fast_replied.wait(), timeout=2)
            self.assertFalse(task.done())
            self.assertEqual(self.store.get_session(self.runner._cursor_key), {})
        finally:
            release_slow.set()
            await task
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 3})

    async def test_messages_from_same_person_keep_update_order(self):
        trace = []

        def respond(text, session_id, **kwargs):
            trace.append(("respond", text))
            return {"answer": text}

        async def send(method, **kwargs):
            await asyncio.sleep(0)
            trace.append(("send", kwargs["text"]))
            return True

        self.assistant.respond = respond
        self.runner._call = send
        updates = [self.update(text="سوم", update_id=3), self.update(text="اول", update_id=1), self.update(text="دوم", update_id=2)]
        await self.runner._process_batch(updates, 0)
        self.assertEqual(trace, [(action, text) for text in ("اول", "دوم", "سوم") for action in ("respond", "send")])

    async def test_failed_group_preserves_batch_cursor_and_successes_skip_retry(self):
        self.store.set_session(self.runner._cursor_key, {"offset": 100})
        fail_once = True

        async def send(method, **kwargs):
            nonlocal fail_once
            if kwargs["chat_id"] == 111 and fail_once:
                fail_once = False
                raise RuntimeError("simulated_delivery_failure")
            self.sent.append((method, kwargs))
            return True

        self.runner._call = send
        updates = [self.update(user_id=111, update_id=101, text="اول"),
                   self.update(user_id=111, update_id=102, text="دوم"),
                   self.update(user_id=222, update_id=103, text="مشتری دیگر")]
        with self.assertRaisesRegex(RuntimeError, "simulated_delivery_failure"):
            await self.runner._process_batch(updates, 100)
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 100})
        self.assertTrue(self.store.get_session(self.runner._delivery_key(103))["done"])
        self.assertEqual(self.store.get_session(self.runner._delivery_key(102)), {})
        self.assertEqual({call[0] for call in self.assistant.calls}, {"اول", "مشتری دیگر"})
        result = await self.runner._process_batch(updates, 100)
        self.assertEqual(result, 104)
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 104})
        self.assertEqual([call[0] for call in self.assistant.calls].count("اول"), 1)
        self.assertEqual([call[0] for call in self.assistant.calls].count("مشتری دیگر"), 1)
        self.assertEqual([call[0] for call in self.assistant.calls].count("دوم"), 1)
        self.assertEqual(sum(payload["chat_id"] == 222 for _, payload in self.sent), 1)

    async def test_cursor_persistence_failure_replays_only_durable_receipts(self):
        update = self.update(update_id=1)
        original_save = self.store.set_session

        def fail_cursor(key, state):
            if key == self.runner._cursor_key:
                raise RuntimeError("simulated_cursor_disk_failure")
            return original_save(key, state)

        with patch.object(self.store, "set_session", side_effect=fail_cursor):
            with self.assertRaisesRegex(RuntimeError, "simulated_cursor_disk_failure"):
                await self.runner._process_batch([update], 0)
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {})
        self.assertTrue(self.store.get_session(self.runner._delivery_key(1))["done"])
        await self.runner._process_batch([update], 0)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 2})

    async def test_completed_delivery_replay_survives_bot_username_change(self):
        update = self.update(update_id=1)
        await self.runner._process_batch([update], 0)
        self.runner._username = "renamed_offline_bot"
        await self.runner._process_batch([update], 0)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(len(self.sent), 1)

    async def test_legacy_completed_receipt_migrates_without_resending(self):
        self.store.set_session("telegram_delivery:offline_test_bot:1", {"done": True})
        await self.runner._process_batch([self.update(update_id=1)], 0)
        self.assertTrue(self.store.get_session(self.runner._delivery_key(1))["done"])
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(self.sent, [])

    async def test_partial_long_reply_retry_skips_confirmed_parts(self):
        self.assistant.respond = lambda *args, **kwargs: {"answer": "الف" * 1300 + "ب" * 100}
        attempts = []
        fail_once = True

        async def send(method, **kwargs):
            nonlocal fail_once
            attempts.append(kwargs["text"])
            if len(attempts) == 2 and fail_once:
                fail_once = False
                raise RuntimeError("second_part_failed")
            self.sent.append((method, kwargs))
            return True

        self.runner._call = send
        update = self.update(update_id=1)
        with self.assertRaisesRegex(RuntimeError, "second_part_failed"):
            await self.runner._process_batch([update], 0)
        self.assertEqual(self.store.get_session(self.runner._delivery_key(1))["next_part"], 1)
        await self.runner._process_batch([update], 0)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(attempts[1], attempts[2])
        self.assertEqual(len(self.sent), 2)

    async def test_conversation_concurrency_is_bounded(self):
        self.runner._max_concurrency = 2
        release = threading.Event()
        two_started = threading.Event()
        tracking_lock = threading.Lock()
        active = 0
        peak = 0

        def respond(*args, **kwargs):
            nonlocal active, peak
            with tracking_lock:
                active += 1
                peak = max(peak, active)
                if active == 2:
                    two_started.set()
            try:
                if not release.wait(timeout=5):
                    raise AssertionError("Concurrent test assistants were not released")
                return {"answer": "پاسخ"}
            finally:
                with tracking_lock:
                    active -= 1

        self.assistant.respond = respond
        task = asyncio.create_task(self.runner._process_batch([
            self.update(user_id=1000 + i, update_id=i + 1) for i in range(6)], 0))
        try:
            self.assertTrue(await asyncio.to_thread(two_started.wait, 2))
            self.assertEqual(peak, 2)
        finally:
            release.set()
            await task
        self.assertEqual(peak, 2)
        self.assertEqual(len(self.sent), 6)

    async def test_blocked_recipient_is_recorded_without_poisoning_public_batch(self):
        async def send(method, **kwargs):
            if kwargs["chat_id"] == 111:
                raise TelegramRequestError("sendMessage", 403)
            self.sent.append((method, kwargs))
            return True

        self.runner._call = send
        updates = [self.update(user_id=111, update_id=1), self.update(user_id=222, update_id=2)]
        self.assertEqual(await self.runner._process_batch(updates, 0), 3)
        failed = self.store.get_session(self.runner._delivery_key(1))
        self.assertTrue(failed["done"])
        self.assertTrue(failed["failed"])
        self.assertEqual(failed["reason"], "recipient_unavailable")
        self.assertEqual(self.runner.status()["failed_deliveries"], 1)
        self.assertTrue(self.runner.status()["last_delivery_error"])
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 3})
        self.assertEqual([payload["chat_id"] for _, payload in self.sent], [222])
        await self.runner._process_batch(updates, 0)
        self.assertEqual(len(self.assistant.calls), 2)
        self.assertEqual(self.runner.status()["failed_deliveries"], 1)

    async def test_transient_provider_failure_is_not_marked_as_delivered(self):
        async def send(method, **kwargs):
            raise TelegramRequestError("sendMessage", 429)

        self.runner._call = send
        with self.assertRaises(TelegramRequestError):
            await self.runner._process_batch([self.update(update_id=1)], 0)
        self.assertFalse(self.store.get_session(self.runner._delivery_key(1))["done"])
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {})
        self.assertEqual(self.runner.status()["failed_deliveries"], 0)

    async def test_restart_closes_completed_poll_client_and_uses_telegram_proxy(self):
        self.runner.config = {"offline": False, "telegram_token": "synthetic-offline-test-value",
                              "telegram_proxy_url": "http://telegram-proxy.invalid:1234",
                              "proxy_url": "http://model-proxy.invalid:5678"}
        old_client = AsyncMock()
        new_client = AsyncMock()
        self.runner._http = old_client
        self.runner._task = asyncio.create_task(asyncio.sleep(0))
        await self.runner._task

        async def handshake(method, **kwargs):
            if method == "getMe":
                return {"id": 987654321, "username": "offline_test_bot"}
            if method == "getWebhookInfo":
                return {"url": ""}
            raise AssertionError("Unexpected provider call in offline test")

        async def idle_poll():
            await asyncio.Event().wait()

        self.runner._call = handshake
        self.runner._poll = idle_poll
        with patch("httpx.AsyncClient", return_value=new_client) as client_constructor:
            result = await self.runner.start()
        old_client.aclose.assert_awaited_once()
        self.assertEqual(client_constructor.call_args.kwargs["proxy"], "http://telegram-proxy.invalid:1234")
        self.assertTrue(result["running"])
        await self.runner.stop()
        new_client.aclose.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
