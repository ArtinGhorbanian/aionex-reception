"""Offline live inbox, mode races and durable manager delivery receipts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch

import httpx

from salon.consultation import Consultation
from salon.live_chat_store import LiveChatStore
from salon.store import Store
from salon.telegram import TelegramRunner, TelegramRequestError


FALLBACK = "برای این سؤال، پاسخ دقیق و تأییدشده‌ای در راهنمای من نیست و نمی‌خواهم حدس بزنم."


class AssistantStub:
    def __init__(self, store, inbox):
        self.store, self.live_chat, self.calls = store, inbox, []
        self.answer = "پاسخ منشی"
        self.consultation = Consultation(store, lambda: None, {"offline": True})

    def respond(self, text, session_id, **kwargs):
        conversation = self.live_chat.get_by_chat(999, kwargs["telegram_id"])
        assert any(m["text"] == text and m["role"] == "customer"
                   for m in self.live_chat.recent_messages(conversation["id"])), "inbound must precede assistant"
        self.calls.append((text, session_id, kwargs))
        return {"answer": self.answer}


class TelegramHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "salon.db")
        self.inbox = LiveChatStore(self.store)
        self.assistant = AssistantStub(self.store, self.inbox)
        self.runner = TelegramRunner(self.assistant, {"offline": True, "telegram_token": "999:offline-test"})
        self.runner._bot_id = 999
        self.runner._cursor_key = "telegram_polling:999"
        self.runner._min_user_interval = 0
        self.runner._ensure_delivery_transport = AsyncMock(return_value=999)
        self.sent = []

        async def send(method, **payload):
            self.assertEqual(method, "sendMessage")
            self.sent.append(payload)
            return {"message_id": len(self.sent) + 1000}

        self.runner._call = send

    async def asyncTearDown(self):
        await self.runner.stop()
        self.temp.cleanup()

    def update(self, text="سلام", *, uid=101, update_id=1):
        return {"update_id": update_id, "message": {"message_id": update_id + 100,
                "date": int(time.time()), "chat": {"id": uid, "type": "private"},
                "from": {"id": uid, "first_name": "مشتری", "username": "test_customer"}, "text": text}}

    def known(self, uid=101, bot_id=999):
        return self.inbox.record_inbound(bot_id, uid, uid, "پیام قبلی", update_id=10000 + uid)["conversation"]

    async def process(self, text="سلام", *, uid=101, update_id=1):
        update = self.update(text, uid=uid, update_id=update_id)
        await self.runner._handle_update(update, self.runner._delivery_key(update_id), {})
        return self.inbox.get_by_chat(999, uid)

    async def test_inbound_precedes_assistant_and_bot_is_recorded_only_after_send(self):
        async def inspect_send(method, **payload):
            conversation = self.inbox.get_by_chat(999, payload["chat_id"])
            self.assertEqual([m["role"] for m in self.inbox.recent_messages(conversation["id"])], ["customer"])
            self.sent.append(payload)
            return {"message_id": 44}

        self.runner._call = inspect_send
        conversation = await self.process("خدمات")
        messages = self.inbox.recent_messages(conversation["id"])
        self.assertEqual([m["role"] for m in messages], ["customer", "bot"])
        self.assertEqual(messages[-1]["delivery_status"], "sent")
        self.assertEqual(messages[-1]["telegram_message_ids"], [44])
        await self.process("خدمات")
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.inbox.recent_messages(conversation["id"])), 2)

    async def test_manual_mode_persists_incoming_without_assistant_or_booking_mutation(self):
        conversation = self.known()
        self.inbox.set_mode(conversation["id"], "manual")
        state = {"booking": {"step": "confirm", "request_id": "kept"}}
        self.store.set_session("customer:telegram:101", state)
        await self.process("تایید نهایی")
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.get_session("customer:telegram:101"), state)
        self.assertEqual(self.inbox.recent_messages(conversation["id"])[-1]["text"], "تایید نهایی")
        self.assertEqual(self.assistant.consultation.budget.status()["used"], 0)

    async def test_alternate_update_id_reuses_original_delivery_without_second_assistant_turn(self):
        await self.process("رزرو", update_id=1)
        duplicate = self.update("رزرو", update_id=50)
        duplicate["message"]["message_id"] = 101
        await self.runner._process_batch([duplicate], 2)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.store.get_session(self.runner._delivery_key(50))["done"])
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 51})

    async def test_alternate_update_id_resumes_cached_original_response(self):
        self.runner._call = AsyncMock(side_effect=[TelegramRequestError("sendMessage", 429), {"message_id": 777}])
        with self.assertRaises(TelegramRequestError):
            await self.process("رزرو", update_id=1)
        duplicate = self.update("رزرو", update_id=50)
        duplicate["message"]["message_id"] = 101
        await self.runner._process_batch([duplicate], 2)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(self.runner._call.await_count, 2)
        original = self.inbox.get_outgoing("bot:999:1:part:0")
        self.assertEqual(original["delivery_status"], "sent")
        self.assertIsNone(self.inbox.get_outgoing("bot:999:50:part:0"))

    async def test_alternate_update_id_preserves_unknown_delivery_without_resending(self):
        self.runner._call = AsyncMock(side_effect=httpx.ReadTimeout("synthetic"))
        await self.process("رزرو", update_id=1)
        duplicate = self.update("رزرو", update_id=50)
        duplicate["message"]["message_id"] = 101
        await self.runner._process_batch([duplicate], 2)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(self.runner._call.await_count, 1)
        self.assertEqual(self.inbox.get_outgoing("bot:999:1:part:0")["delivery_status"], "unknown")

    async def test_permanent_bad_message_does_not_stall_other_customers_and_alerts_manager(self):
        async def send(method, **payload):
            if payload["chat_id"] == 101:
                raise TelegramRequestError("sendMessage", 400)
            self.sent.append(payload)
            return {"message_id": 777}

        self.runner._call = send
        updates = [self.update("رزرو", uid=101, update_id=1), self.update("خدمات", uid=202, update_id=2)]
        self.assertEqual(await self.runner._process_batch(updates, 0), 3)
        self.assertEqual(self.store.get_session(self.runner._cursor_key), {"offset": 3})
        failure = self.store.get_session(self.runner._delivery_key(1))
        self.assertTrue(failure["done"])
        self.assertEqual(failure["reason"], "telegram_invalid_message")
        conversation = self.inbox.get_by_chat(999, 101)
        self.assertTrue(conversation["needs_attention"])
        self.assertEqual(conversation["reason_code"], "delivery_failed")
        self.assertEqual([item["chat_id"] for item in self.sent], [202])
        await self.runner._process_batch(updates, 0)
        self.assertEqual(len(self.assistant.calls), 2)
        self.assertEqual(self.runner.status()["failed_deliveries"], 1)

    async def test_manual_mode_suppresses_cached_but_unsent_automatic_candidate(self):
        conversation = self.known()
        self.inbox.set_mode(conversation["id"], "manual")
        self.store.set_session(self.runner._delivery_key(1), {"done": False, "answer": "candidate", "next_part": 0})
        await self.process("سوال")
        self.assertEqual(self.sent, [])
        self.assertFalse(any(m["text"] == "candidate" for m in self.inbox.recent_messages(conversation["id"])))

    async def test_whitespace_update_is_logged_without_poisoning_batch(self):
        conversation = await self.process("   \n  ")
        self.assertEqual(self.inbox.recent_messages(conversation["id"])[0]["text"], "[پیام بدون متن]")
        self.assertEqual(self.assistant.calls, [])
        self.assertTrue(self.store.get_session(self.runner._delivery_key(1))["done"])

    async def test_support_latches_once_until_manager_resumes(self):
        conversation = await self.process("پشتیبانی")
        self.assertEqual(conversation["mode"], "manual")
        self.assertTrue(conversation["needs_attention"])
        self.assertEqual(conversation["reason_code"], "customer_requested_human")
        self.assertEqual(conversation["evidence"], "پشتیبانی")
        self.assertIn("تأخیر", self.sent[0]["text"])
        await self.process("/support", update_id=2)
        await self.process("رزرو", update_id=3)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.assistant.calls, [])
        await self.runner.set_chat_mode(conversation["id"], "auto", notify_customer=False)
        await self.process("خدمات", update_id=4)
        self.assertEqual(len(self.assistant.calls), 1)

    async def test_failed_handoff_notice_is_not_replayed_after_manager_resumes(self):
        self.runner._call = AsyncMock(side_effect=TelegramRequestError("sendMessage", 429))
        with self.assertRaises(TelegramRequestError):
            await self.process("/support")
        conversation = self.inbox.get_by_chat(999, 101)
        await self.runner.set_chat_mode(conversation["id"], "auto", notify_customer=False)
        await self.process("/support")
        self.assertEqual(self.runner._call.await_count, 1)
        self.assertEqual(self.inbox.get_by_chat(999, 101)["mode"], "auto")
        self.assertEqual(self.assistant.calls, [])

    async def test_definite_rejection_can_retry_one_handoff_notice_while_manual(self):
        self.runner._call = AsyncMock(side_effect=[TelegramRequestError("sendMessage", 429), {"message_id": 777}])
        with self.assertRaises(TelegramRequestError):
            await self.process("/support")
        conversation = await self.process("/support")
        self.assertEqual(self.runner._call.await_count, 2)
        self.assertEqual(conversation["mode"], "manual")
        self.assertEqual(self.assistant.calls, [])
        outgoing = [m for m in self.inbox.recent_messages(conversation["id"]) if m["role"] == "bot"]
        self.assertEqual(len(outgoing), 1)
        self.assertEqual(outgoing[0]["delivery_status"], "sent")

    async def test_two_actual_fallbacks_handoff_and_resume_does_not_reuse_old_evidence(self):
        self.assistant.answer = FALLBACK
        await self.process("یک سوال")
        conversation = await self.process("سوال دیگر", update_id=2)
        self.assertEqual(conversation["mode"], "manual")
        self.assertEqual(conversation["reason_code"], "repeated_fallback")
        self.assertEqual(len(self.sent), 3)
        self.assertEqual([m["role"] for m in self.inbox.recent_messages(conversation["id"])].count("bot"), 3)
        await self.runner.set_chat_mode(conversation["id"], "auto", notify_customer=False)
        self.assistant.answer = "پاسخ مشخص"
        conversation = await self.process("سوال تازه", update_id=3)
        self.assertEqual(conversation["mode"], "auto")
        self.assertEqual(len(self.assistant.calls), 3)

    async def test_urgent_local_guidance_precedes_handoff_without_assistant(self):
        conversation = await self.process("بعد رنگ نفسم بالا نمیاد")
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(conversation["mode"], "manual")
        self.assertEqual(conversation["priority"], "high")
        self.assertEqual(conversation["reason_code"], "urgent_service_concern")
        self.assertLess(self.sent[0]["text"].index("اورژانس"), self.sent[0]["text"].index("پشتیبانی"))

    async def test_mode_waits_active_turn_then_suppresses_next_queued_customer(self):
        self.known()
        began, release = threading.Event(), threading.Event()
        original = self.assistant.respond

        def slow(*args, **kwargs):
            began.set()
            if not release.wait(5):
                raise AssertionError("test release missing")
            return original(*args, **kwargs)

        self.assistant.respond = slow
        first = asyncio.create_task(self.process("اول"))
        self.assertTrue(await asyncio.to_thread(began.wait, 2))
        conversation = self.inbox.get_by_chat(999, 101)
        mode = asyncio.create_task(self.runner.set_chat_mode(conversation["id"], "manual", notify_customer=False))
        try:
            for _ in range(100):
                if self.runner._chat_lanes[101]["users"] >= 2:
                    break
                await asyncio.sleep(.01)
            self.assertFalse(mode.done())
            second = asyncio.create_task(self.process("دوم", update_id=2))
        finally:
            release.set()
        await asyncio.gather(first, mode, second)
        self.assertEqual([c[0] for c in self.assistant.calls], ["اول"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.inbox.get_by_chat(999, 101)["mode"], "manual")
        self.assertEqual(self.runner._chat_lanes, {})

    async def test_manager_send_works_in_auto_mode_and_is_durably_idempotent(self):
        conversation = self.known()
        result = await self.runner.send_manager_message(conversation["id"], "سلام از طرف مدیر", "req-1")
        duplicate = await self.runner.send_manager_message(conversation["id"], "سلام از طرف مدیر", "req-1")
        self.assertEqual(result["id"], duplicate["id"])
        self.assertEqual(result["request_id"], "req-1")
        self.assertEqual(result["delivery_status"], "sent")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.inbox.get_conversation(conversation["id"])["mode"], "auto")
        self.assertEqual(self.sent[0]["chat_id"], 101)
        # Recovery after a process/client restart does not require a live API.
        replacement = TelegramRunner(self.assistant, {"offline": True})
        replacement._ensure_delivery_transport = AsyncMock(side_effect=AssertionError("no repeated delivery"))
        self.assertEqual((await replacement.send_manager_message(conversation["id"], "سلام از طرف مدیر", "req-1"))["id"], result["id"])

    async def test_ambiguous_manager_timeout_is_unknown_and_never_retried(self):
        conversation = self.known()
        self.runner._call = AsyncMock(side_effect=httpx.ReadTimeout("synthetic"))
        first = await self.runner.send_manager_message(conversation["id"], "پیگیری می‌کنم", "timeout-1")
        second = await self.runner.send_manager_message(conversation["id"], "پیگیری می‌کنم", "timeout-1")
        self.assertEqual(first["delivery_status"], "unknown")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(self.runner._call.await_count, 1)
        self.assertEqual(first["error_code"], "telegram_delivery_unknown")

    async def test_known_rejection_is_actionable_and_same_request_does_not_repeat(self):
        conversation = self.known()
        self.runner._call = AsyncMock(side_effect=TelegramRequestError("sendMessage", 403))
        first = await self.runner.send_manager_message(conversation["id"], "پاسخ مدیر", "blocked-1")
        await self.runner.send_manager_message(conversation["id"], "پاسخ مدیر", "blocked-1")
        self.assertEqual(first["delivery_status"], "failed")
        self.assertEqual(first["error_code"], "recipient_unavailable")
        self.assertEqual(self.runner._call.await_count, 1)

    async def test_interrupted_pending_manager_request_never_resends(self):
        conversation = self.known()
        pending = self.inbox.reserve_outgoing(conversation["id"], "pending-1", "پیام مدیر")["message"]
        result = await self.runner.send_manager_message(conversation["id"], "پیام مدیر", "pending-1")
        self.assertEqual(result["id"], pending["id"])
        self.assertEqual(result["delivery_status"], "unknown")
        self.assertEqual(result["error_code"], "telegram_interrupted_delivery")
        self.assertEqual(self.sent, [])

    async def test_delivery_status_check_recovers_stale_pending_without_network(self):
        conversation = self.known()
        pending = self.inbox.reserve_outgoing(conversation["id"], "stale-status", "پیام مدیر")["message"]
        result = await self.runner.check_manager_delivery(conversation["id"], "stale-status")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["message"]["id"], pending["id"])
        self.assertEqual(result["message"]["error_code"], "telegram_interrupted_delivery")
        self.runner._ensure_delivery_transport.assert_not_awaited()
        self.assertEqual(self.sent, [])

    async def test_missing_delivery_status_never_reserves_or_sends(self):
        conversation = self.known()
        before = self.inbox.recent_messages(conversation["id"])
        result = await self.runner.check_manager_delivery(conversation["id"], "missing-status")
        self.assertEqual(result, {"message": None, "status": "not_started"})
        self.assertEqual(self.inbox.recent_messages(conversation["id"]), before)
        self.runner._ensure_delivery_transport.assert_not_awaited()
        self.assertEqual(self.sent, [])

    async def test_delivery_status_rejects_other_conversation_and_bot_request(self):
        first, other = self.known(), self.known(202)
        self.inbox.reserve_outgoing(other["id"], "other-status", "پیام مدیر")
        self.inbox.reserve_outgoing(first["id"], "bot-status", "پیام بات", role="bot")
        for request_id in ("other-status", "bot-status"):
            with self.subTest(request_id=request_id), self.assertRaises(ValueError):
                await self.runner.check_manager_delivery(first["id"], request_id)
            self.assertEqual(self.inbox.get_outgoing(request_id)["delivery_status"], "pending")
        self.runner._ensure_delivery_transport.assert_not_awaited()
        self.assertEqual(self.sent, [])

    async def test_delivery_status_waits_active_send_and_returns_actual_outcome(self):
        conversation = self.known()
        began, release = asyncio.Event(), asyncio.Event()

        async def send(method, **payload):
            began.set()
            await release.wait()
            self.sent.append(payload)
            return {"message_id": 999}

        self.runner._call = send
        sending = asyncio.create_task(self.runner.send_manager_message(conversation["id"], "پیام مدیر", "active-status"))
        await asyncio.wait_for(began.wait(), 3)
        checking = asyncio.create_task(self.runner.check_manager_delivery(conversation["id"], "active-status"))
        await asyncio.sleep(.03)
        self.assertFalse(checking.done())
        release.set()
        sent, checked = await asyncio.gather(sending, checking)
        self.assertEqual(checked["status"], "sent")
        self.assertEqual(checked["message"]["id"], sent["id"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.runner._ensure_delivery_transport.await_count, 1)

    async def test_malformed_provider_success_is_unknown_without_fabricated_delivery(self):
        conversation = self.known()
        self.runner._call = AsyncMock(return_value={})
        result = await self.runner.send_manager_message(conversation["id"], "پیام مدیر", "malformed-1")
        self.assertEqual(result["delivery_status"], "unknown")
        self.assertEqual(result["telegram_message_ids"], [])
        await self.process("سوال")
        latest = self.inbox.recent_messages(conversation["id"])[-1]
        self.assertEqual(latest["role"], "bot")
        self.assertEqual(latest["delivery_status"], "unknown")
        await self.process("سوال")
        self.assertEqual(self.runner._call.await_count, 2)

    async def test_mode_notices_are_once_per_transition_even_with_identical_clock(self):
        stamp = self.store.now()
        self.store.now = lambda: stamp
        conversation = self.known()
        for mode in ("manual", "manual", "auto", "manual"):
            await self.runner.set_chat_mode(conversation["id"], mode)
        self.assertEqual(len(self.sent), 3)
        notices = [m for m in self.inbox.recent_messages(conversation["id"]) if m["role"] == "bot"]
        self.assertEqual(len({m["request_id"] for m in notices}), 3)

    async def test_actual_bot_receipt_survives_secondary_cursor_write_failure(self):
        save = self.store.set_session
        fail_once = True

        def fail_progress(key, state):
            nonlocal fail_once
            if key == self.runner._delivery_key(1) and state.get("next_part") == 1 and fail_once:
                fail_once = False
                raise RuntimeError("synthetic progress write failure")
            return save(key, state)

        with patch.object(self.store, "set_session", side_effect=fail_progress):
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                await self.process("سوال")
        await self.process("سوال")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.assistant.calls), 1)

    async def test_bot_success_then_ledger_failure_is_unknown_without_duplicate_send(self):
        with patch.object(self.runner, "_record_bot_part", new=AsyncMock(side_effect=RuntimeError("synthetic ledger failure"))):
            with self.assertRaisesRegex(RuntimeError, "synthetic ledger"):
                await self.process("سوال")
        self.assertEqual(self.store.get_session(self.runner._delivery_key(1))["sending_part"], 0)
        conversation = await self.process("سوال")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.assistant.calls), 1)
        messages = self.inbox.recent_messages(conversation["id"])
        self.assertEqual(messages[-1]["delivery_status"], "unknown")
        self.assertEqual(messages[-1]["error_code"], "telegram_interrupted_delivery")

    async def test_cancelled_inflight_bot_delivery_never_sends_again(self):
        began = asyncio.Event()
        attempts = []

        async def suspended(method, **payload):
            attempts.append(payload)
            began.set()
            await asyncio.Event().wait()

        self.runner._call = suspended
        work = asyncio.create_task(self.process("سوال"))
        await asyncio.wait_for(began.wait(), 3)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        conversation = await self.process("سوال")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(self.inbox.recent_messages(conversation["id"])[-1]["delivery_status"], "unknown")

    async def test_multipart_provider_rejection_retries_only_unsent_parts(self):
        self.assistant.answer = "الف" * 1400
        attempts = []

        async def send(method, **payload):
            attempts.append(payload["text"])
            if len(attempts) == 2:
                raise TelegramRequestError("sendMessage", 429)
            self.sent.append(payload)
            return {"message_id": len(self.sent) + 600}

        self.runner._call = send
        with self.assertRaises(TelegramRequestError):
            await self.process("سوال")
        conversation = await self.process("سوال")
        self.assertEqual(len(self.assistant.calls), 1)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(attempts[1], attempts[2])
        self.assertEqual("".join(item["text"] for item in self.sent), self.assistant.answer)
        outgoing = [m for m in self.inbox.recent_messages(conversation["id"]) if m["role"] == "bot"]
        self.assertEqual([m["delivery_status"] for m in outgoing], ["sent", "sent"])

    async def test_known_conversation_and_current_bot_are_required(self):
        wrong = self.known(uid=202, bot_id=555)
        with self.assertRaises(ValueError):
            await self.runner.send_manager_message(wrong["id"], "پاسخ", "wrong-1")
        with self.assertRaises(Exception):
            await self.runner.send_manager_message(999999, "پاسخ", "unknown-1")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.inbox.recent_messages(wrong["id"])[-1]["role"], "customer")

    async def test_manual_pause_survives_network_outage_with_visible_notice_failure(self):
        conversation = self.known()
        self.runner._ensure_delivery_transport = AsyncMock(side_effect=ValueError("offline synthetic"))
        result = await self.runner.set_chat_mode(conversation["id"], "manual")
        self.assertEqual(result["conversation"]["mode"], "manual")
        self.assertEqual(result["notification"]["delivery_status"], "failed")
        self.assertEqual(result["notification"]["error_code"], "telegram_not_connected")
        await self.process("رزرو")
        self.assertEqual(self.assistant.calls, [])
        self.assertEqual(self.sent, [])

    async def test_manager_send_and_incoming_share_one_chat_lock(self):
        conversation = self.known()
        began, release = asyncio.Event(), asyncio.Event()
        order = []

        async def slow_send(method, **payload):
            order.append(payload["text"])
            if payload["text"] == "پاسخ مدیر":
                began.set()
                await release.wait()
            return {"message_id": len(order) + 50}

        self.runner._call = slow_send
        manager = asyncio.create_task(self.runner.send_manager_message(conversation["id"], "پاسخ مدیر", "serialize-1"))
        await asyncio.wait_for(began.wait(), 2)
        incoming = asyncio.create_task(self.process("سوال جدید"))
        await asyncio.sleep(.03)
        self.assertEqual(self.assistant.calls, [])
        release.set()
        await asyncio.gather(manager, incoming)
        self.assertEqual(order, ["پاسخ مدیر", "پاسخ منشی"])

    async def test_failed_bot_delivery_has_receipt_but_no_fabricated_sent_record(self):
        self.runner._call = AsyncMock(side_effect=TelegramRequestError("sendMessage", 403))
        conversation = await self.process("سوال")
        messages = self.inbox.recent_messages(conversation["id"])
        self.assertEqual(messages[-1]["role"], "bot")
        self.assertEqual(messages[-1]["delivery_status"], "failed")
        self.assertEqual(messages[-1]["error_code"], "recipient_unavailable")

    async def test_unrelated_customer_does_not_wait_for_other_chat_manager_send(self):
        first, other = self.known(), self.known(202)
        began, release = asyncio.Event(), asyncio.Event()

        async def selective_send(method, **payload):
            if payload["chat_id"] == 101:
                began.set()
                await release.wait()
            return {"message_id": payload["chat_id"]}

        self.runner._call = selective_send
        slow = asyncio.create_task(self.runner.send_manager_message(first["id"], "پاسخ", "slow-1"))
        await asyncio.wait_for(began.wait(), 2)
        try:
            fast = await asyncio.wait_for(self.runner.send_manager_message(other["id"], "پاسخ دیگر", "fast-1"), 2)
            self.assertEqual(fast["delivery_status"], "sent")
            self.assertFalse(slow.done())
        finally:
            release.set()
            await slow

    async def test_configuration_switch_cannot_rebind_an_inflight_verified_send(self):
        first, other = self.known(), self.known(202, bot_id=555)
        reserved, release = threading.Event(), threading.Event()
        bound, trace = {"bot": None}, []
        reserve = self.inbox.reserve_outgoing

        async def verify():
            bound["bot"] = int(self.runner.config["telegram_token"].split(":")[0])
            return bound["bot"]

        async def send(method, **payload):
            trace.append((bound["bot"], payload["chat_id"], payload["text"]))
            return {"message_id": len(trace) + 800}

        def reserve_after_verify(*args, **kwargs):
            if args[2] == "پیام بات اول":
                reserved.set()
                if not release.wait(10):
                    raise AssertionError("test release missing")
            return reserve(*args, **kwargs)

        self.runner._ensure_delivery_transport = verify
        self.runner._call = send
        changed = asyncio.Event()

        async def switch():
            async with self.runner.connection_change():
                self.runner.config = {"telegram_token": "555:offline-test", "offline": True}
                changed.set()

        with patch.object(self.inbox, "reserve_outgoing", side_effect=reserve_after_verify):
            task = asyncio.create_task(self.runner.send_manager_message(first["id"], "پیام بات اول", "switch-A"))
            self.assertTrue(await asyncio.to_thread(reserved.wait, 3))
            update = asyncio.create_task(switch())
            try:
                await asyncio.sleep(.03)
                self.assertFalse(changed.is_set())
            finally:
                release.set()
            await asyncio.gather(task, update)
        await self.runner.send_manager_message(other["id"], "پیام بات دوم", "switch-B")
        self.assertEqual(trace, [(999, 101, "پیام بات اول"), (555, 202, "پیام بات دوم")])

    async def test_stop_waits_for_manager_delivery_before_closing_transport(self):
        conversation = self.known()
        began, release = asyncio.Event(), asyncio.Event()

        async def send(method, **payload):
            began.set()
            await release.wait()
            return {"message_id": 123}

        self.runner._call = send
        self.runner._http = AsyncMock()
        transport = self.runner._http
        manager = asyncio.create_task(self.runner.send_manager_message(conversation["id"], "پیام مدیر", "stop-wait"))
        await asyncio.wait_for(began.wait(), 3)
        stopping = asyncio.create_task(self.runner.stop())
        await asyncio.sleep(.03)
        self.assertFalse(stopping.done())
        transport.aclose.assert_not_awaited()
        release.set()
        result, _ = await asyncio.gather(manager, stopping)
        self.assertEqual(result["delivery_status"], "sent")
        transport.aclose.assert_awaited_once()

    async def test_cancelled_configuration_waiter_does_not_block_parallel_deliveries(self):
        first, other = self.known(), self.known(202)
        began, release = asyncio.Event(), asyncio.Event()

        async def send(method, **payload):
            if payload["chat_id"] == 101:
                began.set()
                await release.wait()
            return {"message_id": payload["chat_id"]}

        async def change():
            async with self.runner.connection_change():
                raise AssertionError("cancelled change must not acquire the gate")

        self.runner._call = send
        active = asyncio.create_task(self.runner.send_manager_message(first["id"], "اول", "reader-1"))
        await asyncio.wait_for(began.wait(), 3)
        writer = asyncio.create_task(change())
        await asyncio.sleep(.03)
        writer.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await writer
        try:
            other_result = await asyncio.wait_for(self.runner.send_manager_message(other["id"], "دوم", "reader-2"), 3)
            self.assertEqual(other_result["delivery_status"], "sent")
            self.assertFalse(active.done())
        finally:
            release.set()
            await active

    async def test_stop_and_queued_manual_pause_do_not_deadlock_automatic_turn(self):
        conversation = self.known()
        began, release = threading.Event(), threading.Event()
        original = self.assistant.respond

        def slow(*args, **kwargs):
            began.set()
            if not release.wait(10):
                raise AssertionError("test release missing")
            return original(*args, **kwargs)

        self.assistant.respond = slow
        self.runner._task = asyncio.create_task(self.runner._process_batch([self.update("سوال")], 0))
        self.assertTrue(await asyncio.to_thread(began.wait, 3))
        mode = asyncio.create_task(self.runner.set_chat_mode(conversation["id"], "manual", notify_customer=False))
        stopping = asyncio.create_task(self.runner.stop())
        await asyncio.sleep(.03)
        release.set()
        await asyncio.wait_for(stopping, 4)
        result = await asyncio.wait_for(mode, 4)
        self.assertEqual(result["conversation"]["mode"], "manual")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.runner._connection_readers, 0)
        self.assertFalse(self.runner._connection_writer)


class TelegramLeaseConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_responses_leave_small_default_executor_available_and_restart(self):
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        identity = ContextVar("identity", default=None)
        release = threading.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def respond(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise AssertionError("reply was not released")
            return identity.get()

        runner = TelegramRunner(SimpleNamespace(respond=respond), {"offline": True})
        self.addAsyncCleanup(runner.stop)
        identity.set("first")
        reply = asyncio.create_task(runner._assistant_response("سلام", 1))
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(await asyncio.wait_for(asyncio.to_thread(str, 12), 2), "12")
        finally:
            release.set()
            result = await reply
        self.assertEqual(result, "first")
        await runner.stop()
        self.assertIsNone(runner._answer_pool)
        identity.set("second")
        self.assertEqual(await runner._assistant_response("سلام", 2), "second")

    async def test_all_eight_default_workers_remain_parallel_with_transport_leases(self):
        # Isolate scheduling from SQLite/Windows filesystem latency. Persistence
        # and real SQL are covered by the inbox fixtures above.
        receipts, receipt_lock = {}, threading.Lock()

        def get_session(key):
            with receipt_lock:
                return deepcopy(receipts.get(key, {}))

        def set_session(key, state):
            with receipt_lock:
                receipts[key] = deepcopy(state)

        began, release = threading.Event(), threading.Event()
        counter_lock = threading.Lock()
        active = peak = 0

        def respond(*args, **kwargs):
            nonlocal active, peak
            with counter_lock:
                active += 1
                peak = max(active, peak)
                if active == 8:
                    began.set()
            try:
                if not release.wait(10):
                    raise AssertionError("test release missing")
                return {"answer": "پاسخ"}
            finally:
                with counter_lock:
                    active -= 1

        assistant = SimpleNamespace(store=SimpleNamespace(get_session=get_session, set_session=set_session), respond=respond)
        runner = TelegramRunner(assistant, {"offline": True})
        runner._bot_id, runner._cursor_key, runner._min_user_interval = 999, "cursor", 0
        runner._call = AsyncMock(return_value={"message_id": 10})
        updates = [{"update_id": i + 1, "message": {"text": "سوال", "date": int(time.time()),
                   "chat": {"type": "private", "id": 100 + i}, "from": {"id": 100 + i}}} for i in range(10)]
        work = asyncio.create_task(runner._process_batch(updates, 0))
        try:
            self.assertTrue(await asyncio.to_thread(began.wait, 5))
            self.assertEqual(peak, 8)
            self.assertFalse(work.done())
        finally:
            release.set()
            await work
        self.assertEqual(peak, 8)
        self.assertEqual(runner._call.await_count, 10)
        self.assertEqual(runner._connection_readers, 0)


if __name__ == "__main__":
    unittest.main()
