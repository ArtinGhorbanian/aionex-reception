"""One explicit-start Telegram polling worker for the unified receptionist."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from hashlib import sha256
import time
import re

from .watch_chat import watch_route, STOP
from .knowledge import normalize

from .assistant import cfg
from .handoff import HANDOFF_NOTICE, detect_handoff


class TelegramRequestError(RuntimeError):
    """Structured provider error without URLs, tokens or response bodies."""
    def __init__(self, method, code, retry_after=0):
        self.retry_after = retry_after
        self.method = method
        self.code = code if type(code) is int else 0
        super().__init__(f"telegram_{method}_{self.code}")


class TelegramRunner:
    def __init__(self, assistant, config, *, max_concurrency=8):
        if type(max_concurrency) is not int or not 1 <= max_concurrency <= 32:
            raise ValueError("تعداد گفت‌وگوهای هم‌زمان باید بین ۱ تا ۳۲ باشد.")
        self.assistant, self.config = assistant, config
        self._task = None
        self._http = None
        self._lock = asyncio.Lock()
        self._username = None
        self._bot_id = None
        self._error = None
        self._started_at = None
        self._last_message_at = None
        self._last_delivery_error = None
        self._failed_deliveries = 0
        self._rate = {}
        self._max_concurrency = max_concurrency
        self._answer_pool = None
        self._min_user_interval = 1.0
        self._chat_lanes = {}
        self._chat_registry = asyncio.Condition()
        self._max_chat_lanes = 512
        self._identity_fingerprint = None
        self._connection_condition = asyncio.Condition()
        self._connection_readers = 0
        self._connection_writer = False
        self._connection_waiters = 0

    @asynccontextmanager
    async def connection_change(self):
        """Exclusive lifecycle/configuration change; no start/stop inside it.

        The settings API holds this across its running check and entire config
        assignment. Existing sends finish with their verified bot first. Writer
        preference prevents a stream of incoming messages starving a change.
        """
        async with self._connection_condition:
            self._connection_waiters += 1
            try:
                while self._connection_writer or self._connection_readers:
                    await self._connection_condition.wait()
                self._connection_writer = True
            finally:
                self._connection_waiters -= 1
                self._connection_condition.notify_all()
        try:
            yield
        finally:
            async with self._connection_condition:
                self._connection_writer = False
                self._connection_condition.notify_all()

    @asynccontextmanager
    async def _delivery_connection(self):
        # Shared leases retain parallel sends. Only lifecycle/config writes
        # exclude them. Chat locks are always acquired before this lease.
        async with self._connection_condition:
            while self._connection_writer or self._connection_waiters:
                await self._connection_condition.wait()
            self._connection_readers += 1
        try:
            yield
        finally:
            async with self._connection_condition:
                self._connection_readers -= 1
                self._connection_condition.notify_all()

    @property
    def live_chat(self):
        # Root attaches the same instance to the assistant and the dashboard.
        # Lightweight assistant stubs used by older integrations remain usable.
        return getattr(self.assistant, "live_chat", None)

    @asynccontextmanager
    async def _chat_turn(self, chat_id):
        """Serialize mode changes, manager sends and complete customer turns."""
        async with self._chat_registry:
            while chat_id not in self._chat_lanes and len(self._chat_lanes) >= self._max_chat_lanes:
                await self._chat_registry.wait()
            lane = self._chat_lanes.setdefault(chat_id, {"lock": asyncio.Lock(), "users": 0})
            lane["users"] += 1
        try:
            async with lane["lock"]:
                yield
        finally:
            async with self._chat_registry:
                lane["users"] -= 1
                if not lane["users"]:
                    self._chat_lanes.pop(chat_id, None)
                    self._chat_registry.notify_all()

    def _new_http(self):
        import httpx
        kwargs = {"base_url": f"https://api.telegram.org/bot{cfg(self.config, 'telegram_token')}/", "timeout": httpx.Timeout(40, connect=15)}
        proxy = cfg(self.config, "telegram_proxy_url") or cfg(self.config, "proxy_url")
        if proxy:
            kwargs["proxy"] = proxy
        return httpx.AsyncClient(**kwargs)

    async def _ensure_delivery_transport(self):
        """Verify the configured bot for a manager send without starting polling."""
        async with self._lock:
            if cfg(self.config, "offline", False):
                raise ValueError("ارسال تلگرام در حالت آفلاین غیرفعال است.")
            token = cfg(self.config, "telegram_token")
            if not token:
                raise ValueError("توکن بات تلگرام تنظیم نشده است.")
            fingerprint = sha256(token.encode()).hexdigest()
            if self._http is not None and self._bot_id is not None and self._identity_fingerprint == fingerprint:
                return self._bot_id
            if self._task and not self._task.done():
                raise ValueError("تنظیمات بات تغییر کرده است؛ اتصال تلگرام را دوباره راه‌اندازی کنید.")
            if self._http is not None:
                await self._http.aclose()
            self._http = self._new_http()
            try:
                me = await self._call("getMe")
                self._bot_id = int(me["id"])
                self._username = me.get("username")
                self._identity_fingerprint = fingerprint
            except Exception:
                await self._http.aclose()
                self._http = None
                raise ValueError("اتصال به بات برای ارسال برقرار نشد؛ تنظیمات تلگرام و پراکسی را بررسی کنید.") from None
            return self._bot_id

    async def _conversation(self, conversation_id):
        if self.live_chat is None or type(conversation_id) is not int or conversation_id <= 0:
            raise ValueError("گفت‌وگوی مشتری معتبر نیست.")
        conversation = await asyncio.to_thread(self.live_chat.get_conversation, conversation_id)
        if not conversation or not conversation.get("bot_id"):
            raise ValueError("این گفت‌وگو هنوز به یک بات فعال و مشتری واقعی متصل نشده است.")
        return conversation

    async def _verify_conversation_bot(self, conversation):
        bot_id = await self._ensure_delivery_transport()
        if int(conversation["bot_id"]) != bot_id:
            raise ValueError("این گفت‌وگو متعلق به بات تنظیم‌شده نیست.")

    def _configured_bot_id(self):
        token = cfg(self.config, "telegram_token")
        if not token:
            return None
        if self._identity_fingerprint == sha256(token.encode()).hexdigest():
            return self._bot_id
        prefix, separator, _ = token.partition(":")
        # Telegram bot tokens bind their numeric prefix to the bot identity.
        # This is sufficient only for local pausing; sending still uses getMe.
        return int(prefix) if separator and prefix.isascii() and prefix.isdigit() and int(prefix) > 0 else None

    @staticmethod
    def _error_state(exc):
        """A timeout/transport interruption cannot prove Telegram rejected it."""
        if isinstance(exc, TelegramRequestError):
            if exc.code >= 500 or exc.code == 0:
                return "unknown", "telegram_delivery_unknown"
            return "failed", {
                400: "telegram_invalid_message", 401: "telegram_token_rejected",
                403: "recipient_unavailable", 429: "telegram_rate_limited",
            }.get(exc.code, "telegram_rejected")
        return "unknown", "telegram_delivery_unknown"

    @staticmethod
    def _message_id(result):
        value = result.get("message_id") if isinstance(result, dict) else None
        return value if type(value) is int and value > 0 else None

    async def send_manager_message(self, conversation_id, text, request_id):
        """Durably reserve once. An uncertain send is never retried implicitly."""
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise ValueError("پیام مدیر باید بین ۱ تا ۸۰۰۰ نویسه باشد.")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise ValueError("شناسهٔ یکتای ارسال معتبر نیست.")
        conversation = await self._conversation(conversation_id)
        async with self._chat_turn(int(conversation["chat_id"])):
            conversation = await self._conversation(conversation_id)
            saved = await asyncio.to_thread(self.live_chat.get_outgoing, request_id)
            if saved is not None:
                if (saved["conversation_id"], saved["role"], saved["text"]) != (conversation_id, "manager", text.strip()):
                    raise ValueError("شناسهٔ درخواست قبلاً برای پیام دیگری استفاده شده است.")
                if saved["delivery_status"] == "pending":
                    saved = await asyncio.to_thread(self.live_chat.finalize_delivery, saved["id"], "unknown",
                                                   error_code="telegram_interrupted_delivery")
                return saved
            # Resolve the destination from a known conversation, never from an
            # API-supplied recipient ID or a customer message.
            async with self._delivery_connection():
                await self._verify_conversation_bot(conversation)
                return await self._send_reserved(conversation, text.strip(), request_id, role="manager")

    async def check_manager_delivery(self, conversation_id, request_id):
        """Read/recover an existing request; this never initiates a delivery."""
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise ValueError("شناسهٔ یکتای ارسال معتبر نیست.")
        conversation = await self._conversation(conversation_id)
        async with self._chat_turn(int(conversation["chat_id"])):
            message = await asyncio.to_thread(self.live_chat.get_outgoing, request_id)
            if message is None:
                return {"message": None, "status": "not_started"}
            if message["conversation_id"] != conversation_id or message["role"] != "manager":
                raise ValueError("شناسهٔ درخواست مربوط به پیام مدیر در این گفت‌وگو نیست.")
            if message["delivery_status"] == "pending":
                # The chat lock waited for any active send in this runner. A
                # remaining reservation belongs to an interrupted attempt, and
                # cannot safely authorize another external call.
                message = await asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], "unknown",
                                                  error_code="telegram_interrupted_delivery")
            return {"message": message, "status": message["delivery_status"]}

    async def _send_reserved(self, conversation, text, request_id, *, role="bot", metadata=None, allowed=None):
        reservation = await asyncio.to_thread(self.live_chat.reserve_outgoing, conversation["id"], request_id, text,
                                              role=role, metadata=metadata)
        message = reservation["message"]
        if not reservation["created"]:
            # A previous interrupted process may have sent the pending request.
            # Do not turn uncertainty into a duplicate external message.
            if message["delivery_status"] == "pending":
                message = await asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], "unknown",
                                                  error_code="telegram_interrupted_delivery")
            return message
        message_ids = []
        try:
            if allowed is not None and not await asyncio.to_thread(allowed):
                return await asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], "failed",
                                               error_code="waitlist_no_longer_active")
            for start in range(0, len(text), 3800):
                response = await self._call("sendMessage", chat_id=int(conversation["chat_id"]), text=text[start:start + 3800])
                remote_id = self._message_id(response)
                if remote_id is None:
                    raise TelegramRequestError("sendMessage", 0)
                message_ids.append(remote_id)
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], "unknown",
                                 telegram_message_ids=message_ids, error_code="telegram_interrupted_delivery"))
            raise
        except Exception as exc:
            status, error_code = self._error_state(exc)
            if message_ids and status == "failed":
                error_code = "telegram_partial_delivery"
            result = await asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], status,
                                             telegram_message_ids=message_ids, error_code=error_code)
            if allowed is not None and error_code == "telegram_rate_limited":
                return dict(result, retry_after=getattr(exc, "retry_after", 0))
            return result
        return await asyncio.to_thread(self.live_chat.finalize_delivery, message["id"], "sent", telegram_message_ids=message_ids)

    async def set_chat_mode(self, conversation_id, mode, reason="manager", notify_customer=True):
        if mode not in {"auto", "manual"}:
            raise ValueError("حالت پاسخ‌گویی باید خودکار یا دستی باشد.")
        conversation = await self._conversation(conversation_id)
        async with self._chat_turn(int(conversation["chat_id"])):
            async with self._delivery_connection():
                conversation = await self._conversation(conversation_id)
                if int(conversation["bot_id"]) != self._configured_bot_id():
                    raise ValueError("این گفت‌وگو متعلق به بات تنظیم‌شده نیست.")
                changed = conversation["mode"] != mode
                conversation = await asyncio.to_thread(self.live_chat.set_mode, conversation_id, mode, reason=reason, source="manager")
                notification = None
                if changed and notify_customer:
                    notice = HANDOFF_NOTICE if mode == "manual" else "پاسخ‌گویی خودکار برای این گفت‌وگو دوباره فعال شد. می‌توانید دربارهٔ خدمات یا نوبت خود بپرسید."
                    try:
                        await self._verify_conversation_bot(conversation)
                    except Exception:
                        saved = await asyncio.to_thread(self.live_chat.reserve_outgoing, conversation["id"],
                                                        self._notice_id(conversation), notice, role="bot", metadata={"kind": "mode_notice"})
                        notification = await asyncio.to_thread(self.live_chat.finalize_delivery, saved["message"]["id"], "failed",
                                                              error_code="telegram_not_connected")
                    else:
                        notification = await self._send_reserved(conversation, notice, self._notice_id(conversation), metadata={"kind": "mode_notice"})
                return {"conversation": conversation, "notification": notification}

    @staticmethod
    def _notice_id(conversation):
        # set_mode creates an audit event. Its stable ID/time names exactly one
        # transition even when callers repeat a request after a lost response.
        marker = conversation.get("last_message_id") or conversation.get("mode_changed_at") or conversation.get("triage_after_id")
        return f"mode:{conversation['bot_id']}:{conversation['id']}:{conversation['mode']}:{marker}"

    async def _notice(self, conversation, text):
        async with self._delivery_connection():
            await self._verify_conversation_bot(conversation)
            return await self._send_reserved(conversation, text, self._notice_id(conversation), metadata={"kind": "mode_notice"})

    def status(self):
        return {"configured": bool(cfg(self.config, "telegram_token")), "running": bool(self._task and not self._task.done()), "username": self._username, "error": self._error, "started_at": self._started_at, "last_message_at": self._last_message_at, "mode": "polling", "source": cfg(self.config, "telegram_source"), "model": cfg(self.config, "consultation_model", "gpt-4.1-nano-2025-04-14"), "access": "public_private_chats", "max_concurrency": self._max_concurrency, "failed_deliveries": self._failed_deliveries, "last_delivery_error": self._last_delivery_error}

    async def _call(self, method, **payload):
        response = await self._http.post(method, json=payload)
        # Never propagate HTTP exception text: the URL contains the bot token.
        if response.status_code == 429:
            from .watch import provider_delay
            raise TelegramRequestError(method, 429, provider_delay(response))
        if response.status_code >= 400:
            raise TelegramRequestError(method, response.status_code)
        data = response.json()
        if not data.get("ok"):
            from .watch import provider_delay
            raise TelegramRequestError(method, data.get("error_code"), provider_delay(response))
        return data.get("result")

    async def start(self):
        async with self.connection_change():
            return await self._start_connection()

    async def _start_connection(self):
        async with self._lock:
            if self._task and not self._task.done():
                return self.status()
            # A polling task can finish after a 409 conflict while its HTTP
            # client is still alive. Dispose it before starting a replacement.
            if self._http is not None:
                await self._http.aclose()
                self._http = None
            self._task = None
            if cfg(self.config, "offline", False):
                raise ValueError("اتصال تلگرام در حالت آفلاین غیرفعال است.")
            token = cfg(self.config, "telegram_token")
            if not token:
                raise ValueError("توکن بات تلگرام تنظیم نشده است.")
            self._http = self._new_http()
            try:
                me = await self._call("getMe")
                webhook = await self._call("getWebhookInfo")
                if webhook.get("url"):
                    raise ValueError("این بات webhook فعال دارد. ابتدا اجرای قبلی را متوقف و webhook را در تنظیمات خودتان غیرفعال کنید.")
                self._username = me.get("username")
                self._bot_id = int(me["id"])
                self._identity_fingerprint = sha256(token.encode()).hexdigest()
                # Tokens can change in configuration. Keep the update cursor scoped
                # to the verified bot ID, never a shared old bot's cursor.
                self._cursor_key = f"telegram_polling:{self._bot_id}"
                self._error = None
                self._started_at = datetime.now(timezone.utc).isoformat()
                self._task = asyncio.create_task(self._poll(), name="salon-telegram")
            except Exception as exc:
                await self._http.aclose()
                self._http = None
                self._error = "راه‌اندازی تلگرام ناموفق بود؛ توکن، پراکسی یا اجرای هم‌زمان بات را بررسی کنید."
                if isinstance(exc, ValueError):
                    raise
                raise ValueError(self._error) from None
            return self.status()

    async def stop(self):
        async with self.connection_change():
            return await self._stop_connection()

    async def _stop_connection(self):
        async with self._lock:
            if self._task:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
                self._task = None
            if self._http:
                await self._http.aclose()
                self._http = None
            if self._answer_pool is not None:
                self._answer_pool.shutdown(wait=False)
                self._answer_pool = None
            return self.status()

    async def _poll(self):
        cursor = await asyncio.to_thread(self.assistant.store.get_session, self._cursor_key)
        offset = int(cursor.get("offset", 0))
        failures = 0
        while True:
            try:
                updates = await self._call("getUpdates", offset=offset, timeout=25, limit=100, allowed_updates=["message"])
                offset = await self._process_batch(updates, offset)
                failures, self._error = 0, None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                if isinstance(exc, TelegramRequestError) and exc.code == 409:
                    self._error = "نمونهٔ دیگری از همین بات فعال است. اجرای قبلی را متوقف و اتصال را دوباره فعال کنید."
                    return
                self._error = "ارتباط تلگرام قطع شده؛ تلاش برای اتصال مجدد ادامه دارد."
                await asyncio.sleep(min(2 ** min(failures, 5), 30))

    async def dispatch_alerts(self):
        """One pass over confirmed subscriptions of the currently verified bot."""
        from .watch import AvailabilityWatch
        if not self.status()['running'] or not self._bot_id or cfg(self.config, "offline", False) or self.live_chat is None:
            return 0
        if time.monotonic() < getattr(self, '_watch_paused_until', 0):
            return 0
        bot = self._bot_id
        ledger = AvailabilityWatch(self.assistant.store)
        prefix = f"tg:{bot}:"
        owners = await asyncio.to_thread(ledger.owners, prefix)
        if not owners:
            return 0
        if await asyncio.to_thread(self.assistant._calendar_enabled):
            if time.monotonic() < getattr(self, '_next_sync', 0):
                return 0
            self._next_sync = time.monotonic() + 60
            if not await asyncio.to_thread(self.assistant._sync_before_confirmation):
                return 0
        delivered = 0
        for owner in owners:
            uid = owner[len(prefix):]
            if not uid.isascii() or not uid.isdigit() or int(uid) <= 0:
                continue
            uid = int(uid)
            async with self._chat_turn(uid), self._delivery_connection():
                if not self.status()['running'] or self._bot_id != bot or cfg(self.config, 'offline', False):
                    break
                conv = await asyncio.to_thread(self.live_chat.get_by_chat, bot, uid)
                if not conv or conv['mode'] != 'auto' or conv['user_id'] != uid:
                    continue
                await self._verify_conversation_bot(conv)
                claim = await asyncio.to_thread(ledger.claim, owner)
                if not claim:
                    continue
                # A new attempt token is issued only after a definite rejection.
                # A missing receipt is ambiguous and must never trigger a resend.
                outcome, delay = 'unknown', 0
                try:
                    def still_allowed():
                        current = self.live_chat.get_by_chat(bot, uid)
                        return (current and current['mode'] == 'auto' and current['user_id'] == uid and
                                self._bot_id == bot and self.status()['running'] and
                                ledger.can_send(owner, claim['token']))

                    row = await self._send_reserved(conv, claim['message'], 'watch:' + claim['token'],
                                                    allowed=still_allowed)
                    outcome = row['delivery_status']
                    if outcome == 'failed' and row.get('error_code') == 'telegram_rate_limited':
                        outcome = 'retry'
                        delay = row.get('retry_after', 0)
                        self._watch_paused_until = time.monotonic() + delay
                    delivered += int(outcome == 'sent')
                finally:
                    await asyncio.shield(asyncio.to_thread(ledger.finish, claim['token'], outcome, retry_after=delay))
            if outcome == 'retry':
                break
        return delivered

    async def watch_loop(self):
        while True:
            try:
                await self.dispatch_alerts()
            except Exception:
                self._last_delivery_error = 'waitlist_scan_unavailable'
            await asyncio.sleep(10)

    def _delivery_key(self, update_id):
        if self._bot_id is None:
            raise RuntimeError("telegram_identity_not_verified")
        return f"telegram_delivery:bot-{self._bot_id}:{update_id}"

    async def _process_batch(self, updates, offset):
        """Process unrelated private users concurrently, preserving user order.

        A failed user group stops at its first failed update; other groups finish
        and retain their delivery receipts. The batch cursor advances only after
        every group succeeds, so retries skip receipts instead of losing updates.
        """
        if not isinstance(updates, list) or len(updates) > 100:
            raise RuntimeError("telegram_invalid_update_batch")
        ordered = []
        seen = set()
        for update in updates:
            if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                raise RuntimeError("telegram_invalid_update")
            update_id = update["update_id"]
            if update_id < offset:
                continue
            if update_id in seen:
                raise RuntimeError("telegram_duplicate_update_id")
            seen.add(update_id)
            ordered.append(update)
        if not ordered:
            return offset
        groups = {}
        for update in sorted(ordered, key=lambda item: item["update_id"]):
            message = update.get("message") or {}
            sender = message.get("from") or {}
            chat = message.get("chat") or {}
            # Telegram private chat IDs identify one person. Use sender identity
            # to preserve conversational order even if a malformed payload ever
            # claims a different private chat for the same sender.
            group = ("user", str(sender["id"])) if chat.get("type") == "private" and sender.get("id") else ("ignored", update["update_id"])
            groups.setdefault(group, []).append(update)
        semaphore = asyncio.Semaphore(self._max_concurrency)

        async def process_user(items):
            async with semaphore:
                for update in items:
                    key = self._delivery_key(update["update_id"])
                    delivery = await asyncio.to_thread(self.assistant.store.get_session, key)
                    # Adopt old username-scoped receipts on upgrade. All new
                    # receipts are bot-ID scoped and survive username changes.
                    if not delivery and self._username:
                        legacy_key = f"telegram_delivery:{self._username}:{update['update_id']}"
                        delivery = await asyncio.to_thread(self.assistant.store.get_session, legacy_key)
                        if delivery:
                            await asyncio.to_thread(self.assistant.store.set_session, key, delivery)
                    if not delivery.get("done"):
                        await self._handle_update(update, key, delivery)

        results = await asyncio.gather(*(process_user(items) for items in groups.values()), return_exceptions=True)
        failures = [result for result in results if isinstance(result, BaseException)]
        if failures:
            # Waiting for all groups avoids abandoned background sends while the
            # polling loop backs off. The error remains visible to that loop.
            raise failures[0]
        next_offset = max(item["update_id"] for item in ordered) + 1
        await asyncio.to_thread(self.assistant.store.set_session, self._cursor_key, {"offset": next_offset})
        return next_offset

    async def _handle_update(self, update, update_key, delivery):
        message = update.get("message", {})
        chat = message.get("chat", {})
        sender = message.get("from", {})
        if (chat.get("type") != "private" or sender.get("is_bot")
                or type(sender.get("id")) is not int or type(chat.get("id")) is not int
                or sender["id"] <= 0 or chat["id"] != sender["id"]):
            await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True})
            return
        async with self._chat_turn(chat["id"]):
            current = await asyncio.to_thread(self.assistant.store.get_session, update_key)
            if current:
                delivery = current
            if delivery.get("done"):
                return
            await self._handle_private_update(update, update_key, delivery)

    async def _recent(self, conversation):
        if not conversation:
            return []
        messages = await asyncio.to_thread(self.live_chat.recent_messages, conversation["id"], limit=16)
        boundary = conversation.get("triage_after_id") or 0
        return [item for item in messages if item["id"] > boundary]

    def _urgent_topic(self, text):
        consultation = getattr(self.assistant, "consultation", None)
        topic = consultation.health_topic(text) if consultation else None
        if topic in {"urgent_allergic_reaction", "urgent_eye_symptoms"}:
            return topic
        return None

    async def _handoff(self, conversation, decision):
        reasons = {
            "customer_requested_human": "مشتری درخواست گفت‌وگو با مسئول یا پشتیبان کرده است.",
            "service_complaint": "مشتری شکایت روشن و جدی دربارهٔ خدمات یا تجربهٔ خود مطرح کرده است.",
            "strong_frustration": "مشتری ناراحتی شدید خود را مستقیماً از خدمات یا پاسخ‌گویی این گفت‌وگو بیان کرده است.",
            "repeated_unhelpful_exchange": "مشتری بیش از یک بار اعلام کرده که پاسخ‌ها به سؤالش کمک نکرده‌اند.",
            "repeated_fallback": "دو پاسخ متوالی بات نتوانسته‌اند اطلاعات تأییدشده‌ای برای مشتری فراهم کنند.",
            "urgent_service_concern": "مشتری نشانه‌ای نیازمند ارزیابی فوری پزشکی گزارش کرده است؛ پیگیری سالن جای رسیدگی پزشکی را نمی‌گیرد.",
        }
        conversation = await asyncio.to_thread(self.live_chat.set_mode, conversation["id"], "manual",
                                              reason=decision.reason, source="automatic")
        conversation = await asyncio.to_thread(self.live_chat.flag_attention, conversation["id"], decision.reason,
                                              reasons.get(decision.reason, "درخواست بررسی توسط مسئول سالن"), evidence=decision.evidence,
                                              priority="high" if decision.reason in {"urgent_service_concern", "service_complaint", "strong_frustration"} else "normal",
                                              source="automatic")
        return conversation

    async def _assistant_response(self, text, sender_id):
        # Cancellation of a polling task must not release the chat lock while
        # its worker thread is still mutating the customer's booking state.
        # Blocking replies must leave the loop's shared executor free for
        # receipts and handoffs, including on one- and two-core machines.
        if self._answer_pool is None:
            self._answer_pool = ThreadPoolExecutor(max_workers=self._max_concurrency,
                                                   thread_name_prefix="telegram-answer")
        respond = partial(self.assistant.respond, text, f"telegram:{sender_id}",
                          role="customer", telegram_id=sender_id)
        with watch_route(f"tg:{self._bot_id}:{sender_id}" if self._bot_id else None):
            work = asyncio.get_running_loop().run_in_executor(self._answer_pool, copy_context().run, respond)
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            try:
                await work
            finally:
                raise

    async def _record_bot_part(self, conversation, update_id, part, text, status, *, remote_id=None, error_code=None):
        if not conversation:
            return
        saved = await asyncio.to_thread(self.live_chat.reserve_outgoing, conversation["id"],
                                       f"bot:{conversation['bot_id']}:{update_id}:part:{part}", text, role="bot",
                                       metadata={"update_id": update_id, "part": part})
        await asyncio.to_thread(self.live_chat.finalize_delivery, saved["message"]["id"], status,
                                telegram_message_ids=[remote_id] if remote_id is not None else [], error_code=error_code)

    async def _send_bot_part(self, conversation, chat_id, text, update_key, delivery, index):
        async with self._delivery_connection():
            if conversation:
                await self._verify_conversation_bot(conversation)
                delivery["sending_part"] = index
                # This internal marker precedes the external side effect; it is
                # not a visible assistant candidate in the manager's timeline.
                await asyncio.to_thread(self.assistant.store.set_session, update_key, delivery)
            return await self._call("sendMessage", chat_id=chat_id, text=text, reply_markup={
                "keyboard": [["خدمات", "رزرو"], ["نوبت‌های من", "انصراف"], ["راهنمایی و مشاوره", "پشتیبانی"]],
                "resize_keyboard": True, "is_persistent": True,
            })

    async def _handle_private_update(self, update, update_key, delivery):
        message, chat, sender = update["message"], update["message"]["chat"], update["message"]["from"]
        chat_id = chat["id"]
        text = message.get("text", "")
        text = text if isinstance(text, str) else ""
        caption = message.get("caption", "")
        caption = caption if isinstance(caption, str) else ""
        invitation = text.strip() if re.match(r"^/wait(?:@|\s|$)", text.strip(), re.I) else None
        if invitation:
            text = "درخواست فعال‌سازی اعلان پذیرش"
        if re.match(r"^/wait(?:@|\s|$)", caption.strip(), re.I):
            caption = "دعوت فهرست انتظار را فقط به صورت پیام متنی بفرستید."
        conversation = None
        if self.live_chat is not None:
            incoming = await asyncio.to_thread(self.live_chat.record_inbound, self._bot_id, chat_id, sender["id"],
                                              text if text.strip() else caption if caption.strip() else "[پیام بدون متن]",
                                              update_id=update["update_id"], telegram_message_id=message.get("message_id"),
                                              name=" ".join(str(sender.get(p) or "").strip() for p in ("first_name", "last_name")).strip(),
                                              username=str(sender.get("username") or ""),
                                              created_at=datetime.fromtimestamp(int(message.get("date", time.time())), timezone.utc).isoformat())
            conversation = incoming["conversation"]
            canonical_id = incoming["canonical_update_id"]
            if canonical_id != update["update_id"]:
                # A repeated Telegram message can arrive under another update
                # ID. Its original receipt owns both the assistant mutation and
                # delivery; merely deduplicating the inbox row is insufficient.
                canonical_key = self._delivery_key(canonical_id)
                canonical = await asyncio.to_thread(self.assistant.store.get_session, canonical_key)
                if not canonical.get("done"):
                    await self._handle_private_update({**update, "update_id": canonical_id}, canonical_key, canonical)
                await asyncio.to_thread(self.assistant.store.set_session, update_key,
                                        {"done": True, "duplicate_of": canonical_id})
                return
        # Old backlog should not result in unexpected replies on first activation.
        if time.time() - int(message.get("date", 0)) > 86400:
            await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True})
            return
        if conversation and delivery.get("handoff") and (
            conversation["mode"] != "manual" or
            (delivery.get("handoff_after_id") is not None and delivery["handoff_after_id"] != conversation.get("triage_after_id", 0))
        ):
            await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True, "suppressed": "obsolete_handoff_notice"})
            return
        if conversation and conversation["mode"] == "manual" and not delivery.get("handoff"):
            if normalize(text).lower().strip(' !؟?.،') in STOP:
                await self._assistant_response(text, sender["id"])
            marker, candidate = delivery.get("sending_part"), delivery.get("answer")
            if type(marker) is int and marker >= 0 and isinstance(candidate, str):
                prior = await asyncio.to_thread(self.live_chat.get_outgoing, f"bot:{conversation['bot_id']}:{update['update_id']}:part:{marker}")
                if prior is None or prior["delivery_status"] == "pending":
                    await self._record_bot_part(conversation, update["update_id"], marker, candidate[marker * 3800:(marker + 1) * 3800],
                                                "unknown", error_code="telegram_interrupted_delivery")
            await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True, "suppressed": "manual_mode"})
            return
        reply = delivery.get("answer")
        handoff = None
        if reply is None:
            if invitation and conversation and self._bot_id:
                from .watch_invites import redeem
                reply = await asyncio.to_thread(redeem, self.assistant.store, invitation,
                                                f"tg:{self._bot_id}:{sender['id']}")
            elif conversation and normalize(text).lower().strip(' !؟?.،') not in STOP:
                urgent = self._urgent_topic(text)
                handoff = detect_handoff(text, await self._recent(conversation), urgent_topic=urgent)
                if handoff:
                    # Locally reviewed medical guidance comes before a human
                    # support notice. No model or booking operation is involved.
                    reply = (self.assistant.consultation.cards[urgent]["answer"] + "\n\n" if urgent else "") + HANDOFF_NOTICE
                    conversation = await self._handoff(conversation, handoff)
            if reply is not None:
                pass
            elif not text.strip():
                reply = "لطفاً درخواستتان را به صورت متن بفرستید. برای شروع می‌توانید «خدمات» یا «رزرو» را انتخاب کنید."
            elif len(text) > 8000:
                reply = "پیام طولانی است؛ لطفاً آن را کوتاه‌تر بفرستید."
            else:
                now = time.monotonic()
                previous = self._rate.get(chat_id, 0)
                delay = self._min_user_interval - (now - previous)
                if delay > 0:
                    # Pace one person's messages without dropping them or
                    # delaying other private users in the same fetched batch.
                    await asyncio.sleep(delay)
                now = time.monotonic()
                self._rate[chat_id] = now
                if len(self._rate) > 5000:
                    self._rate = {k: v for k, v in self._rate.items() if now - v < 60}
                result = await self._assistant_response(text, sender["id"])
                reply = result["answer"]
            if not isinstance(reply, str) or not reply:
                raise RuntimeError("telegram_invalid_assistant_answer")
            delivery = {"answer": reply, "done": False, "next_part": 0, "handoff": bool(handoff),
                        "handoff_after_id": conversation.get("triage_after_id", 0) if handoff else None}
            await asyncio.to_thread(self.assistant.store.set_session, update_key, delivery)
        # Deliberately use plain text; document content cannot introduce Telegram HTML.
        parts = [reply[index:index + 3800] for index in range(0, len(reply), 3800)]
        next_part = delivery.get("next_part", 0)
        if type(next_part) is not int or not 0 <= next_part <= len(parts):
            raise RuntimeError("telegram_invalid_delivery_receipt")
        for index in range(next_part, len(parts)):
            if conversation:
                confirmed = await asyncio.to_thread(self.live_chat.get_outgoing, f"bot:{conversation['bot_id']}:{update['update_id']}:part:{index}")
                if confirmed and confirmed["delivery_status"] == "sent":
                    delivery = {"answer": reply, "done": False, "next_part": index + 1, "handoff": delivery.get("handoff", False),
                                "handoff_after_id": delivery.get("handoff_after_id")}
                    await asyncio.to_thread(self.assistant.store.set_session, update_key, delivery)
                    continue
                if confirmed and confirmed["delivery_status"] in {"unknown", "pending"}:
                    if confirmed["delivery_status"] == "pending":
                        await asyncio.to_thread(self.live_chat.finalize_delivery, confirmed["id"], "unknown", error_code="telegram_interrupted_delivery")
                    await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True, "unknown": True, "next_part": index})
                    return
                if delivery.get("sending_part") == index and not (confirmed and confirmed["delivery_status"] == "failed"):
                    # The prior process crossed the network boundary but did
                    # not commit a result. No delivery proof means uncertainty,
                    # including an SQLite failure immediately after a send.
                    await self._record_bot_part(conversation, update["update_id"], index, parts[index], "unknown",
                                                error_code="telegram_interrupted_delivery")
                    await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True, "unknown": True, "next_part": index})
                    return
            try:
                sent = await self._send_bot_part(conversation, chat_id, parts[index], update_key, delivery, index)
                if conversation and self._message_id(sent) is None:
                    raise TelegramRequestError("sendMessage", 0)
            except asyncio.CancelledError:
                if conversation:
                    await asyncio.shield(self._record_bot_part(conversation, update["update_id"], index, parts[index], "unknown",
                                                              error_code="telegram_interrupted_delivery"))
                    await asyncio.shield(asyncio.to_thread(self.assistant.store.set_session, update_key,
                                                          {"done": True, "unknown": True, "next_part": index}))
                raise
            except TelegramRequestError as error:
                status, error_code = self._error_state(error)
                await self._record_bot_part(conversation, update["update_id"], index, parts[index], status, error_code=error_code)
                if status == "unknown":
                    await asyncio.to_thread(self.assistant.store.set_session, update_key,
                                            {"done": True, "unknown": True, "next_part": index})
                    self._last_delivery_error = "وضعیت تحویل یک پیام مشخص نیست؛ برای جلوگیری از تکرار، ارسال خودکار دوباره انجام نشد."
                    return
                if error.method != "sendMessage" or error.code not in {400, 403}:
                    if conversation:
                        delivery.pop("sending_part", None)
                        await asyncio.to_thread(self.assistant.store.set_session, update_key, delivery)
                    raise
                # A rejected payload or blocked recipient cannot recover by
                # repeating the identical request. Finish this update so it
                # cannot hold the polling cursor and every later batch forever.
                if conversation:
                    await asyncio.to_thread(self.live_chat.flag_attention, conversation["id"], "delivery_failed",
                                            "یک پاسخ خودکار به مشتری تحویل نشد؛ پیام ناموفق را بررسی کنید.",
                                            evidence=error_code, source="automatic")
                await asyncio.to_thread(self.assistant.store.set_session, update_key,
                    {"done": True, "failed": True, "reason": error_code, "next_part": index})
                self._failed_deliveries += 1
                self._last_delivery_error = ("ارسال یک پاسخ ممکن نبود؛ مشتری دسترسی بات به گفت‌وگوی خصوصی را بسته است."
                                             if error.code == 403 else "تلگرام یک پاسخ را نپذیرفت؛ پیام ناموفق در چت‌های زنده نیاز به بررسی دارد.")
                return
            except Exception as error:
                import httpx
                ambiguous = bool(conversation) or isinstance(error, (httpx.TransportError, ValueError))
                await self._record_bot_part(conversation, update["update_id"], index, parts[index],
                                            "unknown" if ambiguous else "failed",
                                            error_code="telegram_delivery_unknown" if ambiguous else "telegram_send_failed")
                if ambiguous:
                    await asyncio.to_thread(self.assistant.store.set_session, update_key,
                                            {"done": True, "unknown": True, "next_part": index})
                    self._last_delivery_error = "وضعیت تحویل یک پیام مشخص نیست؛ ارسال خودکار دوباره انجام نشد."
                    return
                raise
            await self._record_bot_part(conversation, update["update_id"], index, parts[index], "sent", remote_id=self._message_id(sent))
            delivery = {"answer": reply, "done": False, "next_part": index + 1, "handoff": delivery.get("handoff", False),
                        "handoff_after_id": delivery.get("handoff_after_id")}
            await asyncio.to_thread(self.assistant.store.set_session, update_key, delivery)
        await asyncio.to_thread(self.assistant.store.set_session, update_key, {"done": True, "next_part": len(parts)})
        self._last_message_at = datetime.now(timezone.utc).isoformat()
        if conversation and not delivery.get("handoff"):
            # Only now can a fallback count as an actual bot response. If two
            # consecutive delivered responses failed to help, hand off at once.
            decision = detect_handoff("", await self._recent(conversation))
            if decision:
                conversation = await self._handoff(conversation, decision)
                await self._notice(conversation, HANDOFF_NOTICE)
