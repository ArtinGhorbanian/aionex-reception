"""Persistent opaque sessions and separate databases per visitor."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import multiprocessing
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid

from salon.assistant import Assistant
from salon.config import Config
from salon.knowledge import KnowledgeBase
from salon.local_calendar import LocalCalendar
from salon.store import Store
from salon.store import normalize_text, normalize_phone
from .seed import seed


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def digest(value):
    return sha256(str(value).encode()).hexdigest()


class DemoStore(Store):
    """SQLite limits are connection-local: enforce them for every caller, including Telegram."""
    def _connect(self):
        db = super()._connect()
        db.execute('PRAGMA max_page_count=2048')
        return db


class DemoKnowledgeBase(KnowledgeBase):
    @contextmanager
    def _connect(self):
        with super()._connect() as db:
            db.execute('PRAGMA max_page_count=2048')
            yield db


@dataclass
class Tenant:
    id: str
    expires_at: float
    store: Store
    knowledge: KnowledgeBase
    assistant: Assistant
    calendar: LocalCalendar
    lock: threading.RLock
    active_operations: int = 0
    chat_slots: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(1))


class CapacityError(ValueError):
    pass


class Registry:
    def __init__(self, config, assistant_factory=None):
        self.config = config
        self.data_dir = Path(config.data_dir).resolve()
        if self.data_dir in {Path.home().resolve(), Path.cwd().resolve(), Path(self.data_dir.anchor)} or len(self.data_dir.parts) < 3:
            raise ValueError('A dedicated demo state directory is required')
        marker = self.data_dir / '.aionex-public-demo-state'
        if self.data_dir.exists() and not marker.exists() and any(self.data_dir.iterdir()):
            raise ValueError('Refusing an existing directory not owned by the public demo')
        self.data_dir.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
        self.path = self.data_dir / 'registry.sqlite3'
        self.assistant_factory = assistant_factory
        self._lock = threading.RLock()
        self.watch_repair = threading.Event()
        self.watch_repair.set()
        self._tenants = {}
        with self.connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY,expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS browser_sessions(token_hash TEXT PRIMARY KEY,tenant_id TEXT NOT NULL UNIQUE,csrf TEXT NOT NULL,expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS creation_events(ip_hash TEXT NOT NULL,at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS creation_ip ON creation_events(ip_hash,at);
                CREATE TABLE IF NOT EXISTS pairing_tokens(token_hash TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS telegram_links(telegram_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS watch_routes(tenant_id TEXT NOT NULL, owner TEXT NOT NULL, revision TEXT NOT NULL,
                    PRIMARY KEY(tenant_id,owner));
                CREATE TABLE IF NOT EXISTS watch_bindings(telegram_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL UNIQUE,generation TEXT NOT NULL);
                INSERT OR IGNORE INTO watch_bindings SELECT telegram_id,tenant_id,lower(hex(randomblob(16))) FROM telegram_links;
            ''')
        self.prune()

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        try:
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def keep_open(self):
        # Exhaust the cursor. Only the handle survives, never a read snapshot.
        with self.connection() as idle:
            idle.execute("SELECT id FROM tenants LIMIT 1").fetchall()
            yield

    def _directory(self, tenant_id):
        if not re.fullmatch(r'[a-f0-9]{32}', tenant_id):
            raise ValueError('Invalid demo identity')
        directory = (self.data_dir / 'tenants' / tenant_id).resolve()
        if directory.parent != self.data_dir / 'tenants' or (self.data_dir / 'tenants').is_symlink() or directory.is_symlink():
            raise ValueError('Invalid demo storage path')
        return directory

    def _remove_files(self, tenant_id):
        directory = self._directory(tenant_id)
        if not directory.exists():
            return
        # No recursive delete: only this application's known database files.
        for basename in ('salon.db', 'knowledge.db'):
            for suffix in ('', '-wal', '-shm', '-journal'):
                path = directory / (basename + suffix)
                if path.is_file() and not path.is_symlink():
                    path.unlink()
        directory.rmdir()

    def prune(self):
        with self._lock:
            now = time.time()
            with self.connection() as db:
                expired = [r['id'] for r in db.execute('SELECT id FROM tenants WHERE expires<=?', (now,))]
            for tenant_id in expired:
                tenant = self._tenants.get(tenant_id)
                if tenant and tenant.active_operations:
                    continue
                guard = tenant.lock if tenant else self._lock
                with guard:
                    self._tenants.pop(tenant_id, None)
                    try:
                        self._remove_files(tenant_id)
                    except OSError:
                        continue  # Keep expired row for next cleanup attempt; never resolve it.
                    with self.connection(True) as db:
                        for table in ('browser_sessions', 'pairing_tokens', 'telegram_links', 'watch_routes', 'watch_bindings'):
                            db.execute(f'DELETE FROM {table} WHERE tenant_id=?', (tenant_id,))
                        db.execute('DELETE FROM tenants WHERE id=?', (tenant_id,))
            with self.connection(True) as db:
                db.execute('DELETE FROM creation_events WHERE at<?', (now - 3600,))
                db.execute('DELETE FROM pairing_tokens WHERE expires<=?', (now,))

    def create_session(self, ip):
        with self._lock:
            self.prune()
            now = time.time()
            tenant_id, token, csrf = uuid.uuid4().hex, secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self.connection(True) as db:
                if db.execute('SELECT COUNT(*) FROM tenants').fetchone()[0] >= self.config.max_sessions:
                    raise CapacityError('ظرفیت آزمایش فعلاً تکمیل است؛ کمی بعد دوباره تلاش کنید.')
                count = db.execute('SELECT COUNT(*) FROM creation_events WHERE ip_hash=? AND at>?', (digest(ip), now-3600)).fetchone()[0]
                if count >= self.config.creations_per_ip_hour:
                    raise CapacityError('تعداد شروع آزمایش از این اتصال به سقف رسیده است؛ بعداً تلاش کنید.')
                db.execute('INSERT INTO tenants VALUES(?,?)', (tenant_id, now + self.config.ttl_seconds))
                db.execute('INSERT INTO browser_sessions VALUES(?,?,?,?)', (digest(token), tenant_id, csrf, now + self.config.ttl_seconds))
                db.execute('INSERT INTO creation_events VALUES(?,?)', (digest(ip), now))
            tenant = self.get_tenant(tenant_id)
            return token, csrf, tenant

    def resolve(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            return None
        with self.connection() as db:
            row = db.execute('SELECT tenant_id FROM browser_sessions WHERE token_hash=? AND expires>?', (digest(token), time.time())).fetchone()
        return self.get_tenant(row['tenant_id']) if row else None

    @contextmanager
    def lease(self, tenant):
        with self._lock:
            if tenant.expires_at <= time.time() or self.get_tenant(tenant.id) is not tenant:
                raise ValueError('نشست آزمایش پایان یافته است.')
            tenant.active_operations += 1
        try:
            # Keep the WAL open for the duration of a request or bot turn.
            # This idle connection holds no transaction or read snapshot.
            # Closing the last handle after every small lookup forced dozens
            # of costly file reopen/checkpoint cycles on busy Windows disks.
            with tenant.store.connection():
                yield tenant
        finally:
            with self._lock:
                tenant.active_operations -= 1

    def csrf(self, token):
        with self.connection() as db:
            row = db.execute('SELECT csrf FROM browser_sessions WHERE token_hash=? AND expires>?', (digest(token), time.time())).fetchone()
        return row['csrf'] if row else None

    def get_tenant(self, tenant_id):
        with self._lock:
            with self.connection() as db:
                row = db.execute('SELECT expires FROM tenants WHERE id=? AND expires>?', (str(tenant_id), time.time())).fetchone()
            if not row:
                return None
            if tenant_id in self._tenants:
                return self._tenants[tenant_id]
            directory = self._directory(tenant_id)
            fresh = not (directory / 'salon.db').exists()
            store = DemoStore(directory / 'salon.db')
            store.tenant_id = tenant_id
            knowledge = DemoKnowledgeBase(directory / 'knowledge.db')
            config = Config(data_dir=directory, openai_api_key='', offline=True)
            calendar = LocalCalendar(store, config)
            if self.assistant_factory:
                assistant = self.assistant_factory(store, knowledge, config, calendar=calendar, tenant_id=tenant_id)
            else:
                assistant = Assistant(store, knowledge, config, calendar=calendar)
            if fresh:
                with store.atomic():
                    seed(store)
            with store.connection(write=True) as db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS demo_leads(id TEXT PRIMARY KEY,external_key TEXT UNIQUE,name TEXT NOT NULL DEFAULT '',phone TEXT NOT NULL DEFAULT '',source TEXT NOT NULL,status TEXT NOT NULL,interested_service TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS demo_sales(id TEXT PRIMARY KEY,customer_id INTEGER,customer_name TEXT NOT NULL DEFAULT '',title TEXT NOT NULL,amount_toman INTEGER NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,idempotency_key TEXT UNIQUE);
                ''')
                for table, maximum in (('customers', self.config.max_records), ('appointments', self.config.max_records), ('services', 40), ('staff', 20), ('demo_sales', self.config.max_records), ('demo_leads', self.config.max_records)):
                    # BEFORE INSERT also runs for SQLite UPSERT. Only new IDs
                    # consume capacity; existing catalogue rows remain editable.
                    db.execute(f'DROP TRIGGER IF EXISTS demo_cap_{table}')
                    db.execute(f'''CREATE TRIGGER demo_cap_{table} BEFORE INSERT ON {table}
                        WHEN (SELECT COUNT(*) FROM {table})>={int(maximum)}
                        AND NOT EXISTS (SELECT 1 FROM {table} WHERE id=NEW.id)
                        BEGIN SELECT RAISE(ABORT,'demo_record_limit'); END''')
                db.executescript('''
                    CREATE TRIGGER IF NOT EXISTS demo_message_retention AFTER INSERT ON messages
                    BEGIN DELETE FROM messages WHERE id NOT IN (SELECT id FROM messages ORDER BY id DESC LIMIT 1200); END;
                    CREATE TRIGGER IF NOT EXISTS demo_session_retention AFTER INSERT ON sessions
                    BEGIN DELETE FROM sessions WHERE id!='demo:consent' AND id NOT IN
                        (SELECT id FROM sessions ORDER BY updated_at DESC LIMIT 500); END;
                ''')
            tenant = Tenant(tenant_id, row['expires'], store, knowledge, assistant, calendar, threading.RLock())
            self._tenants[tenant_id] = tenant
            return tenant

    def invalidate(self, tenant_id):
        with self.connection(True) as db:
            db.execute('UPDATE tenants SET expires=0 WHERE id=?', (tenant_id,))
            db.execute('UPDATE browser_sessions SET expires=0 WHERE tenant_id=?', (tenant_id,))
        self.prune()

    def linked_telegram(self, tenant_id):
        with self.connection() as db:
            row = db.execute('SELECT telegram_id FROM telegram_links WHERE tenant_id=?', (tenant_id,)).fetchone()
        return int(row['telegram_id']) if row else None

    def set_consent(self, tenant, accepted):
        with self._lock:
            tenant.store.set_session('demo:consent', {'accepted': bool(accepted), 'at': stamp(time.time())})
            if not accepted:
                with self.connection(True) as db:
                    db.execute('DELETE FROM watch_bindings WHERE tenant_id=?', (tenant.id,))
                    db.execute("DELETE FROM watch_routes WHERE tenant_id=? AND owner LIKE 'demo:%'", (tenant.id,))
                    db.execute('DELETE FROM telegram_links WHERE tenant_id=?', (tenant.id,))
                    db.execute('DELETE FROM pairing_tokens WHERE tenant_id=?', (tenant.id,))

    def issue_link(self, tenant_id):
        with self._lock:
            tenant = self.get_tenant(tenant_id)
            if not tenant:
                raise ValueError('نشست پایان یافته است.')
            if not tenant.store.get_session('demo:consent').get('accepted'):
                raise ValueError('ابتدا شیوهٔ پردازش داده‌های آزمایشی را تأیید کنید.')
            token = secrets.token_urlsafe(32)
            expires = min(time.time() + 600, tenant.expires_at)
            with self.connection(True) as db:
                db.execute('DELETE FROM pairing_tokens WHERE tenant_id=?', (tenant_id,))
                db.execute('INSERT INTO pairing_tokens VALUES(?,?,?)', (digest(token), tenant_id, expires))
        return {'url': f'https://t.me/{self.config.telegram_username}?start={token}', 'expires_at': stamp(expires)}

    def consume_link(self, token, telegram_id):
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token) or type(telegram_id) is not int or telegram_id <= 0:
            return None
        with self._lock:
            with self.connection(True) as db:
                row = db.execute('SELECT p.tenant_id FROM pairing_tokens p JOIN tenants t ON t.id=p.tenant_id WHERE p.token_hash=? AND p.expires>? AND t.expires>?', (digest(token), time.time(), time.time())).fetchone()
                if not row:
                    return None
                tenant = self.get_tenant(row['tenant_id'])
                if not tenant or not tenant.store.get_session('demo:consent').get('accepted'):
                    db.execute('DELETE FROM pairing_tokens WHERE token_hash=?', (digest(token),))
                    return None
                db.execute('DELETE FROM pairing_tokens WHERE token_hash=?', (digest(token),))
                db.execute('DELETE FROM telegram_links WHERE telegram_id=? OR tenant_id=?', (str(telegram_id), row['tenant_id']))
                db.execute('INSERT INTO telegram_links VALUES(?,?)', (str(telegram_id), row['tenant_id']))
                db.execute("DELETE FROM watch_routes WHERE owner LIKE 'demo:%' AND tenant_id IN (SELECT tenant_id FROM watch_bindings WHERE telegram_id=? OR tenant_id=?)", (str(telegram_id), row['tenant_id']))
                db.execute('INSERT OR REPLACE INTO watch_bindings VALUES(?,?,?)', (str(telegram_id), row['tenant_id'], secrets.token_hex(16)))
            return tenant

    def resolve_telegram(self, telegram_id):
        with self._lock:
            with self.connection() as db:
                row = db.execute('''SELECT tenant_id FROM telegram_links l JOIN tenants t ON t.id=l.tenant_id
                                    WHERE telegram_id=? AND t.expires>?''', (str(telegram_id), time.time())).fetchone()
            if not row:
                return None
            tid = row['tenant_id']
            return self._tenants.get(tid) or self.get_tenant(tid)

    def record_interaction(self, tenant, text='', answer='', channel='telegram', user_id=None):
        if not self.get_tenant(tenant.id):
            return
        # Derive the lead from the same committed booking we record it against.
        with tenant.store.connection(write=True) as db:
            external_key = digest(f'{channel}:{user_id}')
            customer = tenant.store.get_customer_by_telegram(user_id) if user_id is not None else None
            key = f'customer:telegram:{user_id}' if user_id is not None else 'customer:demo-customer'
            booking = tenant.store.get_session(key).get('booking') or {}
            name = (customer or {}).get('name') or booking.get('name') or ''
            phone = (customer or {}).get('phone') or booking.get('phone') or ''
            selected_service = booking.get('service_name') or ''
            normalized = normalize_text(text)
            if not name:
                match = re.search(r'(?:نام من|اسم من|نامم|اسمم)\s*(?:هست|است|:)??\s+([^\n،.!؟?]{2,80})', normalized)
                if match:
                    name = match.group(1).strip()
            if not phone:
                match = re.search(r'(?:شماره(?: تماس| تلفن)?(?: من|ام|م)?|تلفن(?: من|م)?)\s*[:،]?\s*(\+?[0-9 ()-]{9,25})', normalized)
                if match:
                    try:
                        phone = normalize_phone(match.group(1).strip())
                    except ValueError:
                        pass
            if not selected_service:
                selected_service = next((s['name'] for s in tenant.store.list_services() if normalize_text(s['name']) in normalized), '')
            count = db.execute('SELECT COUNT(*) FROM demo_leads').fetchone()[0]
            if count < self.config.max_records:
                db.execute('INSERT OR IGNORE INTO demo_leads VALUES(?,?,?,?,?,?,?,?)',
                           (uuid.uuid4().hex, external_key, name, phone, channel, 'contacted', selected_service, stamp(time.time())))
            db.execute('UPDATE demo_leads SET name=CASE WHEN ?!=\'\' THEN ? ELSE name END,phone=CASE WHEN ?!=\'\' THEN ? ELSE phone END,interested_service=CASE WHEN ?!=\'\' THEN ? ELSE interested_service END WHERE external_key=?',
                       (name, name, phone, phone, selected_service, selected_service, external_key))

    def storage_size(self, tenant):
        total = 0
        for path in self._directory(tenant.id).iterdir():
            try:
                if path.is_file():
                    total += path.stat().st_size
            except FileNotFoundError:
                # SQLite may remove a WAL/journal between enumeration and stat.
                # Concurrent read requests must not turn that normal race into 500.
                continue
        return total


def _pdf_worker(data, pipe):
    try:
        if os.name != 'nt':
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (384*1024*1024, 384*1024*1024))
            resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 20:
            raise ValueError()
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or '')
            if sum(map(len, parts)) > 100_000:
                raise ValueError()
        text = '\f'.join(parts)
        pipe.send({'text': text} if text.strip() else {'error': True})
    except BaseException:
        pipe.send({'error': True})
    finally:
        pipe.close()


_PDF_SLOTS = threading.BoundedSemaphore(2)


def extract_pdf(data):
    if not _PDF_SLOTS.acquire(timeout=.1):
        raise CapacityError('پردازش سند دیگری در حال انجام است؛ کمی بعد دوباره تلاش کنید.')
    try:
        return _extract_pdf(data)
    finally:
        _PDF_SLOTS.release()


def _extract_pdf(data):
    """Untrusted PDF parsing is isolated, time-limited and memory-limited."""
    context = multiprocessing.get_context('spawn')
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(target=_pdf_worker, args=(data, writer), daemon=True)
    process.start()
    writer.close()
    deadline = time.monotonic() + 8
    try:
        while time.monotonic() < deadline:
            if reader.poll(.05):
                result = reader.recv()
                if result.get('text'):
                    return result['text']
                break
            if not process.is_alive():
                break
            if os.name == 'nt':
                import ctypes
                from ctypes import wintypes
                class Counters(ctypes.Structure):
                    _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                                *[(name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]]
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.restype = wintypes.HANDLE
                handle = kernel.OpenProcess(0x410, False, process.pid)
                if handle:
                    counters = Counters()
                    counters.cb = ctypes.sizeof(counters)
                    psapi = ctypes.WinDLL('psapi')
                    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
                    ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
                    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                    kernel.CloseHandle(handle)
                    if not ok or max(counters.WorkingSetSize, counters.PagefileUsage) > 384*1024*1024:
                        break
                else:
                    break
    except (EOFError, OSError):
        pass
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=2)
        reader.close()
    raise ValueError('PDF قابل خواندن نیست یا از سقف ۲۰ صفحه، ۱۰۰ هزار نویسه یا منابع پردازش عبور کرده است. فایل متنی کوتاه‌تر انتخاب کنید.')
