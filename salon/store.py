"""Persistent salon facts, never model-generated business statistics.

All timestamps are stored in UTC and converted to the configured salon timezone
at the boundary. A transaction and database triggers protect slot reservations
across threads/processes; external calendar conflicts remain a separate concern.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import uuid
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class StoreError(ValueError):
    """A safe validation error that can be shown to the manager."""


class SlotUnavailable(StoreError):
    pass


class ServiceChanged(StoreError):
    """The service differs from the offering the customer reviewed."""


class StaffSelectionRequired(StoreError):
    """A restricted service needs an explicitly selected qualified colleague."""


class NotFound(StoreError):
    pass


class PermissionDenied(StoreError):
    """An operator cannot modify this committed record."""


DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
ACTIVE_STATUSES = ("scheduled", "confirmed", "arrived")
STATUSES = (*ACTIVE_STATUSES, "completed", "cancelled", "no_show")
BLOCKING_STATUSES = (*ACTIVE_STATUSES, "completed")


# Serialize WAL open/close across Store instances on Windows, separately from
# writers. Holding the lifecycle lock during a write would also block readers
# that are entitled to read the last committed snapshot.
_DATABASE_LOCKS = WeakValueDictionary()
_DATABASE_LOCKS_GUARD = threading.Lock()


def _database_connection_lock(path, *, uri=False, role="lifecycle"):
    identity = (role, "uri", path) if uri else (role, "file", os.path.normcase(str(Path(path).resolve())))
    with _DATABASE_LOCKS_GUARD:
        lock = _DATABASE_LOCKS.get(identity)
        if lock is None:
            lock = threading.RLock()
            _DATABASE_LOCKS[identity] = lock
        return lock


def normalize_text(value: str) -> str:
    return " ".join(str(value).translate(DIGITS).replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").split())


def normalize_phone(value: str) -> str:
    value = normalize_text(value)
    if not value:
        return ""
    if not re.fullmatch(r"\+?[0-9 ()-]+", value):
        raise StoreError("شماره تماس معتبر نیست.")
    value = re.sub(r"[ ()-]", "", value)
    if value.startswith("0098"):
        value = "+98" + value[4:]
    if value.startswith("09") and len(value) == 11:
        value = "+98" + value[1:]
    if not 9 <= len(value.lstrip("+")) <= 15:
        raise StoreError("شماره تماس باید بین ۹ تا ۱۵ رقم باشد.")
    return value


def get_timezone(name: str = "Asia/Tehran"):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Modern Iran is permanently UTC+03:30. Windows needs tzdata for historic
        # DST; fail explicitly rather than silently miscount historical dates.
        raise StoreError("داده منطقه زمانی نصب نیست؛ وابستگی tzdata را نصب کنید.") from None


def resolve_date(value: str | date | None = None, *, now: datetime | None = None,
                 timezone_name: str = "Asia/Tehran") -> date:
    tz = get_timezone(timezone_name)
    now = now or datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    today = now.astimezone(tz).date()
    if value is None:
        return today
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=tz)).astimezone(tz).date()
    if isinstance(value, date):
        return value
    text = normalize_text(value).lower()
    offsets = {"امروز": 0, "today": 0, "فردا": 1, "tomorrow": 1,
               "پس فردا": 2, "پسفردا": 2, "دیروز": -1, "yesterday": -1}
    if text in offsets:
        return today + timedelta(days=offsets[text])
    try:
        chosen = date.fromisoformat(text.replace("/", "-"))
        if chosen.year < 1700:
            raise StoreError("این تاریخ شمسی است؛ از انتخابگر تاریخ یا «امروز» و «فردا» استفاده کنید.")
        return chosen
    except (ValueError, TypeError):
        raise StoreError("تاریخ معتبر نیست؛ «امروز»، «فردا» یا تاریخ میلادی YYYY-MM-DD بنویسید.") from None


DEFAULT_SETTINGS = {
    "salon_name": "سالن زیبایی شما", "phone": "", "address": "",
    "opening_time": "09:00", "closing_time": "20:00",
    "work_days": [0, 1, 2, 3, 5, 6], "slot_step_minutes": 30,
    "booking_max_days": 60, "currency": "تومان", "timezone": "Asia/Tehran",
    "booking_policy": "رزرو فقط پس از تأیید مشخصات و ثبت نهایی قطعی است.",
    "cancellation_policy": "برای تغییر یا لغو نوبت با پذیرش هماهنگ کنید.",
    "business_hours_confirmed": False,
}

DEFAULT_SERVICES = (
    ("haircut", "کوتاهی و براشینگ", 60, "خدمات مو"),
    ("hair_color", "رنگ و لایت مو", 180, "خدمات مو"),
    ("nails", "مانیکور و خدمات ناخن", 90, "خدمات ناخن"),
    ("facial", "پاکسازی و مراقبت پوست", 60, "مراقبت پوست"),
    ("makeup", "میکاپ", 90, "آرایش"),
)


class Store:
    def __init__(self, path: str | Path, timezone_name: str = "Asia/Tehran"):
        self.path = str(path)
        self.timezone_name = timezone_name
        self.timezone = get_timezone(timezone_name)
        self._keeper = None
        self._uri = self.path == ":memory:"
        if self._uri:
            self.path = "file:salon-" + uuid.uuid4().hex + "?mode=memory&cache=shared"
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._transaction = threading.local()
        self._connection_lock = _database_connection_lock(self.path, uri=self._uri)
        self._write_lock = _database_connection_lock(self.path, uri=self._uri, role="writer")
        with self._write_lock:
            if self._uri:
                self._keeper = sqlite3.connect(self.path, uri=True)
            self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15, uri=self._uri)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=15000")
            if not self._uri:
                # SQLite opens WAL lazily on the first database read. Do that
                # while the lifecycle lock still excludes the last connection's
                # checkpoint/close, then release the read before yielding.
                connection.execute("PRAGMA schema_version").fetchone()
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def connection(self, write: bool = False):
        try:
            with self._scoped_connection(write) as db:
                yield db
        except sqlite3.IntegrityError as error:
            if "staff_eligibility" in str(error):
                raise StaffSelectionRequired("برای این خدمت یک همکار فعال از متخصص‌های مجاز انتخاب کنید.") from None
            if "closure_overlap" in str(error):
                raise SlotUnavailable("این بازه با نوبت ثبت‌شده تداخل دارد؛ ابتدا نوبت‌ها را بررسی و جابه‌جا کنید.") from None
            if "slot_overlap" in str(error):
                raise SlotUnavailable("این زمان با نوبت دیگری تداخل دارد؛ زمان دیگری انتخاب کنید.") from None
            raise StoreError("این اطلاعات با یک رکورد موجود تداخل دارد یا معتبر نیست.") from None

    @contextmanager
    def _scoped_connection(self, write):
        current = getattr(self._transaction, "connection", None)
        if current is not None:
            if not current.in_transaction:
                raise StoreError("تراکنش قبلی قطع شد. دوباره تلاش کنید.")
            if not write:
                yield current
                return
            # SQLite resolves repeated names to the innermost active savepoint.
            # A caught inner error must not leave a partial update in the parent.
            current.execute("SAVEPOINT salon_write")
            try:
                yield current
            except BaseException:
                if current.in_transaction:
                    current.execute("ROLLBACK TO salon_write")
                    current.execute("RELEASE salon_write")
                raise
            else:
                current.execute("RELEASE salon_write")
            return
        # A queued file writer keeps a warmed, idle handle while waiting its
        # turn. This avoids checkpointing and recreating WAL between successive
        # writers. Shared in-memory databases cannot use WAL snapshots.
        with self._write_lock if self._uri else nullcontext():
            with self._connection_lock:
                connection = self._connect()
            try:
                if not write:
                    yield connection
                    return
                with self._write_lock:
                    try:
                        connection.execute("BEGIN IMMEDIATE")
                        self._transaction.connection = connection
                        try:
                            yield connection
                        finally:
                            del self._transaction.connection
                        connection.commit()
                    except BaseException:
                        connection.rollback()
                        raise
            finally:
                with self._connection_lock:
                    connection.close()

    @contextmanager
    def atomic(self):
        """Share this thread's write transaction, nesting via savepoints."""
        with self.connection(write=True):
            yield

    def _initialize(self):
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS services (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
                    duration_minutes INTEGER NOT NULL CHECK(duration_minutes BETWEEN 5 AND 720),
                    price_toman INTEGER CHECK(price_toman IS NULL OR price_toman >= 0),
                    description TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
                    is_default INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS staff (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS customers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                    phone TEXT NOT NULL DEFAULT '', telegram_id TEXT UNIQUE,
                    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS unique_customer_phone ON customers(phone) WHERE phone != '';
                CREATE TABLE IF NOT EXISTS appointments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL REFERENCES customers(id),
                    service_id TEXT NOT NULL REFERENCES services(id), staff_id TEXT REFERENCES staff(id),
                    start_at TEXT NOT NULL, end_at TEXT NOT NULL CHECK(end_at > start_at),
                    status TEXT NOT NULL CHECK(status IN ('scheduled','confirmed','arrived','completed','cancelled','no_show')),
                    price_toman INTEGER CHECK(price_toman IS NULL OR price_toman >= 0),
                    paid_amount_toman INTEGER CHECK(paid_amount_toman IS NULL OR paid_amount_toman >= 0),
                    notes TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'dashboard',
                    idempotency_key TEXT UNIQUE, external_id TEXT UNIQUE,
                    calendar_sync_status TEXT NOT NULL DEFAULT 'local',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS appointment_times ON appointments(start_at,end_at,status);
                CREATE INDEX IF NOT EXISTS appointment_customer ON appointments(customer_id,start_at);
                CREATE TABLE IF NOT EXISTS calendar_blocks (
                    external_id TEXT PRIMARY KEY, start_at TEXT NOT NULL, end_at TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT 'رویداد تقویم', updated_at TEXT NOT NULL,
                    CHECK(end_at > start_at));
                CREATE TABLE IF NOT EXISTS desk_closures (
                    id TEXT PRIMARY KEY, start_at TEXT NOT NULL, end_at TEXT NOT NULL,
                    title TEXT NOT NULL, staff_id TEXT REFERENCES staff(id),
                    idempotency_key TEXT NOT NULL UNIQUE, request_fingerprint TEXT NOT NULL,
                    created_by TEXT NOT NULL, created_at TEXT NOT NULL, deleted_at TEXT,
                    CHECK(end_at > start_at));
                CREATE INDEX IF NOT EXISTS desk_closure_times ON desk_closures(start_at,end_at,staff_id);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user','assistant','system','tool')),
                    content TEXT NOT NULL, channel TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS session_messages ON messages(session_id,id);
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
            """)
            # Refresh constraints atomically when an existing runtime database
            # is reopened after an application update.
            db.execute("BEGIN IMMEDIATE")
            if 'deleted_at' not in {row[1] for row in db.execute('PRAGMA table_info(desk_closures)')}:
                db.execute('ALTER TABLE desk_closures ADD COLUMN deleted_at TEXT')
            for table in ('services', 'appointments'):
                if 'buffer_after_minutes' not in {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN buffer_after_minutes INTEGER NOT NULL DEFAULT 0 CHECK(buffer_after_minutes BETWEEN 0 AND 240)')
            db.execute('''CREATE TABLE IF NOT EXISTS service_staff (
                service_id TEXT NOT NULL REFERENCES services(id), staff_id TEXT NOT NULL REFERENCES staff(id),
                PRIMARY KEY(service_id,staff_id))''')
            for operation in ("INSERT", "UPDATE"):
                changed = ("" if operation == "INSERT" else
                    " AND (OLD.status NOT IN ('scheduled','confirmed','arrived','completed')"
                    " OR OLD.start_at != NEW.start_at OR OLD.end_at != NEW.end_at"
                    " OR OLD.staff_id IS NOT NEW.staff_id OR OLD.customer_id != NEW.customer_id"
                    " OR OLD.service_id != NEW.service_id OR OLD.buffer_after_minutes != NEW.buffer_after_minutes)")
                db.execute(f"DROP TRIGGER IF EXISTS no_slot_overlap_{operation.lower()}")
                db.execute(f"""CREATE TRIGGER no_slot_overlap_{operation.lower()}
                    BEFORE {operation} ON appointments
                    WHEN NEW.status IN ('scheduled','confirmed','arrived','completed'){changed}
                    BEGIN
                      SELECT RAISE(ABORT, 'staff_eligibility') WHERE EXISTS (
                        SELECT 1 FROM service_staff ss WHERE ss.service_id=NEW.service_id)
                        AND NOT EXISTS (SELECT 1 FROM service_staff ss JOIN staff st ON st.id=ss.staff_id
                          WHERE ss.service_id=NEW.service_id AND ss.staff_id=NEW.staff_id AND st.active=1);
                      SELECT RAISE(ABORT, 'slot_overlap') WHERE EXISTS (
                        SELECT 1 FROM appointments a WHERE a.id != COALESCE(NEW.id,-1)
                        AND a.status IN ('scheduled','confirmed','arrived','completed')
                        AND unixepoch(a.start_at) < unixepoch(NEW.end_at) + NEW.buffer_after_minutes * 60
                        AND unixepoch(a.end_at) + a.buffer_after_minutes * 60 > unixepoch(NEW.start_at)
                        AND (a.staff_id IS NULL OR NEW.staff_id IS NULL OR a.staff_id = NEW.staff_id
                             OR a.customer_id = NEW.customer_id));
                      SELECT RAISE(ABORT, 'slot_overlap') WHERE EXISTS (
                        SELECT 1 FROM calendar_blocks b WHERE unixepoch(b.start_at) < unixepoch(NEW.end_at) + NEW.buffer_after_minutes * 60
                        AND b.end_at > NEW.start_at AND b.external_id != COALESCE(NEW.external_id,''));
                      SELECT RAISE(ABORT, 'slot_overlap') WHERE EXISTS (
                        SELECT 1 FROM desk_closures b WHERE b.deleted_at IS NULL AND unixepoch(b.start_at) < unixepoch(NEW.end_at) + NEW.buffer_after_minutes * 60 AND b.end_at > NEW.start_at
                        AND (b.staff_id IS NULL OR NEW.staff_id IS NULL OR b.staff_id = NEW.staff_id));
                    END""")
            # Both directions are protected inside SQLite, including independent
            # processes: a closure cannot silently cancel an existing booking.
            for operation in ("INSERT", "UPDATE"):
                db.execute(f"DROP TRIGGER IF EXISTS desk_closure_guard_{operation.lower()}")
                db.execute(f"""CREATE TRIGGER desk_closure_guard_{operation.lower()}
                    BEFORE {operation} ON desk_closures WHEN NEW.deleted_at IS NULL BEGIN
                      SELECT RAISE(ABORT, 'closure_overlap') WHERE EXISTS (
                        SELECT 1 FROM appointments a WHERE a.status IN ('scheduled','confirmed','arrived','completed')
                        AND a.start_at < NEW.end_at AND unixepoch(a.end_at) + a.buffer_after_minutes * 60 > unixepoch(NEW.start_at)
                        AND (a.staff_id IS NULL OR NEW.staff_id IS NULL OR a.staff_id = NEW.staff_id));
                    END""")
            db.commit()
        with self.connection(write=True) as db:
            for key, value in {**DEFAULT_SETTINGS, "timezone": self.timezone_name}.items():
                db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))
            db.execute("INSERT OR IGNORE INTO settings VALUES ('instance_id',?)", (json.dumps(uuid.uuid4().hex),))
            # The flag ensures deleted/disabled initial catalog choices are not resurrected.
            if not db.execute("SELECT 1 FROM settings WHERE key='catalog_initialized'").fetchone():
                for sid, name, duration, category in DEFAULT_SERVICES:
                    db.execute("INSERT OR IGNORE INTO services(id,name,duration_minutes,category,is_default) VALUES (?,?,?,?,1)",
                               (sid, name, duration, category))
                db.execute("INSERT INTO settings VALUES ('catalog_initialized','true')")

    def now(self):
        return datetime.now(self.timezone)

    def _utc(self, value: str | datetime):
        try:
            instant = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).translate(DIGITS).replace("Z", "+00:00"))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=self.timezone)
            return instant.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (ValueError, TypeError, OverflowError):
            raise StoreError("تاریخ یا ساعت نوبت معتبر نیست.") from None

    def _day(self, value=None):
        return resolve_date(value, now=self.now(), timezone_name=self.timezone_name)

    def _bounds(self, value=None):
        day = self._day(value)
        return (self._utc(datetime.combine(day, time.min, self.timezone)),
                self._utc(datetime.combine(day + timedelta(days=1), time.min, self.timezone)))

    def settings(self):
        with self.connection() as db:
            return {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT key,value FROM settings")}

    def validate_settings(self, changes: dict):
        allowed = set(DEFAULT_SETTINGS) - {"timezone", "currency"}
        if any(key not in allowed for key in changes):
            raise StoreError("یکی از تنظیمات قابل تغییر نیست.")
        values = {**self.settings(), **changes}
        try:
            for key in ("opening_time", "closing_time"):
                if not isinstance(values[key], str):
                    raise ValueError
                clock = values[key].translate(DIGITS).strip()
                if not re.fullmatch(r"[0-9]{2}:[0-9]{2}(?::00)?", clock):
                    raise ValueError
                values[key] = time.fromisoformat(clock).strftime("%H:%M")
            opening = time.fromisoformat(values["opening_time"])
            closing = time.fromisoformat(values["closing_time"])
            if opening >= closing:
                raise ValueError
            if not isinstance(values["work_days"], list) or not values["work_days"] or any(type(v) is not int or not 0 <= v <= 6 for v in values["work_days"]):
                raise ValueError
            if type(values["slot_step_minutes"]) is not int or not 5 <= values["slot_step_minutes"] <= 120:
                raise ValueError
            if type(values["booking_max_days"]) is not int or not 1 <= values["booking_max_days"] <= 365:
                raise ValueError
            if type(values["business_hours_confirmed"]) is not bool:
                raise ValueError
            for key in ("salon_name", "phone", "address", "booking_policy", "cancellation_policy"):
                if not isinstance(values[key], str) or len(values[key]) > 2000:
                    raise ValueError
            if not values["salon_name"].strip():
                raise ValueError
        except (ValueError, TypeError):
            raise StoreError("تنظیمات ساعت کاری، روزها یا اطلاعات سالن معتبر نیست.") from None
        return values

    def update_settings(self, changes: dict):
        with self.connection(write=True) as db:
            # A second manager may edit the other half of a time window.
            # Validate the combined settings while this writer owns the ledger.
            values = self.validate_settings(changes)
            for key in changes:
                db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(values[key], ensure_ascii=False)))
        return self.settings()

    @staticmethod
    def _name(value, label="نام"):
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise StoreError(f"{label} باید بین ۱ تا ۲۰۰ نویسه باشد.")
        return value.strip()

    @staticmethod
    def _amount(value):
        if value in (None, ""):
            return None
        if isinstance(value, bool):
            raise StoreError("مبلغ معتبر نیست.")
        text = str(value).translate(DIGITS).replace(",", "").replace("٬", "")
        if not text.isdecimal() or not 0 <= int(text) <= 1_000_000_000_000:
            raise StoreError("مبلغ باید عدد صحیح و نامنفی به تومان باشد.")
        return int(text)

    def list_services(self, active_only: bool = False):
        with self.connection() as db:
            rows = db.execute("SELECT * FROM services" + (" WHERE active=1" if active_only else "") + " ORDER BY rowid").fetchall()
            return [{**dict(row), "active": bool(row["active"]), "is_default": bool(row["is_default"]),
                     "allowed_staff_ids": self._allowed_staff(db, row['id'])} for row in rows]

    @staticmethod
    def _allowed_staff(db, service_id):
        return [row[0] for row in db.execute('SELECT staff_id FROM service_staff WHERE service_id=? ORDER BY staff_id', (service_id,))]

    def _validate_service_staff(self, db, service_id, staff_id):
        allowed = self._allowed_staff(db, service_id)
        if allowed and (not staff_id or str(staff_id) not in allowed):
            raise StaffSelectionRequired("برای این خدمت یک همکار از متخصص‌های مجاز انتخاب کنید.")
        if staff_id and not db.execute('SELECT 1 FROM staff WHERE id=? AND active=1', (staff_id,)).fetchone():
            raise NotFound("همکار فعال پیدا نشد.")

    def upsert_service(self, data: dict):
        sid = str(data.get("id") or uuid.uuid4().hex)
        with self.connection(write=True) as db:
            old = db.execute("SELECT * FROM services WHERE id=?", (sid,)).fetchone()
            values = {"category": "", "description": "", "active": True, "price_toman": None,
                      "buffer_after_minutes": 0, "allowed_staff_ids": self._allowed_staff(db, sid),
                      **(dict(old) if old else {}), **data}
            name = self._name(values.get("name"), "نام خدمت")
            try:
                duration = int(str(values.get("duration_minutes", 60)).translate(DIGITS))
                if not 5 <= duration <= 720:
                    raise ValueError
            except (TypeError, ValueError):
                raise StoreError("مدت خدمت باید بین ۵ تا ۷۲۰ دقیقه باشد.") from None
            buffer = values['buffer_after_minutes']
            if type(buffer) is not int or not 0 <= buffer <= 240:
                raise StoreError('زمان آماده‌سازی بعد از خدمت باید عدد صحیح بین صفر تا ۲۴۰ دقیقه باشد.')
            allowed = values['allowed_staff_ids']
            if not isinstance(allowed, list) or len(allowed) > 200 or any(not isinstance(item, str) or not item for item in allowed):
                raise StoreError('فهرست متخصص‌های مجاز معتبر نیست.')
            allowed = sorted(set(allowed))
            for staff_id in allowed:
                if not db.execute('SELECT 1 FROM staff WHERE id=?', (staff_id,)).fetchone():
                    raise NotFound('یکی از متخصص‌های انتخاب‌شده پیدا نشد.')
            price = self._amount(values.get("price_toman"))
            db.execute("""INSERT INTO services(id,name,category,duration_minutes,price_toman,description,active,is_default,buffer_after_minutes)
                VALUES (?,?,?,?,?,?,?,0,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, category=excluded.category,
                duration_minutes=excluded.duration_minutes,price_toman=excluded.price_toman,
                description=excluded.description,active=excluded.active,is_default=0,buffer_after_minutes=excluded.buffer_after_minutes""",
                (sid, name, str(values["category"])[:200], duration, price, str(values["description"])[:4000], int(bool(values["active"])), buffer))
            db.execute('DELETE FROM service_staff WHERE service_id=?', (sid,))
            db.executemany('INSERT INTO service_staff(service_id,staff_id) VALUES (?,?)', [(sid, staff_id) for staff_id in allowed])
        return next(item for item in self.list_services() if item["id"] == sid)

    def list_staff(self, active_only=False):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM staff" + (" WHERE active=1" if active_only else "") + " ORDER BY name")]

    def upsert_staff(self, data: dict):
        sid = str(data.get("id") or uuid.uuid4().hex)
        with self.connection(write=True) as db:
            db.execute("""INSERT INTO staff(id,name,role,active) VALUES (?,?,?,?) ON CONFLICT(id)
                DO UPDATE SET name=excluded.name,role=excluded.role,active=excluded.active""",
                (sid, self._name(data.get("name")), str(data.get("role", ""))[:200], int(bool(data.get("active", True)))))
        return next(item for item in self.list_staff() if item["id"] == sid)

    def upsert_customer(self, name: str, phone: str = "", telegram_id=None, notes: str = "", *, customer_id=None):
        name = self._name(name)
        phone = normalize_phone(phone)
        tid = str(telegram_id) if telegram_id is not None else None
        now = self._utc(self.now())
        with self.connection(write=True) as db:
            existing = None
            if customer_id is not None:
                existing = db.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
                if not existing:
                    raise NotFound("مشتری پیدا نشد.")
            elif tid:
                existing = db.execute("SELECT * FROM customers WHERE telegram_id=?", (tid,)).fetchone()
            if not existing and phone:
                existing = db.execute("SELECT * FROM customers WHERE phone=?", (phone,)).fetchone()
                if existing and tid and existing["telegram_id"] != tid:
                    raise StoreError("این شماره به مشتری دیگری متصل است؛ با پذیرش تماس بگیرید.")
            if existing:
                cid = existing["id"]
                db.execute("UPDATE customers SET name=?,phone=?,telegram_id=?,notes=?,updated_at=? WHERE id=?",
                           (name, phone or existing["phone"], tid or existing["telegram_id"], str(notes)[:4000] or existing["notes"], now, cid))
            else:
                cid = db.execute("INSERT INTO customers(name,phone,telegram_id,notes,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                                 (name, phone, tid, str(notes)[:4000], now, now)).lastrowid
            return dict(db.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone())

    def get_customer(self, customer_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        if not row:
            raise NotFound("مشتری پیدا نشد.")
        return dict(row)

    def get_customer_by_telegram(self, telegram_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM customers WHERE telegram_id=?", (str(telegram_id),)).fetchone()
        return dict(row) if row else None

    def list_customers(self, search: str = "", limit: int = 200):
        with self.connection() as db:
            rows = db.execute("""SELECT c.*, COUNT(a.id) AS appointments_count,
                SUM(CASE WHEN a.status='completed' THEN 1 ELSE 0 END) AS visits_count,
                MAX(CASE WHEN a.status='completed' THEN a.start_at END) AS last_visit_at,
                COALESCE(SUM(CASE WHEN a.status='completed' THEN a.paid_amount_toman ELSE 0 END),0) AS total_paid_toman
                FROM customers c LEFT JOIN appointments a ON a.customer_id=c.id
                GROUP BY c.id ORDER BY c.updated_at DESC""").fetchall()
        query = normalize_text(search).lower()
        return [dict(row) for row in rows if not query or query in normalize_text(row["name"] + " " + row["phone"]).lower()][:max(1, min(int(limit), 1000))]

    _SELECT_APPOINTMENT = """SELECT a.*,c.name AS customer_name,c.phone AS customer_phone,
        c.telegram_id,s.name AS service_name,s.category AS service_category,
        s.duration_minutes,st.name AS staff_name FROM appointments a
        JOIN customers c ON c.id=a.customer_id JOIN services s ON s.id=a.service_id
        LEFT JOIN staff st ON st.id=a.staff_id"""

    def _appointment_dict(self, row):
        item = dict(row)
        # Catalog edits affect new bookings. The stored interval remains the
        # source of truth for an existing reservation and its displayed length.
        minutes = (datetime.fromisoformat(item["end_at"]) - datetime.fromisoformat(item["start_at"])).total_seconds() / 60
        item["duration_minutes"] = int(minutes) if minutes.is_integer() else minutes
        for key in ("start_at", "end_at"):
            item[key + "_utc"] = item[key]
            item[key] = datetime.fromisoformat(item[key]).astimezone(self.timezone).isoformat(timespec="seconds")
        item['occupied_until'] = (datetime.fromisoformat(item['end_at']) + timedelta(minutes=item['buffer_after_minutes'])).isoformat(timespec='seconds')
        item["date"] = item["start_at"][:10]
        item["time"] = item["start_at"][11:16]
        return item

    def get_appointment(self, appointment_id):
        with self.connection() as db:
            row = db.execute(self._SELECT_APPOINTMENT + " WHERE a.id=?", (appointment_id,)).fetchone()
        if not row:
            raise NotFound("نوبت پیدا نشد.")
        return self._appointment_dict(row)

    def get_appointment_by_idempotency(self, idempotency_key):
        """Recover a committed request without replaying booking side effects."""
        if not idempotency_key:
            return None
        with self.connection() as db:
            row = db.execute(self._SELECT_APPOINTMENT + " WHERE a.idempotency_key=?",
                             (str(idempotency_key),)).fetchone()
        return self._appointment_dict(row) if row else None

    def list_appointments(self, day=None, *, start_date=None, end_date=None, status=None, customer_id=None, limit=500):
        clauses, parameters = [], []
        if day is not None:
            lower, upper = self._bounds(day)
            clauses.extend(["a.start_at>=?", "a.start_at<?"])
            parameters.extend([lower, upper])
        else:
            if start_date is not None:
                clauses.append("a.start_at>=?")
                parameters.append(self._bounds(start_date)[0])
            if end_date is not None:
                clauses.append("a.start_at<?")
                parameters.append(self._bounds(end_date)[1])
        if status:
            if status not in STATUSES:
                raise StoreError("وضعیت نوبت معتبر نیست.")
            clauses.append("a.status=?")
            parameters.append(status)
        if customer_id is not None:
            clauses.append("a.customer_id=?")
            parameters.append(customer_id)
        query = self._SELECT_APPOINTMENT + (" WHERE " + " AND ".join(clauses) if clauses else "")
        with self.connection() as db:
            rows = db.execute(query + " ORDER BY a.start_at,a.id LIMIT ?", (*parameters, max(1, min(int(limit), 2000)))).fetchall()
        return [self._appointment_dict(row) for row in rows]

    def _validate_window(self, start_at, end_at, *, allow_past=False):
        start = datetime.fromisoformat(start_at).astimezone(self.timezone)
        end = datetime.fromisoformat(end_at).astimezone(self.timezone)
        if end <= start:
            raise StoreError("زمان پایان باید بعد از شروع باشد.")
        settings = self.settings()
        if allow_past:
            return
        now = self.now()
        if start <= now or start.date() > now.date() + timedelta(days=settings["booking_max_days"]):
            raise StoreError("نوبت باید در آینده و در بازه مجاز رزرو باشد.")
        opening = datetime.combine(start.date(), time.fromisoformat(settings["opening_time"]), self.timezone)
        closing = datetime.combine(start.date(), time.fromisoformat(settings["closing_time"]), self.timezone)
        if start.weekday() not in settings["work_days"] or start < opening or end > closing:
            raise StoreError("این نوبت خارج از روز یا ساعت کاری سالن است.")

    def create_appointment(self, customer_id, service_id, start_at, staff_id=None, notes="", source="dashboard",
                           idempotency_key=None, allow_past=False, *, status="confirmed", price_toman=None, paid_amount_toman=None,
                           expected_service=None):
        if status not in STATUSES:
            raise StoreError("وضعیت نوبت معتبر نیست.")
        start = self._utc(start_at)
        staff_id = str(staff_id) if staff_id not in (None, '') else None
        if status in ("arrived", "completed", "no_show") and datetime.fromisoformat(start) > self.now():
            raise StoreError("برای نوبت آینده نمی‌توان حضور، اتمام یا عدم حضور ثبت کرد.")
        with self.connection(write=True) as db:
            if idempotency_key:
                old = db.execute("SELECT * FROM appointments WHERE idempotency_key=?", (str(idempotency_key),)).fetchone()
                if old:
                    if (old["customer_id"] != int(customer_id) or old["service_id"] != str(service_id)
                            or old["start_at"] != start or old["staff_id"] != staff_id):
                        raise StoreError("این شناسه رزرو قبلاً برای مشخصات دیگری استفاده شده است.")
                    return self._appointment_dict(db.execute(self._SELECT_APPOINTMENT + " WHERE a.id=?", (old["id"],)).fetchone())
            service = db.execute("SELECT * FROM services WHERE id=? AND active=1", (service_id,)).fetchone()
            if not service:
                raise NotFound("خدمت فعال پیدا نشد.")
            if expected_service is not None:
                reviewed_fields = {"name", "duration_minutes", "price_toman"}
                capacity_fields = {'buffer_after_minutes', 'allowed_staff_ids'}
                if not isinstance(expected_service, dict) or set(expected_service) not in (reviewed_fields, reviewed_fields | capacity_fields):
                    raise StoreError("مشخصات خدمت تأییدشده معتبر نیست.")
                current = {**dict(service), 'allowed_staff_ids': self._allowed_staff(db, service_id)}
                if any(expected_service[key] != current[key] for key in expected_service):
                    raise ServiceChanged("مشخصات خدمت تغییر کرده است؛ لطفاً جزئیات تازه را دوباره تأیید کنید.")
            if not db.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone():
                raise NotFound("مشتری پیدا نشد.")
            self._validate_service_staff(db, service_id, staff_id)
            end = self._utc(datetime.fromisoformat(start) + timedelta(minutes=service["duration_minutes"]))
            occupied_end = self._utc(datetime.fromisoformat(end) + timedelta(minutes=service['buffer_after_minutes']))
            self._validate_window(start, occupied_end, allow_past=allow_past)
            now = self._utc(self.now())
            aid = db.execute("""INSERT INTO appointments(customer_id,service_id,staff_id,start_at,end_at,status,
                price_toman,paid_amount_toman,notes,source,idempotency_key,created_at,updated_at,buffer_after_minutes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (customer_id, service_id, staff_id or None, start, end, status,
                service["price_toman"] if price_toman is None else self._amount(price_toman), self._amount(paid_amount_toman),
                str(notes)[:4000], str(source)[:50], str(idempotency_key) if idempotency_key else None, now, now, service['buffer_after_minutes'])).lastrowid
        return self.get_appointment(aid)

    def update_appointment(self, appointment_id, *, operator_role=None, **changes):
        allowed = {"start_at", "service_id", "staff_id", "status", "notes", "price_toman", "paid_amount_toman"}
        if not changes or set(changes) - allowed:
            raise StoreError("فیلدهای تغییر نوبت معتبر نیستند.")
        with self.connection(write=True) as db:
            row = db.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone()
            if not row:
                raise NotFound("نوبت پیدا نشد.")
            values = {**dict(row), **changes}
            values['staff_id'] = str(values['staff_id']) if values['staff_id'] not in (None, '') else None
            if operator_role == 'receptionist' and (row['status'] == 'completed' or (row['paid_amount_toman'] or 0) > 0):
                raise PermissionDenied('اصلاح نوبت انجام‌شده یا دارای پرداخت فقط در دسترس مدیر است.')
            if values["status"] not in STATUSES:
                raise StoreError("وضعیت نوبت معتبر نیست.")
            if "start_at" in changes or "service_id" in changes:
                service = db.execute("SELECT * FROM services WHERE id=? AND active=1", (values["service_id"],)).fetchone()
                if not service:
                    raise NotFound("خدمت فعال پیدا نشد.")
                values["start_at"] = self._utc(values["start_at"])
                duration = (timedelta(minutes=service["duration_minutes"]) if "service_id" in changes
                            else datetime.fromisoformat(row["end_at"]) - datetime.fromisoformat(row["start_at"]))
                values["end_at"] = self._utc(datetime.fromisoformat(values["start_at"]) + duration)
                if 'service_id' in changes:
                    values['buffer_after_minutes'] = service['buffer_after_minutes']
                occupied_end = self._utc(datetime.fromisoformat(values['end_at']) + timedelta(minutes=values['buffer_after_minutes']))
                self._validate_window(values["start_at"], occupied_end)
                if "service_id" in changes and "price_toman" not in changes:
                    values["price_toman"] = service["price_toman"]
            reactivating = values['status'] in BLOCKING_STATUSES and row['status'] not in BLOCKING_STATUSES
            if reactivating or {'start_at', 'service_id', 'staff_id'} & changes.keys():
                self._validate_service_staff(db, values['service_id'], values['staff_id'])
                if reactivating:
                    if not db.execute('SELECT 1 FROM services WHERE id=? AND active=1', (values['service_id'],)).fetchone():
                        raise NotFound('خدمت فعال پیدا نشد.')
                    occupied_end = self._utc(datetime.fromisoformat(values['end_at']) + timedelta(minutes=values['buffer_after_minutes']))
                    self._validate_window(values['start_at'], occupied_end, allow_past=datetime.fromisoformat(values['start_at']) <= self.now())
            # Completed/arrived are facts about attendance, never inferred from the clock.
            if values["status"] in ("arrived", "completed", "no_show") and datetime.fromisoformat(values["start_at"]) > self.now():
                raise StoreError("برای نوبت آینده نمی‌توان حضور، اتمام یا عدم حضور ثبت کرد.")
            db.execute("""UPDATE appointments SET start_at=?,end_at=?,service_id=?,staff_id=?,status=?,notes=?,
                price_toman=?,paid_amount_toman=?,updated_at=?,calendar_sync_status=?,buffer_after_minutes=? WHERE id=?""",
                (values["start_at"], values["end_at"], values["service_id"], values["staff_id"] or None, values["status"],
                 str(values["notes"])[:4000], self._amount(values["price_toman"]), self._amount(values["paid_amount_toman"]),
                 self._utc(self.now()), "pending" if row["external_id"] else row["calendar_sync_status"], values['buffer_after_minutes'], appointment_id))
        return self.get_appointment(appointment_id)

    def cancel_appointment(self, appointment_id):
        # Keep the status check and mutation in the same writer transaction.
        # Otherwise a concurrent recorded visit can be erased after this check.
        with self.connection(write=True) as db:
            appointment = db.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone()
            if not appointment:
                raise NotFound("نوبت پیدا نشد.")
            if appointment["status"] == "completed":
                raise StoreError("نوبت انجام‌شده را نمی‌توان لغو کرد؛ وضعیت را از مدیریت اصلاح کنید.")
            db.execute("""UPDATE appointments SET status='cancelled',updated_at=?,calendar_sync_status=? WHERE id=?""",
                       (self._utc(self.now()), "pending" if appointment["external_id"] else appointment["calendar_sync_status"],
                        appointment_id))
            return self._appointment_dict(db.execute(self._SELECT_APPOINTMENT + " WHERE a.id=?", (appointment_id,)).fetchone())

    def available_slots(self, day, service_id, staff_id=None, *, appointment_id=None):
        chosen = self._day(day)
        settings = self.settings()
        now = self.now()
        if chosen < now.date() or chosen > now.date() + timedelta(days=settings["booking_max_days"]) or chosen.weekday() not in settings["work_days"]:
            return []
        service = next((item for item in self.list_services(True) if item["id"] == service_id), None)
        if not service:
            raise NotFound("خدمت فعال پیدا نشد.")
        duration = timedelta(minutes=service["duration_minutes"])
        buffer = timedelta(minutes=service['buffer_after_minutes'])
        staff_id = str(staff_id) if staff_id not in (None, '') else None
        if appointment_id is not None:
            existing = self.get_appointment(appointment_id)
            if str(existing['service_id']) != str(service_id):
                raise StoreError("خدمت نوبت انتخاب‌شده با درخواست زمان آزاد یکسان نیست.")
            duration = datetime.fromisoformat(existing['end_at']) - datetime.fromisoformat(existing['start_at'])
            buffer = timedelta(minutes=existing['buffer_after_minutes'])
        cursor = datetime.combine(chosen, time.fromisoformat(settings["opening_time"]), self.timezone)
        closing = datetime.combine(chosen, time.fromisoformat(settings["closing_time"]), self.timezone)
        lower, upper = self._bounds(chosen)
        with self.connection() as db:
            self._validate_service_staff(db, service_id, staff_id)
            busy = db.execute("""SELECT start_at,end_at,buffer_after_minutes FROM appointments WHERE start_at<? AND unixepoch(end_at)+buffer_after_minutes*60>unixepoch(?)
                AND status IN ('scheduled','confirmed','arrived','completed')
                AND (? IS NULL OR id<>?)
                AND (staff_id IS NULL OR ? IS NULL OR staff_id=?)
                UNION ALL SELECT start_at,end_at,0 FROM calendar_blocks WHERE start_at<? AND end_at>?
                UNION ALL SELECT start_at,end_at,0 FROM desk_closures WHERE deleted_at IS NULL AND start_at<? AND end_at>?
                AND (staff_id IS NULL OR ? IS NULL OR staff_id=?)""",
                (upper, lower, appointment_id, appointment_id, staff_id, staff_id, upper, lower, upper, lower, staff_id, staff_id)).fetchall()
        result = []
        busy = [(datetime.fromisoformat(item['start_at']), datetime.fromisoformat(item['end_at']) + timedelta(minutes=item['buffer_after_minutes'])) for item in busy]
        while cursor + duration + buffer <= closing:
            end = cursor + duration
            occupied_until = end + buffer
            if cursor > now and not any(cursor < busy_end and occupied_until > busy_start for busy_start, busy_end in busy):
                result.append({"start_at": cursor.isoformat(timespec="seconds"), "end_at": end.isoformat(timespec="seconds"),
                               "start": cursor.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
                               "occupied_until": occupied_until.isoformat(timespec='seconds'), 'buffer_after_minutes': int(buffer.total_seconds() // 60),
                               "time": cursor.strftime("%H:%M"), "staff_id": staff_id, "service_id": service_id})
            cursor += timedelta(minutes=settings["slot_step_minutes"])
        return result

    def daily_stats(self, day=None):
        chosen = self._day(day)
        lower, upper = self._bounds(chosen)
        with self.connection() as db:
            row = db.execute("""SELECT COUNT(*) AS total_appointments,
                COALESCE(SUM(status IN ('scheduled','confirmed','arrived')),0) AS reserved,
                COALESCE(SUM(status='completed'),0) AS completed,
                COALESCE(SUM(status='cancelled'),0) AS cancelled,
                COALESCE(SUM(status='no_show'),0) AS no_show,
                COUNT(DISTINCT CASE WHEN status='completed' THEN customer_id END) AS completed_customers,
                COUNT(DISTINCT CASE WHEN status IN ('scheduled','confirmed','arrived') THEN customer_id END) AS reserved_customers,
                COUNT(DISTINCT CASE WHEN status IN ('arrived','completed') THEN customer_id END) AS attended_customers,
                COALESCE(SUM(CASE WHEN status='completed' THEN paid_amount_toman ELSE 0 END),0) AS revenue_toman,
                COALESCE(SUM(status='completed' AND paid_amount_toman IS NULL),0) AS payments_unrecorded,
                COALESCE(SUM(CASE WHEN status IN ('scheduled','confirmed','arrived') THEN price_toman ELSE 0 END),0) AS expected_revenue_toman,
                COALESCE(SUM(status IN ('scheduled','confirmed','arrived') AND price_toman IS NULL),0) AS prices_unset
                FROM appointments WHERE start_at>=? AND start_at<?""", (lower, upper)).fetchone()
        return {"date": chosen.isoformat(), **dict(row)}

    def _report_bounds(self, start_date=None, end_date=None):
        """Inclusive local dates with optional open bounds, normalized once."""
        start = self._day(start_date) if start_date is not None else None
        end = self._day(end_date) if end_date is not None else None
        if start is not None and end is not None and end < start:
            raise StoreError("تاریخ پایان گزارش باید برابر یا بعد از تاریخ شروع باشد.")
        try:
            lower = self._bounds(start)[0] if start is not None else None
            upper = self._bounds(end)[1] if end is not None else None
        except (ValueError, OverflowError):
            raise StoreError("بازه تاریخ گزارش معتبر نیست.") from None
        return start, end, lower, upper

    def report_stats(self, start_date=None, end_date=None):
        """Exact range statistics; customers are distinct across the whole range.

        Unlike a UI appointment list this aggregate has no row limit. An omitted
        bound is open, so tomorrow onward and all-history reports stay truthful.
        Revenue has the same recorded-payment semantics as ``daily_stats``.
        """
        start, end, lower, upper = self._report_bounds(start_date, end_date)
        conditions, parameters = [], []
        if lower is not None:
            conditions.append("start_at>=?")
            parameters.append(lower)
        if upper is not None:
            conditions.append("start_at<?")
            parameters.append(upper)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.connection() as db:
            row = db.execute("""SELECT COUNT(*) AS total_appointments,
                COALESCE(SUM(status IN ('scheduled','confirmed','arrived')),0) AS reserved,
                COALESCE(SUM(status='completed'),0) AS completed,
                COALESCE(SUM(status='cancelled'),0) AS cancelled,
                COALESCE(SUM(status='no_show'),0) AS no_show,
                COUNT(DISTINCT CASE WHEN status='completed' THEN customer_id END) AS completed_customers,
                COUNT(DISTINCT CASE WHEN status IN ('scheduled','confirmed','arrived') THEN customer_id END) AS reserved_customers,
                COUNT(DISTINCT CASE WHEN status IN ('arrived','completed') THEN customer_id END) AS attended_customers,
                COALESCE(SUM(CASE WHEN status='completed' THEN paid_amount_toman ELSE 0 END),0) AS revenue_toman,
                COALESCE(SUM(status='completed' AND paid_amount_toman IS NULL),0) AS payments_unrecorded,
                COALESCE(SUM(CASE WHEN status IN ('scheduled','confirmed','arrived') THEN price_toman ELSE 0 END),0) AS expected_revenue_toman,
                COALESCE(SUM(status IN ('scheduled','confirmed','arrived') AND price_toman IS NULL),0) AS prices_unset
                FROM appointments""" + where, parameters).fetchone()
        return {"start_date": start.isoformat() if start else None, "end_date": end.isoformat() if end else None,
                "timezone": self.timezone_name, **dict(row)}

    def range_stats(self, start_date=None, end_date=None):
        """Compatibility spelling for callers describing a bounded report."""
        return self.report_stats(start_date, end_date)

    def report_appointments(self, start_date=None, end_date=None, *, statuses=ACTIVE_STATUSES, limit=5):
        """Small report detail list, filtering status before applying the limit."""
        _, _, lower, upper = self._report_bounds(start_date, end_date)
        if type(limit) is not int or not 1 <= limit <= 2000:
            raise StoreError("تعداد نوبت‌های گزارش باید بین ۱ تا ۲۰۰۰ باشد.")
        if statuses is not None and not isinstance(statuses, (str, tuple, list, set, frozenset)):
            raise StoreError("وضعیت نوبت در گزارش معتبر نیست.")
        selected = (statuses,) if isinstance(statuses, str) else tuple(statuses) if statuses is not None else None
        if selected is not None and (not selected or len(selected) > len(STATUSES) or any(status not in STATUSES for status in selected)):
            raise StoreError("وضعیت نوبت در گزارش معتبر نیست.")
        conditions, parameters = [], []
        if lower is not None:
            conditions.append("a.start_at>=?")
            parameters.append(lower)
        if upper is not None:
            conditions.append("a.start_at<?")
            parameters.append(upper)
        if selected is not None:
            conditions.append("a.status IN (" + ",".join("?" for _ in selected) + ")")
            parameters.extend(selected)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.connection() as db:
            rows = db.execute(self._SELECT_APPOINTMENT + where + " ORDER BY a.start_at,a.id LIMIT ?", (*parameters, limit)).fetchall()
        return [self._appointment_dict(row) for row in rows]

    def overview(self, day=None):
        chosen = self._day(day)
        today = self.daily_stats(chosen)
        tomorrow = self.daily_stats(chosen + timedelta(days=1))
        trend = [self.daily_stats(chosen - timedelta(days=offset)) for offset in range(6, -1, -1)]
        with self.connection() as db:
            customer_count = db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
            conversations = db.execute("SELECT COUNT(DISTINCT session_id) FROM messages WHERE channel='telegram'").fetchone()[0]
            calendar_blocks = db.execute("SELECT COUNT(*) FROM calendar_blocks").fetchone()[0]
        return {"date": chosen.isoformat(), "timezone": self.timezone_name, "today": today, "tomorrow": tomorrow,
                "trend": trend, "customers_total": customer_count, "telegram_conversations": conversations,
                "appointments": self.list_appointments(chosen), "calendar_blocks_count": calendar_blocks,
                "source": "sqlite", "generated_at": self.now().isoformat(timespec="seconds"),
                "definitions": {"attended_customers": "مشتریان یکتا با وضعیت رسیده یا انجام‌شده",
                    "reserved": "نوبت‌های در انتظار، تأییدشده یا رسیده؛ بدون لغوشده‌ها",
                    "revenue_toman": "مبالغ پرداخت ثبت‌شده برای نوبت‌های انجام‌شده در روز انتخابی"}}

    def add_message(self, session_id, role, content, channel="telegram"):
        if role not in ("user", "assistant", "system", "tool") or not isinstance(content, str):
            raise StoreError("پیام معتبر نیست.")
        session_id = str(session_id)
        if not session_id or len(session_id) > 200 or len(content) > 50000:
            raise StoreError("پیام یا شناسه گفتگو بیش از حد طولانی است.")
        with self.connection(write=True) as db:
            mid = db.execute("INSERT INTO messages(session_id,role,content,channel,created_at) VALUES (?,?,?,?,?)",
                             (session_id, role, content, str(channel)[:30], self._utc(self.now()))).lastrowid
            # Explicit bounded raw memory. Verified booking state is separate.
            db.execute("DELETE FROM messages WHERE session_id=? AND id NOT IN (SELECT id FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 400)",
                       (session_id, session_id))
        return mid

    def get_messages(self, session_id, limit=20):
        with self.connection() as db:
            rows = db.execute("SELECT * FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                              (str(session_id), max(1, min(int(limit), 400)))).fetchall()
        return [dict(row) for row in reversed(rows)]

    def get_session(self, session_id):
        with self.connection() as db:
            row = db.execute("SELECT state FROM sessions WHERE id=?", (str(session_id),)).fetchone()
        return json.loads(row["state"]) if row else {}

    def set_session(self, session_id, state: dict):
        if not isinstance(state, dict):
            raise StoreError("وضعیت گفتگو معتبر نیست.")
        raw = json.dumps(state, ensure_ascii=False)
        if len(raw) > 100000:
            raise StoreError("وضعیت گفتگو بیش از حد طولانی است.")
        with self.connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)", (str(session_id), raw, self._utc(self.now())))
        return state

    def list_conversations(self, limit=100):
        with self.connection() as db:
            rows = db.execute("""SELECT m.session_id,m.channel,m.content AS last_message,m.created_at,
                (SELECT COUNT(*) FROM messages n WHERE n.session_id=m.session_id) AS message_count
                FROM messages m WHERE m.id IN (SELECT MAX(id) FROM messages GROUP BY session_id)
                ORDER BY m.id DESC LIMIT ?""", (max(1, min(int(limit), 500)),)).fetchall()
        return [dict(row) for row in rows]

    def upsert_calendar_block(self, external_id, start_at, end_at, title="رویداد تقویم"):
        start, end = self._utc(start_at), self._utc(end_at)
        if end <= start or not external_id:
            raise StoreError("رویداد تقویم معتبر نیست.")
        with self.connection(write=True) as db:
            db.execute("""INSERT INTO calendar_blocks VALUES (?,?,?,?,?) ON CONFLICT(external_id)
                DO UPDATE SET start_at=excluded.start_at,end_at=excluded.end_at,title=excluded.title,updated_at=excluded.updated_at""",
                (str(external_id), start, end, str(title)[:500], self._utc(self.now())))

    def delete_calendar_block(self, external_id):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM calendar_blocks WHERE external_id=?", (str(external_id),))

    def list_calendar_blocks(self, day=None):
        with self.connection() as db:
            if day is not None:
                low, high = self._bounds(day)
                rows = db.execute("SELECT * FROM calendar_blocks WHERE start_at<? AND end_at>? ORDER BY start_at", (high, low)).fetchall()
            else:
                rows = db.execute("SELECT * FROM calendar_blocks ORDER BY start_at").fetchall()
        return [dict(row) for row in rows]

    def mark_calendar_sync(self, appointment_id, status, external_id=None, *, expected=None):
        if status not in ("local", "pending", "synced", "error"):
            raise StoreError("وضعیت همگام‌سازی معتبر نیست.")
        with self.connection(write=True) as db:
            current = db.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone()
            if not current:
                raise NotFound("نوبت پیدا نشد.")
            matched = True
            if expected:
                for key in ("customer_id", "service_id", "staff_id", "status", "start_at", "end_at"):
                    value = self._utc(expected[key]) if key in ("start_at", "end_at") else expected[key]
                    if current[key] != value:
                        matched = False
                        break
                if not matched:
                    status = "pending"
            updated = db.execute("UPDATE appointments SET calendar_sync_status=?,external_id=COALESCE(?,external_id),updated_at=? WHERE id=?",
                                 (status, external_id, self._utc(self.now()), appointment_id)).rowcount
            if not updated:
                raise NotFound("نوبت پیدا نشد.")
            if status == "synced" and (external_id or current["external_id"]):
                db.execute("DELETE FROM calendar_blocks WHERE external_id=?", (external_id or current["external_id"],))
        return matched

    def import_calendar_event(self, event: dict, *, calendar_id="primary"):
        """Idempotent external busy time; unidentified events are NOT customers.

        Only an event already linked through external_id can change a real local
        appointment. An arbitrary Google summary cannot invent attendance or sales.
        """
        event_id = event.get("id")
        if not isinstance(event_id, str) or not event_id:
            raise StoreError("شناسه رویداد تقویم معتبر نیست.")
        external_id = f"google:{calendar_id}:{event_id}"
        with self.connection() as db:
            local = db.execute("SELECT id,status,start_at,end_at,calendar_sync_status FROM appointments WHERE external_id=?", (external_id,)).fetchone()
        if event.get("status") == "cancelled" or event.get("transparency") == "transparent":
            self.delete_calendar_block(external_id)
            if local and local["calendar_sync_status"] in ("pending", "error"):
                return {"kind": "pending_local", "appointment_id": local["id"], "external_id": external_id,
                        "conflict": True}
            if local and event.get("status") == "cancelled" and local["status"] in ACTIVE_STATUSES:
                self.update_appointment(local["id"], status="cancelled")
                self.mark_calendar_sync(local["id"], "synced")
            return {"kind": "cancelled", "external_id": external_id}
        try:
            start_data, end_data = event["start"], event["end"]
            start = start_data.get("dateTime") or start_data["date"] + "T00:00:00"
            end = end_data.get("dateTime") or end_data["date"] + "T00:00:00"
            start, end = self._utc(start), self._utc(end)
            if end <= start:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise StoreError("زمان رویداد تقویم معتبر نیست.") from None
        if local and local["calendar_sync_status"] in ("pending", "error"):
            # Both the manager's new local intent and the still-existing remote
            # interval remain occupied until a successful write resolves them.
            self.upsert_calendar_block(external_id, start, end, event.get("summary", "رویداد تقویم"))
            return {"kind": "pending_local", "appointment_id": local["id"], "external_id": external_id,
                    "conflict": True}
        if local:
            # Apply external schedule only to a live reservation; historical
            # attendance/payment facts stay under manager control.
            if local["status"] in ACTIVE_STATUSES and (local["start_at"] != start or local["end_at"] != end):
                try:
                    with self.connection(write=True) as db:
                        db.execute("UPDATE appointments SET start_at=?,end_at=?,updated_at=?,calendar_sync_status='synced' WHERE id=?",
                                   (start, end, self._utc(self.now()), local["id"]))
                except SlotUnavailable:
                    self.upsert_calendar_block(external_id, start, end, event.get("summary", "رویداد تقویم"))
                    return {"kind": "schedule_conflict", "appointment_id": local["id"],
                            "external_id": external_id, "conflict": True}
            self.delete_calendar_block(external_id)
            return {"kind": "appointment", "appointment_id": local["id"], "external_id": external_id}
        self.upsert_calendar_block(external_id, start, end, event.get("summary", "رویداد تقویم"))
        with self.connection() as db:
            overlap = db.execute("""SELECT 1 FROM appointments WHERE start_at<? AND end_at>?
                AND status IN ('scheduled','confirmed','arrived') LIMIT 1""", (end, start)).fetchone()
        return {"kind": "busy", "external_id": external_id, "conflict": bool(overlap)}
