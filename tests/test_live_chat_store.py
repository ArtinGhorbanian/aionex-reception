"""Isolated, offline checks for the durable manager inbox and delivery ledger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import unittest

from salon.live_chat_store import LiveChatStore
from salon.store import NotFound, Store, StoreError


class LiveChatStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "salon.db"
        self.store = Store(self.path)
        self.now = datetime(2026, 9, 29, 10, tzinfo=timezone.utc)
        self.store.now = lambda: self.now
        self.live = LiveChatStore(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def inbound(self, update_id=1, chat_id=111, text="سلام", *, bot_id=900, live=None, **kwargs):
        return (live or self.live).record_inbound(bot_id, chat_id, chat_id, text,
            update_id=update_id, telegram_message_id=update_id + 100, **kwargs)

    def parallel(self, callback, count=24):
        gate = threading.Event()
        def run(index):
            self.assertTrue(gate.wait(5))
            return callback(index)
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(run, index) for index in range(count)]
            gate.set()
            return [future.result(timeout=15) for future in futures]

    def test_empty_inbox_does_not_create_business_data(self):
        self.assertEqual(self.live.list_conversations(), [])
        self.assertEqual(self.live.counts(), {"total": 0, "manual": 0, "needs_attention": 0,
            "high_priority": 0, "unread_messages": 0, "unread_conversations": 0, "pending_deliveries": 0})
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0], 0)

    def test_private_metadata_and_exact_inbound_idempotency(self):
        first = self.inbound(name="سارا", username="sara")
        self.assertTrue(first["created"])
        conversation = first["conversation"]
        self.assertEqual((conversation["chat_id"], conversation["user_id"], conversation["bot_id"]), (111, 111, 900))
        self.assertEqual(conversation["name"], "سارا")
        self.assertEqual(conversation["unread_count"], 1)
        self.assertTrue(conversation["can_send"])
        self.assertEqual(first["message"]["role"], "customer")
        self.assertEqual(first["message"]["delivery_status"], "sent")
        self.assertEqual(first["message"]["telegram_message_ids"], [101])
        again = self.inbound(name="سارا", username="sara")
        self.assertFalse(again["created"])
        self.assertEqual(first["message"], again["message"])
        self.assertEqual(again["conversation"]["unread_count"], 1)
        with self.assertRaises(StoreError):
            self.inbound(text="تغییر متن با شناسه تکراری")
        with self.assertRaises(StoreError):
            self.inbound(chat_id=222)

    def test_inbound_concurrent_instances_reserve_one_message(self):
        peer = LiveChatStore(Store(self.path))
        inboxes = (self.live, peer)
        results = self.parallel(lambda index: self.inbound(live=inboxes[index % 2]))
        self.assertEqual(sum(item["created"] for item in results), 1)
        self.assertEqual(len({item["message"]["id"] for item in results}), 1)
        self.assertEqual(self.live.counts()["unread_messages"], 1)
        self.assertEqual(len(self.live.list_conversations()), 1)

    def test_shared_store_read_write_close_contention_keeps_all_session_updates(self):
        # A mixed read/write workload reproduces Windows WAL connection-lifetime
        # contention; separate Store objects must coordinate the same file.
        peer = Store(self.path.parent / "." / self.path.name)
        stores = (self.store, peer)
        def exercise(index):
            store = stores[index % 2]
            for step in range(8):
                self.assertEqual(len(store.list_services()), 5)
                store.set_session(f"inbox-race:{index}", {"step": step})
                self.assertEqual(store.get_session(f"inbox-race:{index}"), {"step": step})
            return index
        self.assertEqual(sorted(self.parallel(exercise, count=16)), list(range(16)))
        reopened = Store(self.path)
        for index in range(16):
            self.assertEqual(reopened.get_session(f"inbox-race:{index}"), {"step": 7})

    def test_private_id_and_text_validation_rejects_new_recipient_spoofing(self):
        for bad in (True, "111", -1, 0, 1.5, 2**53):
            with self.subTest(id=bad), self.assertRaises(StoreError):
                self.live.record_inbound(900, bad, bad, "hello", update_id=1)
        with self.assertRaises(StoreError):
            self.live.record_inbound(900, 111, 222, "hello", update_id=1)
        with self.assertRaises(StoreError):
            self.live.record_inbound(0, 111, 111, "hello", update_id=1)
        with self.assertRaises(StoreError):
            self.inbound(text=" ")
        with self.assertRaises(StoreError):
            self.inbound(created_at="2026-09-29T10:00:00")
        self.assertEqual(self.live.list_conversations(), [])
        with self.assertRaises(NotFound):
            self.live.reserve_outgoing(111, "request-1", "arbitrary recipient")

    def test_bot_id_scopes_same_private_user_and_update(self):
        first = self.inbound(bot_id=900)
        other = self.inbound(bot_id=901)
        self.assertNotEqual(first["conversation"]["id"], other["conversation"]["id"])
        self.assertNotEqual(first["message"]["id"], other["message"]["id"])
        self.assertEqual(self.live.get_by_chat(900, 111)["id"], first["conversation"]["id"])
        self.assertIsNone(self.live.get_by_chat(999, 111))

    def test_repeated_telegram_message_remembers_each_update_receipt(self):
        first = self.inbound()
        self.assertEqual(first["canonical_update_id"], 1)
        alias = self.live.record_inbound(900, 111, 111, "سلام", update_id=50, telegram_message_id=101)
        self.assertFalse(alias["created"])
        self.assertEqual(alias["canonical_update_id"], first["canonical_update_id"])
        self.assertEqual(alias["message"]["id"], first["message"]["id"])
        replay = self.live.record_inbound(900, 111, 111, "سلام", update_id=50, telegram_message_id=101)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["canonical_update_id"], first["canonical_update_id"])
        with self.assertRaises(StoreError):
            self.live.record_inbound(900, 222, 222, "سلام", update_id=50, telegram_message_id=201)
        self.assertEqual(self.live.counts()["total"], 1)

    def test_manual_inbound_remains_durable_and_unread(self):
        conversation_id = self.inbound()["conversation"]["id"]
        self.live.set_mode(conversation_id, "manual", reason="پاسخ مستقیم مدیر")
        incoming = self.inbound(update_id=2, text="هنوز منتظرم")
        self.assertEqual(incoming["conversation"]["mode"], "manual")
        self.assertEqual(incoming["conversation"]["unread_count"], 2)
        self.assertEqual(len(self.live.recent_messages(conversation_id)), 2)

    def test_mark_read_uses_displayed_message_boundary_not_latest_arrival(self):
        first = self.inbound()
        conversation_id = first["conversation"]["id"]
        second = self.inbound(update_id=2)
        result = self.live.mark_read(conversation_id, first["message"]["id"])
        self.assertEqual(result["unread_count"], 1)
        self.assertEqual(result["last_read_message_id"], first["message"]["id"])
        self.live.mark_read(conversation_id, second["message"]["id"])
        self.assertEqual(self.live.mark_read(conversation_id, first["message"]["id"])["unread_count"], 0)
        another = self.inbound(update_id=3, chat_id=222)
        with self.assertRaises(StoreError):
            self.live.mark_read(conversation_id, another["message"]["id"])
        with self.assertRaises(StoreError):
            self.live.mark_read(conversation_id, second["message"]["id"] + 100)
        self.assertEqual(self.live.counts()["unread_conversations"], 1)

    def test_history_pagination_and_delivery_updates_are_oldest_first(self):
        conversation_id = self.inbound()["conversation"]["id"]
        outgoing = self.live.reserve_outgoing(conversation_id, "r-1", "پاسخ")
        self.inbound(update_id=2)
        self.inbound(update_id=3)
        page = self.live.detail(conversation_id, limit=2)
        self.assertTrue(page["has_more"])
        ids = [message["id"] for message in page["messages"]]
        self.assertEqual(ids, sorted(ids))
        older = self.live.detail(conversation_id, before_id=page["before_id"], limit=2)
        self.assertFalse(older["has_more"])
        self.assertLess(older["messages"][-1]["id"], ids[0])
        self.live.finalize_delivery(outgoing["message"]["id"], "sent", telegram_message_ids=[500])
        refresh = self.live.detail(conversation_id, after_id=page["next_after_id"])
        self.assertEqual(refresh["messages"], [])
        self.assertEqual(refresh["delivery_updates"][0]["delivery_status"], "sent")
        self.inbound(update_id=4)
        self.inbound(update_id=5)
        incremental = self.live.detail(conversation_id, after_id=page["next_after_id"], limit=1)
        self.assertTrue(incremental["has_more"])
        self.assertEqual(incremental["messages"][0]["id"], ids[-1] + 1)
        with self.assertRaises(StoreError):
            self.live.detail(conversation_id, after_id=1, before_id=10)

    def test_outgoing_request_is_durable_exact_once_and_rejects_changed_body_or_recipient(self):
        conversation_id = self.inbound()["conversation"]["id"]
        peer = LiveChatStore(Store(self.path))
        inboxes = (self.live, peer)
        results = self.parallel(lambda index: inboxes[index % 2].reserve_outgoing(conversation_id, "shared-request", "متن مدیر"))
        self.assertEqual(sum(item["created"] for item in results), 1)
        self.assertEqual(len({item["message"]["id"] for item in results}), 1)
        self.assertEqual(self.live.counts()["pending_deliveries"], 1)
        self.assertEqual(self.live.get_outgoing("shared-request")["delivery_status"], "pending")
        with self.assertRaises(StoreError):
            self.live.reserve_outgoing(conversation_id, "shared-request", "متن دیگر")
        with self.assertRaises(StoreError):
            self.live.reserve_outgoing(conversation_id, "shared-request", "متن مدیر", role="bot")
        other = self.inbound(update_id=2, chat_id=222)["conversation"]["id"]
        with self.assertRaises(StoreError):
            self.live.reserve_outgoing(other, "shared-request", "متن مدیر")
        self.assertIsNone(self.live.get_outgoing("not-reserved"))
        reopened = LiveChatStore(Store(self.path))
        replay = reopened.reserve_outgoing(conversation_id, "shared-request", "متن مدیر")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["message"]["id"], results[0]["message"]["id"])

    def test_delivery_state_only_actual_outgoing_and_confirmed_success_never_regresses(self):
        incoming = self.inbound()
        conversation_id = incoming["conversation"]["id"]
        outgoing = self.live.reserve_outgoing(conversation_id, "r-2", "پاسخ", role="bot", metadata={"fallback": True})["message"]
        self.assertEqual(outgoing["delivery_status"], "pending")
        unknown = self.live.finalize_delivery(outgoing["id"], "unknown", error_code="timeout")
        self.assertEqual(unknown["delivery_status"], "unknown")
        failed = self.live.finalize_delivery(outgoing["id"], "failed", error_code=429)
        self.assertEqual(failed["error_code"], "429")
        sent = self.live.finalize_delivery(outgoing["id"], "sent", telegram_message_ids=[501, 501, 502])
        self.assertEqual(sent["telegram_message_ids"], [501, 502])
        self.assertIsNone(sent["error_code"])
        self.assertTrue(sent["metadata"]["fallback"])
        self.assertEqual(self.live.finalize_delivery(outgoing["id"], "failed", error_code="late_timeout"), sent)
        self.assertEqual(self.live.finalize_delivery(outgoing["id"], "sent", telegram_message_ids=[501, 502]), sent)
        self.assertEqual(self.live.counts()["pending_deliveries"], 0)
        with self.assertRaises(StoreError):
            self.live.finalize_delivery(incoming["message"]["id"], "sent")
        with self.assertRaises(StoreError):
            self.live.finalize_delivery(outgoing["id"], "unknown", error_code="https://secret-token/")

    def test_internal_notes_and_mode_changes_have_audit_but_no_delivery(self):
        conversation_id = self.inbound()["conversation"]["id"]
        note = self.live.add_note(conversation_id, "یادداشت داخلی پذیرش")
        self.assertEqual((note["role"], note["kind"], note["delivery_status"]), ("manager", "note", None))
        self.assertTrue(note["metadata"]["internal"])
        self.assertEqual(self.live.counts()["pending_deliveries"], 0)
        with self.assertRaises(StoreError):
            self.live.finalize_delivery(note["id"], "sent")
        manual = self.live.set_mode(conversation_id, "manual", reason="مشتری درخواست مدیر کرد", source="automatic")
        self.assertEqual(manual["last_message"]["metadata"]["source"], "automatic")
        event_id = manual["last_message_id"]
        self.assertEqual(self.live.set_mode(conversation_id, "manual")["last_message_id"], event_id)
        flagged = self.live.flag_attention(conversation_id, "human_requested", "درخواست پاسخ مدیر", evidence="با مدیر صحبت کنم")
        self.assertTrue(flagged["needs_attention"])
        self.assertEqual(flagged["evidence"], "با مدیر صحبت کنم")
        resumed = self.live.set_mode(conversation_id, "auto", reason="مدیر پاسخ داد")
        self.assertFalse(resumed["needs_attention"])
        self.assertEqual(resumed["triage_after_id"], resumed["last_message_id"])
        self.assertGreater(resumed["triage_after_id"], event_id)
        self.assertEqual(resumed["last_message"]["kind"], "event")
        self.assertEqual(len(self.live.recent_messages(conversation_id)), 1)

    def test_attention_latches_high_priority_and_resolve_does_not_resume_bot(self):
        conversation_id = self.inbound()["conversation"]["id"]
        self.live.set_mode(conversation_id, "manual")
        self.live.flag_attention(conversation_id, "human_requested", "درخواست مدیر")
        urgent = self.live.flag_attention(conversation_id, "urgent", "موضوع فوری", priority="high", evidence="درد شدید")
        again = self.live.flag_attention(conversation_id, "fallback", "پاسخ ناقص", priority="normal")
        self.assertEqual(again["reason_code"], "urgent")
        self.assertEqual(urgent["last_message_id"], again["last_message_id"])
        self.assertEqual(self.live.counts()["high_priority"], 1)
        resolved = self.live.resolve_attention(conversation_id, reason="تماس گرفتیم")
        self.assertEqual(resolved["mode"], "manual")
        self.assertFalse(resolved["needs_attention"])
        self.assertEqual(self.live.counts()["needs_attention"], 0)

    def test_conversation_filters_search_literal_wildcards_and_limit(self):
        first = self.inbound(name="سارا", username="sa_ra")["conversation"]["id"]
        second = self.inbound(update_id=2, chat_id=222, name="مینا", username="sara")["conversation"]["id"]
        self.live.set_mode(first, "manual")
        self.live.flag_attention(first, "support", "کمک پذیرش")
        self.assertEqual([item["id"] for item in self.live.list_conversations(mode="manual", needs_attention=True)], [first])
        self.assertEqual([item["id"] for item in self.live.list_conversations(search="_")], [first])
        self.assertEqual([item["id"] for item in self.live.list_conversations(search="222")], [second])
        self.assertEqual(self.live.list_conversations(search="' OR 1=1 --"), [])
        with self.assertRaises(StoreError):
            self.live.list_conversations(limit=101)
        with self.assertRaises(StoreError):
            self.live.list_conversations(needs_attention="false")

    def test_legacy_migration_snapshot_idempotent_and_unknown_bot_delivery(self):
        # A separate pre-upgrade database must exist before constructing its inbox.
        legacy = Store(Path(self.temp.name) / "legacy.db")
        legacy.add_message("customer:telegram:333", "user", "پرسش قدیمی")
        legacy.add_message("customer:telegram:333", "assistant", "پاسخ قدیمی")
        legacy.add_message("manager:dashboard", "user", "اطلاعات خصوصی مدیر", channel="dashboard")
        legacy.add_message("customer:telegram:-44", "user", "گروه نباید منتقل شود")
        legacy.set_session("customer:telegram:333", {"booking": "unchanged"})
        migrated = LiveChatStore(legacy)
        conversations = migrated.list_conversations()
        self.assertEqual(len(conversations), 1)
        conversation_id = conversations[0]["id"]
        self.assertFalse(conversations[0]["can_send"])
        self.assertEqual(conversations[0]["unread_count"], 0)
        messages = migrated.detail(conversation_id)["messages"]
        self.assertEqual([item["role"] for item in messages], ["customer", "bot"])
        self.assertEqual(messages[1]["delivery_status"], "unknown")
        self.assertIsNone(messages[1]["request_id"])
        with self.assertRaises(StoreError):
            migrated.reserve_outgoing(conversation_id, "legacy-reply", "پاسخ")
        with self.assertRaises(StoreError):
            migrated.finalize_delivery(messages[1]["id"], "sent")
        # New legacy rolling context after deployment is not imported a second
        # time when the live pipeline has already recorded the true message.
        legacy.add_message("customer:telegram:333", "assistant", "پاسخ جدید context")
        restarted = LiveChatStore(Store(legacy.path))
        self.assertEqual(len(restarted.detail(conversation_id)["messages"]), 2)
        self.assertEqual(legacy.get_session("customer:telegram:333"), {"booking": "unchanged"})
        with legacy.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 5)
        adopted = self.inbound(chat_id=333, live=restarted)
        self.assertEqual(adopted["conversation"]["id"], conversation_id)
        self.assertEqual(adopted["conversation"]["bot_id"], 900)
        self.assertTrue(adopted["conversation"]["can_send"])
        self.assertEqual(adopted["conversation"]["unread_count"], 1)
        self.assertEqual(len(restarted.detail(conversation_id)["messages"]), 3)

    def test_customer_context_links_exact_telegram_identity_only(self):
        conversation_id = self.inbound()["conversation"]["id"]
        self.store.upsert_customer("Unlinked manager contact", "+989121234567")
        detail = self.live.detail(conversation_id)
        self.assertIsNone(detail["customer"])
        self.assertEqual(detail["recent_appointments"], [])
        linked = self.store.upsert_customer("مشتری شناخته‌شده", "+989129876543", telegram_id=111)
        appointment = self.store.create_appointment(linked["id"], "haircut", "2026-09-28T10:00:00+03:30",
            allow_past=True, status="completed", notes="Do not expose appointment notes here")
        detail = self.live.detail(conversation_id)
        self.assertEqual(detail["customer"]["id"], linked["id"])
        self.assertEqual(detail["customer"]["visits_count"], 1)
        self.assertEqual(detail["customer"]["last_visit_at"], appointment["start_at"])
        self.assertEqual(detail["recent_appointments"][0]["service_name"], "کوتاهی و براشینگ")
        self.assertNotIn("notes", detail["recent_appointments"][0])


if __name__ == "__main__":
    unittest.main()
