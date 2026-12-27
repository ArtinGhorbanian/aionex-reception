"""Single-owner Telegram polling with durable, at-most-once processing.

Nothing starts at import/construction. An operator must explicitly call
``await start(consent=True)``. Existing webhooks are NEVER removed or replaced.
Telegram has no idempotent sendMessage endpoint: ambiguous deliveries are marked
failed/unknown and are not retried (avoids duplicate replies and booking turns).
"""
import asyncio
from contextlib import contextmanager, nullcontext
import inspect
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

from .config import HOSTED_BOT as EXPECTED_USERNAME
UNBOUND = "برای گفت‌وگوی خصوصی، ابتدا سایت دموی AIONEX را باز کنید، فضای آزمایشی خودتان را بسازید و دکمهٔ اتصال تلگرام را بزنید. این بات بدون اتصال به فضای شخصی، اطلاعات هیچ سالنی را نمایش نمی‌دهد."


class _RateLimited(RuntimeError):
    rate_limited = True

    def __init__(self, response):
        from salon.watch import provider_delay
        self.retry_after = provider_delay(response)
        super().__init__('telegram_rate_limited')


class TelegramAPI:
    def __init__(self, token):
        import httpx
        # Neither token nor complete request URLs are ever included in errors.
        self._root = "https://api.telegram.org/bot" + token + "/"
        self._client = httpx.AsyncClient(timeout=35, follow_redirects=False)

    async def call(self, method, params=None):
        try:
            response = await self._client.post(self._root + method, json=params or {})
            if response.status_code == 429:
                raise _RateLimited(response)
            response.raise_for_status()
            body = response.json()
            if body.get('error_code') == 429:
                raise _RateLimited(response)
            if not body.get("ok"):
                raise ValueError("telegram_request_failed")
            return body["result"]
        except _RateLimited:
            raise
        except Exception:
            raise RuntimeError("telegram_request_failed") from None

    async def close(self):
        await self._client.aclose()


