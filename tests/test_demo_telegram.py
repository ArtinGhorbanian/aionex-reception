"""Offline fake Telegram transport; these tests never connect to Telegram."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from urllib.parse import parse_qs, urlsplit

from public_demo.telegram import TelegramGateway, EXPECTED_USERNAME


class FakeTelegram:
    def __init__(self, *, username=EXPECTED_USERNAME, webhook="", fail_send=False):
        self.username, self.webhook, self.fail_send = username, webhook, fail_send
        self.calls = []

    async def call(self, method, params):
        self.calls.append((method, params))
        if method == "getMe":
            return {"id": 12345, "is_bot": True, "username": self.username}
        if method == "getWebhookInfo":
            return {"url": self.webhook}
        if method == "getUpdates":
            await asyncio.sleep(0.02)
            return []
        if method == "sendMessage":
            if self.fail_send:
                raise TimeoutError("ambiguous fake delivery")
            return {"message_id": len(self.calls)}
        raise AssertionError("Unexpected Telegram method: " + method)


class FakeAssistant:
    def __init__(self, label):
        self.calls, self.label = [], label

    def respond(self, text, session_id, **kw):
        self.calls.append((text, session_id, kw))
        if text == "slow":
            time.sleep(0.03)
        return {"answer": self.label + ":" + text}


class FakeRegistry:
    def __init__(self):
        store = SimpleNamespace(get_session=lambda key: {"accepted": True})
        self.first = SimpleNamespace(id="tenant-one", assistant=FakeAssistant("ONE"), store=store)
        self.second = SimpleNamespace(id="tenant-two", assistant=FakeAssistant("TWO"), store=store)
        self.tokens = {"A" * 43: self.first, "B" * 43: self.second}
        self.links, self.events = {}, []

    def consume_link(self, token, telegram_id):
        tenant = self.tokens.pop(token, None)
        if tenant:
            self.links[telegram_id] = tenant
        return tenant

    def resolve_telegram(self, telegram_id):
        return self.links.get(telegram_id)

    def record_interaction(self, *args):
        self.events.append(args)

    @contextmanager
    def lease(self, tenant):
        yield tenant


def update(uid, user, text, *, chat_type="private", date=None):
    return {"update_id": uid, "message": {"date": time.time() if date is None else date,
            "chat": {"id": user, "type": chat_type}, "from": {"id": user, "is_bot": False}, "text": text}}


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "delivery.sqlite3"
        self.registry = FakeRegistry()
        self.api = FakeTelegram()
        self.gateway = TelegramGateway(self.registry, "", self.path, api=self.api)

    async def asyncTearDown(self):
        await self.gateway.stop()
        self.temp.cleanup()

    async def drain(self):
        await asyncio.wait_for(self.gateway._queue.join(), 2)

    async def test_no_implicit_start_and_mandatory_consent(self):
        self.assertEqual(self.api.calls, [])
        with self.assertRaises(PermissionError):
            await self.gateway.start()
        self.assertEqual(self.api.calls, [])

    async def test_own_bot_requires_matching_identity_and_qualified_start(self):
        self.registry.config = SimpleNamespace(telegram_username="TestSchedulerBot")
        self.gateway = TelegramGateway(self.registry, "", self.path, api=self.api)
        refused = await self.gateway.start(consent=True)
        self.assertEqual(refused["error"], "unexpected_bot_identity")
        self.assertFalse(refused["verified"])
        self.assertEqual([method for method, _ in self.api.calls], ["getMe"])
        self.api.username = "testSchedulerBOT"
        status = await self.gateway.start(consent=True)
        self.assertTrue(status["verified"])
        self.assertEqual(status["username"], self.registry.config.telegram_username)
        await self.gateway.enqueue(update(1, 55, "/start@OtherBot " + "A" * 43))
        await self.drain()
        self.assertIsNone(self.registry.resolve_telegram(55))
        await self.gateway.enqueue(update(2, 55, "/start@TestSchedulerBot " + "A" * 43))
        await self.drain()
        self.assertIs(self.registry.resolve_telegram(55), self.registry.first)

    async def test_identity_and_existing_webhook_refused_without_mutation(self):
        self.api.username = "another_bot"
        self.assertFalse((await self.gateway.start(consent=True))["running"])
        self.assertEqual(self.gateway.last_error, "unexpected_bot_identity")
        self.api.username, self.api.webhook = EXPECTED_USERNAME, "https://example.com/existing-hook"
        self.assertFalse((await self.gateway.start(consent=True))["running"])
        self.assertEqual(self.gateway.last_error, "existing_webhook_refused")
        self.assertNotIn("deleteWebhook", [name for name, _ in self.api.calls])
        self.assertNotIn("setWebhook", [name for name, _ in self.api.calls])

    async def test_private_isolation_single_use_and_metadata(self):
        await self.gateway.start(consent=True)
        await self.gateway.enqueue(update(1, 10, "/start " + "A" * 43))
        await self.gateway.enqueue(update(2, 20, "/start " + "B" * 43))
        await self.gateway.enqueue(update(3, 30, "/start " + "A" * 43))
        await self.drain()
        await self.gateway.enqueue(update(4, 10, "hello one"))
        await self.gateway.enqueue(update(5, 20, "hello two"))
        await self.gateway.enqueue(update(6, 30, "secret please"))
        await self.drain()
        self.assertEqual([c[0] for c in self.registry.first.assistant.calls], ["hello one"])
        self.assertEqual([c[0] for c in self.registry.second.assistant.calls], ["hello two"])
        self.assertEqual(len(self.registry.events), 2)
        self.assertNotIn(30, self.registry.links)

    async def test_groups_old_updates_and_duplicates_are_ignored(self):
        await self.gateway.start(consent=True)
        self.assertFalse(await self.gateway.enqueue(update(1, 10, "group", chat_type="group")))
        self.assertFalse(await self.gateway.enqueue(update(2, 10, "old", date=time.time() - 86401)))
        fresh = update(3, 10, "new")
        self.assertTrue(await self.gateway.enqueue(fresh))
        self.assertFalse(await self.gateway.enqueue(fresh))
        await self.drain()
        sends = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(self.gateway._cursor(), 4)

    async def test_per_user_fifo_and_no_duplicate_on_restart(self):
        await self.gateway.start(consent=True)
        self.registry.links[10] = self.registry.first
        for i, text in enumerate(["slow", "second", "third"], 1):
            await self.gateway.enqueue(update(i, 10, text))
        await self.drain()
        self.assertEqual([c[0] for c in self.registry.first.assistant.calls], ["slow", "second", "third"])
        await self.gateway.stop()
        self.gateway = TelegramGateway(self.registry, "", self.path, api=self.api)
        await self.gateway.start(consent=True)
        self.assertFalse(await self.gateway.enqueue(update(1, 10, "slow")))
        self.assertEqual(len(self.registry.first.assistant.calls), 3)

    async def test_single_poller_lease_and_ambiguous_delivery_no_retry(self):
        await self.gateway.start(consent=True)
        other = TelegramGateway(self.registry, "", self.path, api=FakeTelegram())
        self.assertFalse((await other.start(consent=True))["running"])
        self.assertEqual(other.last_error, "another_poller_owns_bot")
        await other.stop()
        self.api.fail_send = True
        await self.gateway.enqueue(update(1, 10, "hello"))
        await self.drain()
        self.assertEqual(self.gateway.status()["delivery"]["delivery_unknown"], 1)
        self.assertFalse(await self.gateway.enqueue(update(1, 10, "hello")))
        self.assertEqual(len([m for m, _ in self.api.calls if m == "sendMessage"]), 1)

    async def test_actual_registry_pairing_persists_isolated_chat_and_lead(self):
        from public_demo.ai import DemoAssistant, ModelGateway
        from public_demo.budget import Budget
        from public_demo.config import DemoConfig
        from public_demo.state import Registry

        config = DemoConfig(data_dir=Path(self.temp.name) / "real-state", secure_cookies=False)
        budget = Budget(Path(self.temp.name) / "global-budget.sqlite3")
        gateway = ModelGateway(budget)  # explicitly offline; greeting costs zero
        factory = lambda store, knowledge, config, **kw: DemoAssistant(store, knowledge, config, gateway=gateway, **kw)
        registry = Registry(config, assistant_factory=factory)
        _, _, first = registry.create_session("192.0.2.10")
        _, _, second = registry.create_session("192.0.2.20")
        first.store.set_session("demo:consent", {"accepted": True})
        second.store.set_session("demo:consent", {"accepted": True})
        link = registry.issue_link(first.id)
        token = parse_qs(urlsplit(link["url"]).query)["start"][0]
        self.assertEqual(len(token), 43)
        await self.gateway.stop()
        self.gateway = TelegramGateway(registry, "", self.path, api=self.api)
        await self.gateway.start(consent=True)
        await self.gateway.enqueue(update(1, 10, "/start " + token))
        await self.drain()
        self.assertEqual(registry.resolve_telegram(10).id, first.id)
        self.assertIsNone(registry.consume_link(token, 20))
        await self.gateway.enqueue(update(2, 10, "سلام"))
        await self.drain()
        self.assertEqual(len(first.store.get_messages("customer:telegram:10")), 2)
        self.assertEqual(second.store.get_messages("customer:telegram:10"), [])
        with first.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM demo_leads").fetchone()[0], 1)
        with second.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM demo_leads").fetchone()[0], 0)
        restored = Registry(config, assistant_factory=factory)
        self.assertEqual(restored.resolve_telegram(10).id, first.id)
        expired = parse_qs(urlsplit(registry.issue_link(second.id)["url"]).query)["start"][0]
        with registry.connection(write=True) as db:
            db.execute("UPDATE pairing_tokens SET expires=0")
        self.assertIsNone(registry.consume_link(expired, 30))
        self.assertEqual(budget.summary()["reserved_day_usd"], 0)
        with registry.connection(write=True) as db:
            db.execute("UPDATE tenants SET expires=0 WHERE id=?", (first.id,))
        self.gateway.prune()
        with self.gateway.connection() as db:
            rows = db.execute("SELECT user_id,tenant_id,reply FROM demo_telegram_receipts WHERE update_id IN (1,2)").fetchall()
        self.assertTrue(all(row["user_id"] is None and row["tenant_id"] is None and row["reply"] is None for row in rows))

    async def test_receipts_expire_identifiers_without_replaying_old_updates(self):
        await self.gateway.start(consent=True)
        await self.gateway.enqueue(update(1, 10, "hello"))
        await self.drain()
        with self.gateway.connection() as db:
            db.execute("UPDATE demo_telegram_receipts SET received_at=?", (time.time() - 86401,))
        self.gateway._last_maintenance = 0
        self.gateway._maintain_receipts()
        with self.gateway.connection() as db:
            row = db.execute("SELECT user_id,tenant_id FROM demo_telegram_receipts").fetchone()
            self.assertIsNone(row["user_id"])
            self.assertIsNone(row["tenant_id"])
            db.execute("UPDATE demo_telegram_receipts SET received_at=?", (time.time() - 8 * 86400,))
        self.gateway._last_maintenance = 0
        self.gateway._maintain_receipts()
        self.assertFalse(await self.gateway.enqueue(update(1, 10, "hello")))
        self.assertEqual(len([m for m, _ in self.api.calls if m == "sendMessage"]), 1)

    async def test_revoked_consent_never_processes_a_linked_message(self):
        await self.gateway.start(consent=True)
        self.registry.links[10] = self.registry.first
        self.registry.first.store = SimpleNamespace(get_session=lambda key: {"accepted": False})
        await self.gateway.enqueue(update(1, 10, "برای رنگ مو کمک کن"))
        await self.drain()
        self.assertEqual(self.registry.first.assistant.calls, [])
        self.assertEqual(self.registry.events, [])


if __name__ == "__main__":
    unittest.main()
