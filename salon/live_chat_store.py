"""Durable private Telegram inbox and human handoff, without network access.

The inbox owns its timeline rather than borrowing the assistant's rolling context.
A message reservation is not delivery evidence. Only the caller that performs the
Telegram request may finalize its outcome. Legacy assistant history stays unknown.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re

from .store import NotFound, StoreError


MAX_TELEGRAM_ID = 2**52 - 1


def _integer(value, label, *, zero=False):
    if type(value) is not int or not (0 if zero else 1) <= value <= MAX_TELEGRAM_ID:
        raise StoreError(f"{label} معتبر نیست.")
    return value


def _text(value, label, *, maximum=8000, empty=False):
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise StoreError(f"{label} معتبر نیست.")
    if not empty and not value.strip():
        raise StoreError(f"{label} نمی‌تواند خالی باشد.")
    return value


class LiveChatStore:
    """An inbox scoped by verified bot ID and positive private Telegram chat ID."""

    def __init__(self, store):
        self.store = store
        self._initialize()

    def _now(self):
        return self.store.now().astimezone(timezone.utc).isoformat(timespec="microseconds")

    def _initialize(self):
        # Individual execute calls preserve the enclosing atomic migration;
        # sqlite3.executescript would implicitly commit BEGIN IMMEDIATE.
        schema = (
            """CREATE TABLE IF NOT EXISTS live_chat_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id INTEGER NOT NULL CHECK(bot_id>=0),
                chat_id INTEGER NOT NULL CHECK(chat_id>0),
                user_id INTEGER NOT NULL CHECK(user_id=chat_id),
                name TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'auto' CHECK(mode IN ('auto','manual')),
                needs_attention INTEGER NOT NULL DEFAULT 0,
                reason_code TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
                evidence TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'normal' CHECK(priority IN ('normal','high')),
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                triage_after_id INTEGER NOT NULL DEFAULT 0,
                mode_changed_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(bot_id,chat_id))""",
            """CREATE TABLE IF NOT EXISTS live_chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES live_chat_conversations(id),
                role TEXT NOT NULL CHECK(role IN ('customer','bot','manager','system')),
                kind TEXT NOT NULL CHECK(kind IN ('message','note','event')),
                text TEXT NOT NULL,
                delivery_status TEXT CHECK(delivery_status IN ('pending','sent','failed','unknown')),
                request_id TEXT UNIQUE,
                inbound_update_id INTEGER,
                inbound_telegram_message_id INTEGER,
                legacy_message_id INTEGER UNIQUE,
                telegram_message_ids TEXT NOT NULL DEFAULT '[]',
                error_code TEXT,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(conversation_id,inbound_update_id),
                UNIQUE(conversation_id,inbound_telegram_message_id))""",
            "CREATE INDEX IF NOT EXISTS live_chat_timeline ON live_chat_messages(conversation_id,id)",
            "CREATE INDEX IF NOT EXISTS live_chat_unread ON live_chat_messages(conversation_id,role,id)",
            "CREATE INDEX IF NOT EXISTS live_chat_inbound_updates ON live_chat_messages(inbound_update_id,conversation_id)",
            """CREATE TABLE IF NOT EXISTS live_chat_inbound_receipts (
                bot_id INTEGER NOT NULL, update_id INTEGER NOT NULL,
                conversation_id INTEGER NOT NULL REFERENCES live_chat_conversations(id),
                message_id INTEGER NOT NULL REFERENCES live_chat_messages(id),
                PRIMARY KEY(bot_id,update_id)) WITHOUT ROWID""",
            "CREATE TABLE IF NOT EXISTS live_chat_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)",
        )
        with self.store.connection(write=True) as db:
            for statement in schema:
                db.execute(statement)
            if not db.execute("SELECT 1 FROM live_chat_meta WHERE key='legacy_import_v1'").fetchone():
                self._import_legacy(db)
                db.execute("INSERT INTO live_chat_meta(key,value) VALUES('legacy_import_v1',?)", (self._now(),))

    def _import_legacy(self, db):
        """Import the pre-upgrade snapshot once, leaving business/context rows intact."""
        rows = db.execute("""SELECT id,session_id,role,content,created_at FROM messages
            WHERE session_id LIKE 'customer:telegram:%' AND channel='telegram'
            ORDER BY id""").fetchall()
        conversations = {}
        for row in rows:
            match = re.fullmatch(r"customer:telegram:([1-9][0-9]{0,15})", row["session_id"])
            if not match or int(match[1]) > MAX_TELEGRAM_ID:
                continue
            chat_id = int(match[1])
            if chat_id not in conversations:
                customer = db.execute("SELECT name FROM customers WHERE telegram_id=?", (str(chat_id),)).fetchone()
                cursor = db.execute("""INSERT INTO live_chat_conversations
                    (bot_id,chat_id,user_id,name,created_at,updated_at) VALUES(0,?,?,?,?,?)""",
                    (chat_id, chat_id, customer["name"] if customer else "", row["created_at"], row["created_at"]))
                conversations[chat_id] = cursor.lastrowid
            conversation_id = conversations[chat_id]
            role = {"user": "customer", "assistant": "bot"}.get(row["role"], "system")
            message_id = self._insert_message(db, conversation_id, role, row["content"],
                kind="message" if role != "system" else "event",
                delivery_status="sent" if role == "customer" else "unknown" if role == "bot" else None,
                legacy_message_id=row["id"], created_at=row["created_at"],
                metadata={"legacy": True, "delivery_verified": False})
            # Historical messages should not masquerade as new unread requests.
            db.execute("UPDATE live_chat_conversations SET last_read_message_id=? WHERE id=?",
                       (message_id, conversation_id))

    def _insert_message(self, db, conversation_id, role, text, *, kind="message", delivery_status=None,
                        request_id=None, inbound_update_id=None, inbound_telegram_message_id=None,
                        legacy_message_id=None, metadata=None, created_at=None):
        stamp = created_at or self._now()
        cursor = db.execute("""INSERT INTO live_chat_messages
            (conversation_id,role,kind,text,delivery_status,request_id,inbound_update_id,
             inbound_telegram_message_id,legacy_message_id,metadata,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (conversation_id, role, kind, text, delivery_status, request_id, inbound_update_id,
             inbound_telegram_message_id, legacy_message_id, json.dumps(metadata or {}, ensure_ascii=False), stamp, stamp))
        db.execute("UPDATE live_chat_conversations SET updated_at=MAX(updated_at,?) WHERE id=?",
                   (stamp, conversation_id))
        return cursor.lastrowid

    @staticmethod
    def _message(row):
        if row is None:
            return None
        result = dict(row)
        result["metadata"] = json.loads(result["metadata"])
        result["telegram_message_ids"] = json.loads(result["telegram_message_ids"])
        # Storage references are implementation details, not new recipient IDs.
        result.pop("legacy_message_id", None)
        result.pop("inbound_update_id", None)
        result.pop("inbound_telegram_message_id", None)
        return result

    def _conversation(self, db, conversation_id):
        row = db.execute("SELECT * FROM live_chat_conversations WHERE id=?", (conversation_id,)).fetchone()
        if row is None:
            raise NotFound("گفت‌وگو پیدا نشد.")
        result = dict(row)
        result["needs_attention"] = bool(result["needs_attention"])
        result["can_send"] = result["bot_id"] > 0
        result["unread_count"] = db.execute("""SELECT COUNT(*) FROM live_chat_messages
            WHERE conversation_id=? AND role='customer' AND kind='message' AND id>?""",
            (conversation_id, result["last_read_message_id"])).fetchone()[0]
        result["last_message"] = self._message(db.execute("""SELECT * FROM live_chat_messages
            WHERE conversation_id=? ORDER BY id DESC LIMIT 1""", (conversation_id,)).fetchone())
        result["last_message_id"] = result["last_message"]["id"] if result["last_message"] else None
        return result

    def get_conversation(self, conversation_id):
        conversation_id = _integer(conversation_id, "شناسه گفت‌وگو")
        with self.store.connection() as db:
            return self._conversation(db, conversation_id)

    def get_by_chat(self, bot_id, chat_id):
        _integer(bot_id, "شناسه بات", zero=True)
        _integer(chat_id, "شناسه گفت‌وگوی تلگرام")
        with self.store.connection() as db:
            row = db.execute("SELECT id FROM live_chat_conversations WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone()
            return self._conversation(db, row["id"]) if row else None

    def record_inbound(self, bot_id, chat_id, user_id, text, *, update_id,
                       telegram_message_id=None, name="", username="", created_at=None):
        """Persist one message and return its original update ID for delivery reuse.

        The caller must pass verified metadata. ``canonical_update_id`` is an
        internal receipt key; it is deliberately absent from public messages.
        """
        _integer(bot_id, "شناسه بات")
        _integer(chat_id, "شناسه گفت‌وگوی تلگرام")
        _integer(user_id, "شناسه کاربر")
        _integer(update_id, "شناسه رویداد", zero=True)
        if user_id != chat_id:
            raise StoreError("فقط گفت‌وگوی خصوصی همان کاربر پذیرفته می‌شود.")
        if telegram_message_id is not None:
            _integer(telegram_message_id, "شناسه پیام تلگرام")
        text = _text(text, "متن پیام", maximum=50000)
        name = _text(name, "نام", maximum=256, empty=True)
        username = _text(username, "نام کاربری", maximum=64, empty=True)
        stamp = self._now()
        if created_at is not None:
            try:
                chosen = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(created_at)
                if chosen.tzinfo is None:
                    raise ValueError()
                stamp = chosen.astimezone(timezone.utc).isoformat(timespec="microseconds")
            except (TypeError, ValueError, OverflowError):
                raise StoreError("زمان پیام معتبر نیست.") from None
        with self.store.connection(write=True) as db:
            # Telegram update IDs are unique per bot, including across chats.
            prior = db.execute("""SELECT m.*,c.chat_id FROM live_chat_inbound_receipts r
                JOIN live_chat_messages m ON m.id=r.message_id
                JOIN live_chat_conversations c ON c.id=r.conversation_id
                WHERE r.bot_id=? AND r.update_id=?""", (bot_id, update_id)).fetchone()
            if prior:
                if prior["chat_id"] != chat_id or prior["text"] != text:
                    raise StoreError("شناسه رویداد قبلاً برای پیام دیگری ثبت شده است.")
                message = self._message(prior)
                message.pop("chat_id", None)
                return {"conversation": self._conversation(db, prior["conversation_id"]), "message": message,
                        "created": False, "canonical_update_id": prior["inbound_update_id"]}
            row = db.execute("SELECT id FROM live_chat_conversations WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone()
            if not row:
                legacy = db.execute("SELECT id FROM live_chat_conversations WHERE bot_id=0 AND chat_id=?", (chat_id,)).fetchone()
                if legacy:
                    db.execute("UPDATE live_chat_conversations SET bot_id=? WHERE id=?", (bot_id, legacy["id"]))
                    row = legacy
                else:
                    cursor = db.execute("""INSERT INTO live_chat_conversations
                        (bot_id,chat_id,user_id,name,username,created_at,updated_at) VALUES(?,?,?,?,?,?,?)""",
                        (bot_id, chat_id, user_id, name, username, stamp, stamp))
                    row = {"id": cursor.lastrowid}
            conversation_id = row["id"]
            if telegram_message_id is not None:
                prior = db.execute("""SELECT * FROM live_chat_messages
                    WHERE conversation_id=? AND inbound_telegram_message_id=?""", (conversation_id, telegram_message_id)).fetchone()
                if prior:
                    if prior["text"] != text:
                        raise StoreError("شناسه پیام تلگرام قبلاً برای متن دیگری ثبت شده است.")
                    db.execute("""INSERT INTO live_chat_inbound_receipts
                        (bot_id,update_id,conversation_id,message_id) VALUES(?,?,?,?)""",
                        (bot_id, update_id, conversation_id, prior["id"]))
                    return {"conversation": self._conversation(db, conversation_id), "message": self._message(prior),
                            "created": False, "canonical_update_id": prior["inbound_update_id"]}
            db.execute("""UPDATE live_chat_conversations SET name=?,username=?,updated_at=MAX(updated_at,?)
                WHERE id=?""", (name, username, stamp, conversation_id))
            message_id = self._insert_message(db, conversation_id, "customer", text, delivery_status="sent",
                inbound_update_id=update_id, inbound_telegram_message_id=telegram_message_id,
                metadata={"source": "telegram", "delivery_verified": True}, created_at=stamp)
            db.execute("""INSERT INTO live_chat_inbound_receipts
                (bot_id,update_id,conversation_id,message_id) VALUES(?,?,?,?)""",
                (bot_id, update_id, conversation_id, message_id))
            if telegram_message_id is not None:
                db.execute("UPDATE live_chat_messages SET telegram_message_ids=? WHERE id=?",
                           (json.dumps([telegram_message_id]), message_id))
            return {"conversation": self._conversation(db, conversation_id),
                    "message": self._message(db.execute("SELECT * FROM live_chat_messages WHERE id=?", (message_id,)).fetchone()),
                    "created": True, "canonical_update_id": update_id}

    def list_conversations(self, *, search="", mode=None, needs_attention=None, limit=100):
        _text(search, "جست‌وجو", maximum=256, empty=True)
        _integer(limit, "تعداد")
        if limit > 100:
            raise StoreError("حداکثر ۱۰۰ گفت‌وگو در هر صفحه قابل دریافت است.")
        clauses, parameters = [], []
        if mode is not None:
            if mode not in ("auto", "manual"):
                raise StoreError("حالت گفت‌وگو معتبر نیست.")
            clauses.append("mode=?")
            parameters.append(mode)
        if needs_attention is not None:
            if type(needs_attention) is not bool:
                raise StoreError("فیلتر رسیدگی معتبر نیست.")
            clauses.append("needs_attention=?")
            parameters.append(int(needs_attention))
        if search.strip():
            # Escape wildcard characters so a customer query means literal text.
            term = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("(name LIKE ? ESCAPE '\\' OR username LIKE ? ESCAPE '\\' OR CAST(chat_id AS TEXT) LIKE ? ESCAPE '\\')")
            parameters.extend(["%" + term + "%"] * 3)
        with self.store.connection() as db:
            rows = db.execute("SELECT id FROM live_chat_conversations" +
                (" WHERE " + " AND ".join(clauses) if clauses else "") +
                " ORDER BY needs_attention DESC,(priority='high') DESC,updated_at DESC,id DESC LIMIT ?",
                (*parameters, limit)).fetchall()
            return [self._conversation(db, row["id"]) for row in rows]

    def _customer_context(self, db, user_id):
        row = db.execute("SELECT id,name,phone FROM customers WHERE telegram_id=?", (str(user_id),)).fetchone()
        if row is None:
            return None, []
        customer = dict(row)
        visits = db.execute("""SELECT COUNT(*) AS count,MAX(start_at) AS latest FROM appointments
            WHERE customer_id=? AND status='completed'""", (customer["id"],)).fetchone()
        customer.update(visits_count=visits["count"], last_visit_at=self._local(visits["latest"]))
        appointments = [dict(item) for item in db.execute("""SELECT a.id,s.name AS service_name,
            a.start_at,a.end_at,a.status FROM appointments a JOIN services s ON s.id=a.service_id
            WHERE a.customer_id=? ORDER BY a.start_at DESC,a.id DESC LIMIT 3""", (customer["id"],)).fetchall()]
        for item in appointments:
            item["start_at"], item["end_at"] = self._local(item["start_at"]), self._local(item["end_at"])
        return customer, appointments

    def _local(self, stamp):
        return datetime.fromisoformat(stamp).astimezone(self.store.timezone).isoformat() if stamp else None

    def detail(self, conversation_id, *, after_id=None, before_id=None, limit=100):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _integer(limit, "تعداد")
        if limit > 100 or (after_id is not None and before_id is not None):
            raise StoreError("درخواست صفحه پیام‌ها معتبر نیست.")
        if after_id is not None:
            _integer(after_id, "شناسه پیام", zero=True)
        if before_id is not None:
            _integer(before_id, "شناسه پیام")
        with self.store.connection() as db:
            # One read transaction gives the page and unread marker one snapshot.
            db.execute("BEGIN")
            conversation = self._conversation(db, conversation_id)
            where, parameters = "conversation_id=?", [conversation_id]
            if after_id is not None:
                where += " AND id>?"
                parameters.append(after_id)
            if before_id is not None:
                where += " AND id<?"
                parameters.append(before_id)
            ascending = after_id is not None
            rows = db.execute("SELECT * FROM live_chat_messages WHERE " + where +
                (" ORDER BY id ASC" if ascending else " ORDER BY id DESC") + " LIMIT ?", (*parameters, limit + 1)).fetchall()
            has_more = len(rows) > limit
            messages = [self._message(row) for row in rows[:limit]]
            if not ascending:
                messages.reverse()
            updates = []
            if after_id is not None:
                updates = [self._message(row) for row in db.execute("""SELECT * FROM live_chat_messages
                    WHERE conversation_id=? AND kind='message' AND role IN ('bot','manager') AND id<=?
                    ORDER BY id DESC LIMIT 100""", (conversation_id, after_id)).fetchall()]
                updates.reverse()
            customer, appointments = self._customer_context(db, conversation["user_id"])
            return {"conversation": conversation, "messages": messages, "delivery_updates": updates,
                    "has_more": has_more, "before_id": messages[0]["id"] if messages else before_id,
                    "next_after_id": messages[-1]["id"] if messages else after_id or 0,
                    "customer": customer, "recent_appointments": appointments}

    def recent_messages(self, conversation_id, limit=12):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _integer(limit, "تعداد")
        if limit > 100:
            raise StoreError("حداکثر ۱۰۰ پیام قابل دریافت است.")
        with self.store.connection() as db:
            self._conversation(db, conversation_id)
            rows = db.execute("""SELECT * FROM live_chat_messages WHERE conversation_id=?
                AND kind='message' ORDER BY id DESC LIMIT ?""", (conversation_id, limit)).fetchall()
            return [self._message(row) for row in reversed(rows)]

    def mark_read(self, conversation_id, upto_message_id):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _integer(upto_message_id, "شناسه پیام", zero=True)
        with self.store.connection(write=True) as db:
            self._conversation(db, conversation_id)
            if upto_message_id and not db.execute("SELECT 1 FROM live_chat_messages WHERE id=? AND conversation_id=?",
                                                 (upto_message_id, conversation_id)).fetchone():
                raise StoreError("نشانگر خواندن باید مربوط به پیام همین گفت‌وگو باشد.")
            db.execute("UPDATE live_chat_conversations SET last_read_message_id=MAX(last_read_message_id,?) WHERE id=?",
                       (upto_message_id, conversation_id))
            return self._conversation(db, conversation_id)

    @staticmethod
    def _source(source):
        if source not in ("manager", "automatic"):
            raise StoreError("منبع تغییر معتبر نیست.")
        return source

    def set_mode(self, conversation_id, mode, *, reason="", source="manager"):
        _integer(conversation_id, "شناسه گفت‌وگو")
        if mode not in ("auto", "manual"):
            raise StoreError("حالت گفت‌وگو معتبر نیست.")
        _text(reason, "علت تغییر", maximum=2000, empty=True)
        self._source(source)
        with self.store.connection(write=True) as db:
            previous = self._conversation(db, conversation_id)
            if previous["mode"] == mode and not (mode == "auto" and previous["needs_attention"]):
                return previous
            stamp = self._now()
            event_id = self._insert_message(db, conversation_id, "system",
                "پاسخ‌گویی خودکار فعال شد." if mode == "auto" else "گفت‌وگو به پاسخ‌گویی مدیر منتقل شد.",
                kind="event", metadata={"event": "mode_changed", "source": source,
                    "from": previous["mode"], "to": mode, "reason": reason})
            db.execute("UPDATE live_chat_conversations SET mode=?,mode_changed_at=?,updated_at=? WHERE id=?",
                       (mode, stamp, stamp, conversation_id))
            if mode == "auto":
                db.execute("""UPDATE live_chat_conversations SET triage_after_id=?,needs_attention=0,
                    reason_code='',reason='',evidence='',priority='normal' WHERE id=?""", (event_id, conversation_id))
            return self._conversation(db, conversation_id)

    def flag_attention(self, conversation_id, reason_code, reason, *, priority="normal", evidence="", source="automatic"):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _text(reason_code, "کد دلیل", maximum=64)
        if not re.fullmatch(r"[a-z0-9_]+", reason_code):
            raise StoreError("کد دلیل معتبر نیست.")
        _text(reason, "دلیل رسیدگی", maximum=2000)
        _text(evidence, "شاهد رسیدگی", maximum=4000, empty=True)
        self._source(source)
        if priority not in ("normal", "high"):
            raise StoreError("اولویت معتبر نیست.")
        with self.store.connection(write=True) as db:
            previous = self._conversation(db, conversation_id)
            # An automatic lower-priority observation cannot erase a latched
            # human request or high-priority safety signal.
            if previous["needs_attention"] and (previous["priority"] == "high" or priority == "normal"):
                return previous
            self._insert_message(db, conversation_id, "system", reason, kind="event", metadata={
                "event": "attention_flagged", "source": source, "reason_code": reason_code,
                "evidence": evidence, "priority": priority})
            db.execute("""UPDATE live_chat_conversations SET needs_attention=1,reason_code=?,reason=?,
                evidence=?,priority=?,updated_at=? WHERE id=?""", (reason_code, reason, evidence, priority, self._now(), conversation_id))
            return self._conversation(db, conversation_id)

    def resolve_attention(self, conversation_id, *, reason="", source="manager"):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _text(reason, "توضیح رسیدگی", maximum=2000, empty=True)
        self._source(source)
        with self.store.connection(write=True) as db:
            previous = self._conversation(db, conversation_id)
            if not previous["needs_attention"]:
                return previous
            self._insert_message(db, conversation_id, "system", "درخواست رسیدگی بسته شد.", kind="event",
                metadata={"event": "attention_resolved", "source": source, "reason": reason,
                    "previous_reason_code": previous["reason_code"]})
            db.execute("""UPDATE live_chat_conversations SET needs_attention=0,reason_code='',reason='',
                evidence='',priority='normal',updated_at=? WHERE id=?""", (self._now(), conversation_id))
            return self._conversation(db, conversation_id)

    def add_note(self, conversation_id, text):
        _integer(conversation_id, "شناسه گفت‌وگو")
        _text(text, "یادداشت", maximum=8000)
        with self.store.connection(write=True) as db:
            self._conversation(db, conversation_id)
            message_id = self._insert_message(db, conversation_id, "manager", text, kind="note",
                                              metadata={"source": "manager", "internal": True})
            return self._message(db.execute("SELECT * FROM live_chat_messages WHERE id=?", (message_id,)).fetchone())

    def reserve_outgoing(self, conversation_id, request_id, text, *, role="manager", metadata=None):
        """Reserve once before manager send; duplicates never authorize a second send."""
        _integer(conversation_id, "شناسه گفت‌وگو")
        _text(request_id, "شناسه درخواست", maximum=200)
        _text(text, "متن پاسخ", maximum=50000)
        if role not in ("manager", "bot"):
            raise StoreError("نقش فرستنده معتبر نیست.")
        if metadata is not None and not isinstance(metadata, dict):
            raise StoreError("جزئیات پیام معتبر نیست.")
        try:
            encoded = json.dumps(metadata or {}, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise StoreError("جزئیات پیام معتبر نیست.") from None
        if len(encoded) > 8000:
            raise StoreError("جزئیات پیام بیش از حد طولانی است.")
        with self.store.connection(write=True) as db:
            conversation = self._conversation(db, conversation_id)
            if not conversation["can_send"]:
                raise StoreError("این سابقه هنوز به پیام دریافتی بات فعلی متصل نشده است؛ ارسال ممکن نیست.")
            prior = db.execute("SELECT * FROM live_chat_messages WHERE request_id=?", (request_id,)).fetchone()
            if prior:
                if (prior["conversation_id"], prior["role"], prior["text"]) != (conversation_id, role, text):
                    raise StoreError("شناسه درخواست قبلاً برای پاسخ دیگری استفاده شده است.")
                return {"conversation": conversation, "message": self._message(prior), "created": False}
            message_id = self._insert_message(db, conversation_id, role, text, delivery_status="pending",
                                              request_id=request_id, metadata=metadata)
            return {"conversation": self._conversation(db, conversation_id),
                    "message": self._message(db.execute("SELECT * FROM live_chat_messages WHERE id=?", (message_id,)).fetchone()),
                    "created": True}

    def get_outgoing(self, request_id):
        _text(request_id, "شناسه درخواست", maximum=200)
        with self.store.connection() as db:
            return self._message(db.execute("SELECT * FROM live_chat_messages WHERE request_id=?", (request_id,)).fetchone())

    def finalize_delivery(self, message_id, status, *, telegram_message_ids=None, error_code=None):
        _integer(message_id, "شناسه پیام")
        if status not in ("sent", "failed", "unknown"):
            raise StoreError("وضعیت تحویل معتبر نیست.")
        if telegram_message_ids is not None:
            if not isinstance(telegram_message_ids, (list, tuple)) or len(telegram_message_ids) > 100:
                raise StoreError("رسید پیام معتبر نیست.")
            for item in telegram_message_ids:
                _integer(item, "شناسه پیام تلگرام")
        if error_code is not None:
            error_code = str(error_code)
            if not re.fullmatch(r"[A-Za-z0-9_:-]{1,80}", error_code):
                raise StoreError("کد خطای تحویل معتبر نیست.")
        with self.store.connection(write=True) as db:
            row = db.execute("SELECT * FROM live_chat_messages WHERE id=?", (message_id,)).fetchone()
            if row is None:
                raise NotFound("پیام پیدا نشد.")
            if row["kind"] != "message" or row["role"] not in ("bot", "manager") or row["request_id"] is None:
                raise StoreError("این پیام درخواست ارسال قابل تأیید ندارد.")
            # A delayed failure must never overwrite confirmed delivery. A later
            # successful provider retry may resolve failed or unknown delivery.
            if row["delivery_status"] == "sent":
                return self._message(row)
            ids = list(dict.fromkeys([*json.loads(row["telegram_message_ids"]), *(telegram_message_ids or [])]))
            if len(ids) > 100:
                raise StoreError("تعداد رسیدهای پیام معتبر نیست.")
            final_error = None if status == "sent" else error_code
            if row["delivery_status"] == status and json.loads(row["telegram_message_ids"]) == ids and row["error_code"] == final_error:
                return self._message(row)
            stamp = self._now()
            db.execute("""UPDATE live_chat_messages SET delivery_status=?,telegram_message_ids=?,
                error_code=?,updated_at=? WHERE id=?""", (status, json.dumps(ids), final_error, stamp, message_id))
            db.execute("UPDATE live_chat_conversations SET updated_at=MAX(updated_at,?) WHERE id=?",
                       (stamp, row["conversation_id"]))
            return self._message(db.execute("SELECT * FROM live_chat_messages WHERE id=?", (message_id,)).fetchone())

    def counts(self):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute("""SELECT COUNT(*) AS total,
                COALESCE(SUM(mode='manual'),0) AS manual,
                COALESCE(SUM(needs_attention),0) AS needs_attention,
                COALESCE(SUM(needs_attention=1 AND priority='high'),0) AS high_priority
                FROM live_chat_conversations""").fetchone()
            result = dict(row)
            unread = db.execute("""SELECT COUNT(*) AS messages,COUNT(DISTINCT c.id) AS conversations
                FROM live_chat_conversations c JOIN live_chat_messages m ON m.conversation_id=c.id
                WHERE m.role='customer' AND m.kind='message' AND m.id>c.last_read_message_id""").fetchone()
            result.update(unread_messages=unread["messages"], unread_conversations=unread["conversations"])
            result["pending_deliveries"] = db.execute("""SELECT COUNT(*) FROM live_chat_messages
                WHERE delivery_status='pending' AND kind='message' AND role IN ('bot','manager')""").fetchone()[0]
            return result