class TelegramGateway:
    def __init__(self, registry, token, state_path, *, api=None, workers=3, clock=None):
        self.registry, self._token, self._api = registry, token, api
        self.username = getattr(getattr(registry, 'config', None), 'telegram_username', EXPECTED_USERNAME)
        self._pair = re.compile(r"/start(?:@" + re.escape(self.username) + r")?\s+([A-Za-z0-9_-]{43})", re.I | re.ASCII)
        self._owns_api = api is None
        self.path = str(state_path)
        self.workers = min(max(int(workers), 2), 4)
        self.clock = clock or time.time
        self.bot_id = None
        self.owner = uuid.uuid4().hex
        self.running = False
        self.last_error = None
        self._task = None
        self._workers = []
        self._queue = asyncio.Queue(maxsize=100)
        self._lanes = {}
        self._pending = {}
        self._stop_through = {}
        self._start_lock = asyncio.Lock()
        self._journal = None
        self._last_maintenance = 0
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS demo_telegram_bot (
                    bot_id INTEGER PRIMARY KEY, username TEXT NOT NULL,
                    cursor INTEGER NOT NULL DEFAULT 0, owner TEXT,
                    lease_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS demo_telegram_receipts (
                    bot_id INTEGER NOT NULL, update_id INTEGER NOT NULL,
                    user_id INTEGER, received_at REAL NOT NULL, status TEXT NOT NULL,
                    tenant_id TEXT, reply TEXT, message_id INTEGER,
                    PRIMARY KEY(bot_id,update_id));
                CREATE INDEX IF NOT EXISTS idx_demo_telegram_user
                    ON demo_telegram_receipts(bot_id,user_id,received_at);
                CREATE INDEX IF NOT EXISTS idx_demo_telegram_received
                    ON demo_telegram_receipts(received_at);
            """)
        self.prune()

    @contextmanager
    def connection(self):
        # The poller's synchronous receipt operations share its own connection.
        # Other threads and nested transactions always get independent handles.
        if (self._journal is not None and threading.get_ident() == self._journal_thread
                and not self._journal.in_transaction):
            with self._journal as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    async def _call(self, method, params=None):
        result = self._api.call(method, params or {})
        return await result if inspect.isawaitable(result) else result

    def _lease(self):
        with self.connection() as db:
            return db.execute("UPDATE demo_telegram_bot SET owner=?,lease_until=? WHERE bot_id=? AND (owner=? OR lease_until<?)",
                              (self.owner, self.clock() + 75, self.bot_id, self.owner, self.clock())).rowcount == 1

    async def start(self, *, consent=False):
        if consent is not True:
            raise PermissionError("Explicit operator consent is required before Telegram polling")
        async with self._start_lock:
            if self.running:
                return self.status()
            if not self.username or (not self._token and self._api is None):
                self.last_error = "not_configured"
                return self.status()
            if self._api is None:
                self._api = TelegramAPI(self._token)
            try:
                me = await self._call("getMe")
                if (me.get("is_bot") is not True or str(me.get("username", "")).lower() != self.username.lower()
                        or type(me.get("id")) is not int or me["id"] <= 0):
                    raise ValueError("unexpected_bot_identity")
                webhook = await self._call("getWebhookInfo")
                if webhook.get("url"):
                    raise ValueError("existing_webhook_refused")
                self.bot_id = me["id"]
                with self.connection() as db:
                    db.execute("INSERT OR IGNORE INTO demo_telegram_bot(bot_id,username) VALUES (?,?)", (self.bot_id, self.username))
                if not self._lease():
                    raise ValueError("another_poller_owns_bot")
                # Interrupted turns are not replayed; their API/send outcome could
                # be ambiguous. Durable receipts expose this limitation honestly.
                with self.connection() as db:
                    db.execute("UPDATE demo_telegram_receipts SET status='interrupted_unknown',reply=NULL WHERE bot_id=? AND status IN ('queued','processing','sending')", (self.bot_id,))
                # Keep the receipt WAL open between durable state transitions.
                # Autocommit and explicit transaction boundaries stay unchanged.
                if self._journal is None:
                    self._journal_thread = threading.get_ident()
                    self._journal = sqlite3.connect(self.path, isolation_level=None, timeout=15, check_same_thread=False)
                    self._journal.row_factory = sqlite3.Row
                    self._journal.execute("SELECT bot_id FROM demo_telegram_bot LIMIT 1").fetchall()
                self.running, self.last_error = True, None
                self._workers = [asyncio.create_task(self._worker()) for _ in range(self.workers)]
                self._task = asyncio.create_task(self._poll())
                return self.status()
            except Exception as exc:
                known = {"unexpected_bot_identity", "existing_webhook_refused", "another_poller_owns_bot"}
                self.last_error = str(exc) if str(exc) in known else "startup_failed"
                self.running = False
                return self.status()

    async def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        # Finish already accepted turns rather than leaving a paid call detached.
        try:
            await asyncio.wait_for(self._queue.join(), timeout=20)
        except asyncio.TimeoutError:
            pass
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        if self.bot_id is not None:
            with self.connection() as db:
                db.execute("UPDATE demo_telegram_bot SET lease_until=0,owner=NULL WHERE bot_id=? AND owner=?", (self.bot_id, self.owner))
        if self._api is not None and hasattr(self._api, "close"):
            result = self._api.close()
            if inspect.isawaitable(result):
                await result
        if self._owns_api:
            self._api = None  # A closed HTTP client cannot be used by start().
        try:
            self.prune()
        finally:
            if self._journal is not None:
                self._journal.close()
                self._journal = None

    def status(self):
        counts = {}
        if self.bot_id is not None:
            with self.connection() as db:
                counts = {row["status"]: row["n"] for row in db.execute("SELECT status,COUNT(*) AS n FROM demo_telegram_receipts WHERE bot_id=? GROUP BY status", (self.bot_id,))}
        return {"configured": bool(self._token or self._api), "running": self.running,
                "username": self.username, "verified": self.running and self.bot_id is not None,
                "error": self.last_error, "delivery": counts}

    def _cursor(self):
        with self.connection() as db:
            row = db.execute("SELECT cursor FROM demo_telegram_bot WHERE bot_id=?", (self.bot_id,)).fetchone()
            return row["cursor"] if row else 0

    def _finish(self, update_id, status, *, tenant_id=None, message_id=None):
        with self.connection() as db:
            db.execute("UPDATE demo_telegram_receipts SET status=?,tenant_id=COALESCE(?,tenant_id),message_id=?,reply=NULL WHERE bot_id=? AND update_id=?",
                       (status, tenant_id, message_id, self.bot_id, update_id))

    def _claim(self, update, user_id):
        uid = update["update_id"]
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT cursor FROM demo_telegram_bot WHERE bot_id=?", (self.bot_id,)).fetchone()
                if row is None or uid < row["cursor"]:
                    db.execute("ROLLBACK")
                    return False
                inserted = db.execute("INSERT OR IGNORE INTO demo_telegram_receipts(bot_id,update_id,user_id,received_at,status) VALUES(?,?,?,?,'queued')", (self.bot_id, uid, user_id, self.clock())).rowcount
                db.execute("UPDATE demo_telegram_bot SET cursor=MAX(cursor,?) WHERE bot_id=?", (uid + 1, self.bot_id))
                db.execute("COMMIT")
                return bool(inserted)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def prune(self):
        """Read-only provider-wise: safe in web lifespan even while bot disabled."""
        self._maintain_receipts(force=True)

    def _maintain_receipts(self, force=False):
        if not force and self.clock() - self._last_maintenance < 60:
            return
        # Also scrub on the ORIGINAL tenant's expiry, which may occur much sooner
        # than 24 hours after a late-session Telegram message was received.
        expired = []
        if hasattr(self.registry, "get_tenant"):
            with self.connection() as db:
                tenant_ids = [r[0] for r in db.execute("SELECT DISTINCT tenant_id FROM demo_telegram_receipts WHERE tenant_id IS NOT NULL")]
            expired = [tid for tid in tenant_ids if self.registry.get_tenant(tid) is None]
        with self.connection() as db:
            # Receipts do not retain chat text. Remove user/tenant identifiers
            # after the demo's 24-hour lifetime; retain only delivery telemetry.
            db.execute("UPDATE demo_telegram_receipts SET reply=NULL WHERE reply IS NOT NULL")
            db.execute("UPDATE demo_telegram_receipts SET user_id=NULL,tenant_id=NULL,reply=NULL WHERE received_at<? AND (user_id IS NOT NULL OR tenant_id IS NOT NULL)", (self.clock() - 86400,))
            for tenant_id in expired:
                db.execute("UPDATE demo_telegram_receipts SET user_id=NULL,tenant_id=NULL,reply=NULL WHERE tenant_id=?", (tenant_id,))
            db.execute("DELETE FROM demo_telegram_receipts WHERE received_at<?", (self.clock() - 7 * 86400,))
        self._last_maintenance = self.clock()

    @staticmethod
    def _sender(update):
        message = update.get("message") or {}
        sender, chat = message.get("from") or {}, message.get("chat") or {}
        uid = sender.get("id")
        if type(uid) is not int or uid <= 0 or sender.get("is_bot") or chat.get("type") != "private" or chat.get("id") != uid:
            return None
        return uid

    def _stop_alerts(self, user_id):
        """Only cancel this verified private chat's current demo binding."""
        from .alerts import telegram_owner
        from salon.watch import AvailabilityWatch
        from salon.watch_chat import clear_preview, watch_route
        tenant = self.registry.resolve_telegram(user_id)
        if not tenant:
            return None, False
        with self.registry.lease(tenant):
            owner = telegram_owner(self.registry, tenant, self.bot_id, user_id)
            if not owner:
                return None, False
            with watch_route(owner), tenant.store.connection(write=True):
                clear_preview(tenant.store)
                return tenant.id, bool(AvailabilityWatch(tenant.store).cancel(owner))

    async def enqueue(self, update):
        """Only trusted Telegram API update objects, never browser JSON."""
        if self.bot_id is None or type(update.get("update_id")) is not int:
            return False
        user_id = self._sender(update)
        if not self._claim(update, user_id):
            return False
        message = update.get("message") or {}
        age = self.clock() - float(message.get("date", 0))
        if user_id is None or not 0 <= age <= 86400:
            self._finish(update["update_id"], "ignored")
            return False
        with self.connection() as db:
            recent = db.execute("SELECT COUNT(*) FROM demo_telegram_receipts WHERE bot_id=? AND user_id=? AND received_at>? AND status!='ignored'", (self.bot_id, user_id, self.clock() - 60)).fetchone()[0]
        limited = recent > 20 or self._pending.get(user_id, 0) >= 8 or self._queue.full()
        from salon.knowledge import normalize
        from salon.watch_chat import STOP
        command = normalize(message.get("text") or "").lower().strip(' !؟?.،')
        if command in STOP or command in {f"/stop@{self.username.lower()}", f"/unwatch@{self.username.lower()}"}:
            # Bypass chat quotas and slow model turns. Older queued turns must
            # not recreate a preview or accept a confirmation after this stop.
            uid = update["update_id"]
            if self._pending.get(user_id):
                self._stop_through[user_id] = uid
            tenant_id, cancelled = await asyncio.to_thread(self._stop_alerts, user_id)
            if not tenant_id or (limited and not cancelled):
                self._finish(uid, "stop_processed", tenant_id=tenant_id)
            else:
                await self._send(uid, user_id, "اعلان‌های انتظار متوقف شدند. نوبت‌های ثبت‌شده تغییر نکردند.",
                                 tenant_id, require_active=True)
            return True
        if limited:
            self._finish(update["update_id"], "rate_limited")
            return False
        self._pending[user_id] = self._pending.get(user_id, 0) + 1
        self._lanes.setdefault(user_id, asyncio.Lock())
        self._queue.put_nowait((user_id, update))
        return True

    async def _worker(self):
        while True:
            user_id, update = await self._queue.get()
            try:
                async with self._lanes[user_id]:
                    # The gateway can also run independently of the web server.
                    with getattr(self.registry, "keep_open", nullcontext)():
                        await self._handle(update, user_id)
            except asyncio.CancelledError:
                self._finish(update["update_id"], "interrupted_unknown")
                raise
            except Exception:
                self._finish(update["update_id"], "failed_unknown")
                self.last_error = "message_failed"
            finally:
                self._pending[user_id] -= 1
                if self._pending[user_id] == 0:
                    self._pending.pop(user_id, None)
                    self._lanes.pop(user_id, None)
                    self._stop_through.pop(user_id, None)
                self._queue.task_done()

    async def _send(self, update_id, user_id, answer, tenant_id=None, *, require_active=False, watch_reply=False):
        if require_active:
            # Generation may take seconds. A browser can revoke consent/reset
            # the workspace, or its lifetime may end while that work is running.
            # Never deliver the resulting private answer to a stale binding.
            def still_bound():
                tenant = self.registry.resolve_telegram(user_id)
                return bool(tenant and tenant.id == tenant_id and tenant.store.get_session("demo:consent").get("accepted"))
            if not await asyncio.to_thread(still_bound):
                self._finish(update_id, "stale_context", tenant_id=tenant_id)
                return
        if watch_reply and update_id <= self._stop_through.get(user_id, -1):
            self._finish(update_id, "superseded", tenant_id=tenant_id)
            return
        # The receipt changes BEFORE sending. A timeout is not proof of failure.
        with self.connection() as db:
            db.execute("UPDATE demo_telegram_receipts SET status='sending',tenant_id=? WHERE bot_id=? AND update_id=?", (tenant_id, self.bot_id, update_id))
        try:
            result = await self._call("sendMessage", {"chat_id": user_id, "text": str(answer)[:4000], "link_preview_options": {"is_disabled": True}})
            self._finish(update_id, "sent", tenant_id=tenant_id, message_id=result.get("message_id"))
        except Exception:
            self._finish(update_id, "delivery_unknown", tenant_id=tenant_id)
            self.last_error = "delivery_unknown"

    async def _handle(self, update, user_id):
        uid, message = update["update_id"], update["message"]
        if not 0 <= self.clock() - float(message.get("date", 0)) <= 86400:
            self._finish(uid, "ignored")
            return
        text = str(message.get("text") or "").strip()
        self._finish(uid, "processing")
        if re.match(r"^/wait(?:@|\s|$)", text, re.I):
            await self._send(uid, user_id, "دعوت پذیرش را فقط در بات خصوصی همان سالن بفرستید.")
            return
        match = self._pair.fullmatch(text)
        if match:
            tenant = await asyncio.to_thread(self.registry.consume_link, match[1], user_id)
            answer = ("تلگرام به فضای آزمایشی خصوصی شما متصل شد 🌷 پیام‌ها و درخواست‌های شما در داشبورد همین فضا دیده می‌شوند. برای شروع «خدمات»، «مشاوره» یا «رزرو» را بفرستید. داده‌ها آزمایشی‌اند؛ رزرو واقعی یا پرداختی انجام نمی‌شود." if tenant else
                      "این لینک معتبر نیست، منقضی شده یا قبلاً استفاده شده است. از داشبورد خودتان یک لینک تازه بگیرید.")
            await self._send(uid, user_id, answer, tenant.id if tenant else None)
            return
        if re.match(r"/start(?:@|\s)", text, re.I):
            await self._send(uid, user_id, "لینک اتصال معتبر نیست؛ از داشبورد خودتان یک لینک تازه بگیرید.")
            return
        tenant = await asyncio.to_thread(self.registry.resolve_telegram, user_id)
        if tenant is None:
            await self._send(uid, user_id, UNBOUND)
            return
        if not tenant.store.get_session("demo:consent").get("accepted"):
            await self._send(uid, user_id, "پردازش گفت‌وگو متوقف است. برای ادامه، رضایت پردازش دادهٔ آزمایشی را در داشبورد خودتان تأیید کنید.", tenant.id)
            return
        if not text or len(text) > 3000:
            await self._send(uid, user_id, "لطفاً یک پیام متنی کوتاه بفرستید. در دموی کم‌هزینه، پردازش صوت و فایل در تلگرام فعال نیست.", tenant.id)
            return
        # Recheck expiry/binding at execution time, not just enqueue time.
        def respond():
            active = self.registry.resolve_telegram(user_id)
            if active is None or active.id != tenant.id:
                return None
            with self.registry.lease(tenant):
                if not tenant.store.get_session("demo:consent").get("accepted"):
                    return None
                from . import alerts
                from salon.watch_chat import clear_preview, watch_route, watch_turn
                owner = alerts.telegram_owner(self.registry, tenant, self.bot_id, user_id)
                if uid <= self._stop_through.get(user_id, -1):
                    # Check only the watch grammar, with no route and therefore
                    # no side effects. Keep unrelated chat and booking turns.
                    with watch_route(None):
                        if watch_turn(tenant.assistant, text, {}) is not None:
                            return {"stopped": True}
                with watch_route(owner):
                    result = tenant.assistant.respond(text, "demo-customer", role="customer", telegram_id=user_id)
                    if uid <= self._stop_through.get(user_id, -1) and ('watch_active' in result or 'watch_confirm' in result):
                        clear_preview(tenant.store)
                        return {"stopped": True}
                if owner:
                    alerts.register(self.registry, tenant, owner, result)
                self.registry.record_interaction(tenant, text, result["answer"], "telegram", str(user_id))
                return result
        result = await asyncio.to_thread(respond)
        if result and result.get('stopped'):
            self._finish(uid, "superseded", tenant_id=tenant.id)
            return
        await self._send(uid, user_id, result["answer"] if result else UNBOUND, tenant.id if result else None,
                         require_active=bool(result), watch_reply=bool(result and ('watch_active' in result or 'watch_confirm' in result)))

    async def _poll(self):
        while self.running:
            try:
                if not self._lease():
                    self.last_error, self.running = "poller_lease_lost", False
                    break
                self._maintain_receipts()
                updates = await self._call("getUpdates", {"offset": self._cursor(), "timeout": 25, "limit": 50, "allowed_updates": ["message"]})
                for update in sorted(updates, key=lambda item: item.get("update_id", 0)):
                    await self.enqueue(update)
                # Avoid a spin on an unexpectedly immediate empty response.
                if not updates:
                    await asyncio.sleep(0.15)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.last_error = "polling_unavailable"
                await asyncio.sleep(3)
