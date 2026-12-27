"""Local operator accounts and explicit receptionist API permissions.

Passwords are never shipped, returned, or stored in plain text. Accounts live in
the business database so an ordinary database backup preserves access control.
Sessions are intentionally memory-only; restarting requires a fresh login.
"""
from __future__ import annotations

from hashlib import pbkdf2_hmac
import re
import secrets
import threading
import time


ITERATIONS = 600_000
ROLES = frozenset({'manager', 'receptionist'})
OPERATIONAL_SETTINGS = frozenset({
    'salon_name', 'phone', 'address', 'timezone', 'currency', 'opening_time',
    'closing_time', 'work_days', 'slot_step_minutes', 'business_hours_confirmed',
})
FINANCIAL_FIELDS = frozenset({
    'paid_amount_toman', 'total_paid_toman', 'amount', 'revenue', 'revenue_toman',
    'expected_revenue_toman', 'payments_unrecorded', 'prices_unset',
})
_RECEPTION_ROUTES = (
    ('GET', r'/api/reception/overview'),
    ('GET', r'/api/appointments'), ('POST', r'/api/appointments'),
    ('PATCH', r'/api/appointments/[^/]+'),
    ('GET', r'/api/slots'), ('GET', r'/api/customers'), ('POST', r'/api/customers'),
    ('GET', r'/api/services'), ('GET', r'/api/staff'),
    ('GET', r'/api/calendar/month'), ('GET', r'/api/calendar/export\.ics'),
    ('GET', r'/api/desk/closures'),
    ('GET', r'/api/desk/waitlist'), ('POST', r'/api/desk/waitlist'),
    ('PATCH', r'/api/desk/waitlist/[^/]+'),
    ('POST', r'/api/desk/waitlist/[0-9a-f]{32}/(?:invite|withdraw)'),
    ('GET', r'/api/deposits'), ('GET', r'/api/deposits/[^/]+'),
    ('POST', r'/api/deposits/[^/]+/receipts'),
    ('GET', r'/api/live-chats'), ('GET', r'/api/live-chats/\d+'),
    ('PUT', r'/api/live-chats/\d+/mode'),
    ('POST', r'/api/live-chats/\d+/(?:read|messages|notes|resolve|delivery-status)'),
    ('POST', r'/api/auth/logout'), ('POST', r'/api/auth/change-password'),
)


def receptionist_allowed(method, path):
    return any(method == verb and re.fullmatch(pattern, path) for verb, pattern in _RECEPTION_ROUTES)


def operational_payload(value):
    """Keep public quote prices, remove payment and financial reporting fields."""
    if isinstance(value, dict):
        result = {key: operational_payload(item) for key, item in value.items() if key not in FINANCIAL_FIELDS}
        if {'service_id', 'start_at', 'status'} <= value.keys():
            result['manager_only_edit'] = value['status'] == 'completed' or (value.get('paid_amount_toman') or 0) > 0
        return result
    if isinstance(value, (list, tuple)):
        return [operational_payload(item) for item in value]
    return value


class AuthFailure(ValueError):
    def __init__(self, message='نقش یا رمز عبور درست نیست.', *, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


class OperatorAccounts:
    def __init__(self, store):
        self.store = store
        self._login_lock = threading.Lock()
        self._dummy_salt = secrets.token_hex(16)
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS operator_accounts (
                role TEXT PRIMARY KEY CHECK(role IN ('manager','receptionist')),
                password_hash TEXT NOT NULL, salt TEXT NOT NULL,
                iterations INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS operator_login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL, attempted_at REAL NOT NULL
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS ix_operator_attempts ON operator_login_attempts(role,attempted_at)')

    @staticmethod
    def validate_password(password):
        if not isinstance(password, str) or not 12 <= len(password) <= 128 or not password.strip():
            raise ValueError('رمز عبور باید بین ۱۲ تا ۱۲۸ نویسه باشد؛ یک عبارت طولانی انتخاب کنید.')

    @staticmethod
    def _derive(password, salt, iterations=ITERATIONS):
        return pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), iterations).hex()

    def _encoded(self, password):
        self.validate_password(password)
        salt = secrets.token_hex(16)
        return self._derive(password, salt), salt

    def status(self):
        with self.store.connection() as db:
            rows = db.execute('SELECT role,enabled FROM operator_accounts').fetchall()
        enabled = {row['role'] for row in rows if row['enabled']}
        return {'setup_required': not any(row['role'] == 'manager' for row in rows),
                'receptionist_configured': 'receptionist' in enabled}

    def session_valid(self, role, version):
        if role not in ROLES:
            return False
        with self.store.connection() as db:
            row = db.execute('SELECT version,enabled FROM operator_accounts WHERE role=?', (role,)).fetchone()
        return bool(row and row['enabled'] and row['version'] == version)

    def setup(self, password):
        encoded, salt = self._encoded(password)
        now = self.store.now().isoformat()
        with self.store.connection(write=True) as db:
            if db.execute("SELECT 1 FROM operator_accounts WHERE role='manager'").fetchone():
                raise ValueError('حساب مدیر قبلاً ساخته شده است؛ از بخش ورود استفاده کنید.')
            db.execute('''INSERT INTO operator_accounts
                (role,password_hash,salt,iterations,created_at,updated_at) VALUES ('manager',?,?,?,?,?)''',
                (encoded, salt, ITERATIONS, now, now))
        return {'role': 'manager', 'version': 1}

    def authenticate(self, role, password):
        # One bounded password derivation at a time, shared across HTTP sessions:
        # creating another browser cookie cannot bypass the failed-login limit.
        with self._login_lock:
            if role not in ROLES:
                raise AuthFailure()
            now = time.time()
            # Reserve the attempt before hashing; cookies, a second app instance,
            # or a restart cannot reset the failed-login budget.
            with self.store.connection(write=True) as db:
                db.execute('DELETE FROM operator_login_attempts WHERE attempted_at<=?', (now - 300,))
                attempts = db.execute('SELECT COUNT(*),MIN(attempted_at) FROM operator_login_attempts WHERE role=?', (role,)).fetchone()
                if attempts[0] >= 5:
                    raise AuthFailure('تلاش‌های ورود زیاد بوده است؛ چند دقیقه بعد دوباره تلاش کنید.',
                                      retry_after=max(1, int(300 - (now - attempts[1])) + 1))
                db.execute('INSERT INTO operator_login_attempts(role,attempted_at) VALUES (?,?)', (role, now))
                row = db.execute('SELECT * FROM operator_accounts WHERE role=?', (role,)).fetchone()
            valid_length = isinstance(password, str) and 1 <= len(password) <= 128
            candidate = self._derive(password if valid_length else '', row['salt'] if row else self._dummy_salt,
                                     row['iterations'] if row else ITERATIONS)
            valid = bool(valid_length and row and row['enabled'] and secrets.compare_digest(candidate, row['password_hash']))
            if not valid:
                raise AuthFailure()
            with self.store.connection(write=True) as db:
                db.execute('DELETE FROM operator_login_attempts WHERE role=?', (role,))
            return {'role': role, 'version': row['version']}

    def set_receptionist(self, password):
        encoded, salt = self._encoded(password)
        now = self.store.now().isoformat()
        with self.store.connection(write=True) as db:
            db.execute('''INSERT INTO operator_accounts
                (role,password_hash,salt,iterations,created_at,updated_at) VALUES ('receptionist',?,?,?,?,?)
                ON CONFLICT(role) DO UPDATE SET password_hash=excluded.password_hash,salt=excluded.salt,
                iterations=excluded.iterations,version=operator_accounts.version+1,enabled=1,updated_at=excluded.updated_at''',
                (encoded, salt, ITERATIONS, now, now))
        with self._login_lock:
            with self.store.connection(write=True) as db:
                db.execute("DELETE FROM operator_login_attempts WHERE role='receptionist'")

    def disable_receptionist(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE operator_accounts SET enabled=0,version=version+1,updated_at=? WHERE role='receptionist'",
                       (self.store.now().isoformat(),))

    def change_password(self, role, password, *, expected_version):
        encoded, salt = self._encoded(password)
        with self.store.connection(write=True) as db:
            result = db.execute('''UPDATE operator_accounts SET password_hash=?,salt=?,iterations=?,
                version=version+1,updated_at=? WHERE role=? AND version=? AND enabled=1''',
                (encoded, salt, ITERATIONS, self.store.now().isoformat(), role, expected_version))
            if result.rowcount != 1:
                raise AuthFailure('حساب تغییر کرده است؛ دوباره وارد شوید.')
        return {'role': role, 'version': expected_version + 1}

    def recover_manager_locally(self, password):
        """OS-owner recovery only; intentionally not exposed by any HTTP route."""
        encoded, salt = self._encoded(password)
        with self.store.connection(write=True) as db:
            result = db.execute('''UPDATE operator_accounts SET password_hash=?,salt=?,iterations=?,
                version=version+1,enabled=1,updated_at=? WHERE role='manager' ''',
                (encoded, salt, ITERATIONS, self.store.now().isoformat()))
            if result.rowcount != 1:
                raise ValueError('ابتدا حساب مدیر را در صفحهٔ ورود بسازید.')
            db.execute("DELETE FROM operator_login_attempts WHERE role='manager'")
