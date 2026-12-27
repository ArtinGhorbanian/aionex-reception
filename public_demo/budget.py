"""Fail-closed, global USD reservation ledger for every paid demo request.

Costs are conservative reservations, NOT provider invoices. Successful requests
also retain their reservation; ambiguous failures and process crashes never
refund money. UTC calendar days/months are intentionally independent of tenants.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

MODEL = "gpt-4.1-nano-2025-04-14"
MAX_PROMPT_BYTES = 12_000
MAX_COMPLETION_TOKENS = 400
# Verified 2026-09-21: https://developers.openai.com/api/docs/models/gpt-4.1-nano
# Integer nanodollars avoid floating point races/rounding below a spending cap.
INPUT_NANODOLLARS = 100       # $0.10 / million tokens
OUTPUT_NANODOLLARS = 400      # $0.40 / million tokens
RESERVATION_NANODOLLARS = MAX_PROMPT_BYTES * INPUT_NANODOLLARS + MAX_COMPLETION_TOKENS * OUTPUT_NANODOLLARS
DAY_LIMIT = 100_000_000       # $0.10
MONTH_LIMIT = 1_000_000_000   # $1.00


class Budget:
    def __init__(self, path, *, day_limit=DAY_LIMIT, month_limit=MONTH_LIMIT, tenant_limit=12, clock=None):
        self.path = str(path)
        self.day_limit = min(max(int(day_limit), 0), DAY_LIMIT)
        self.month_limit = min(max(int(month_limit), 0), MONTH_LIMIT)
        self.tenant_limit = min(max(int(tenant_limit), 0), 12)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS demo_ai_reservations (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL, day TEXT NOT NULL,
                month TEXT NOT NULL, nanodollars INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'reserved')""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_demo_ai_day ON demo_ai_reservations(day,tenant)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_demo_ai_month ON demo_ai_reservations(month)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=15000")
            yield db
        finally:
            db.close()

    def reserve(self, tenant):
        """Atomic across threads/processes. Return receipt or None; never retry API."""
        if not tenant:
            raise ValueError("A server-owned tenant is required")
        now = self.clock().astimezone(timezone.utc)
        day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                daily = db.execute("SELECT COALESCE(SUM(nanodollars),0) FROM demo_ai_reservations WHERE day=?", (day,)).fetchone()[0]
                monthly = db.execute("SELECT COALESCE(SUM(nanodollars),0) FROM demo_ai_reservations WHERE month=?", (month,)).fetchone()[0]
                calls = db.execute("SELECT COUNT(*) FROM demo_ai_reservations WHERE day=? AND tenant=?", (day, str(tenant))).fetchone()[0]
                if daily + RESERVATION_NANODOLLARS > self.day_limit or monthly + RESERVATION_NANODOLLARS > self.month_limit or calls >= self.tenant_limit:
                    db.execute("ROLLBACK")
                    return None
                receipt = uuid.uuid4().hex
                db.execute("INSERT INTO demo_ai_reservations VALUES(?,?,?,?,?,'reserved')", (receipt, str(tenant), day, month, RESERVATION_NANODOLLARS))
                db.execute("COMMIT")
                return receipt
            except Exception:
                db.execute("ROLLBACK")
                raise

    def finish(self, receipt, status):
        if status not in {"success", "failed", "invalid"}:
            raise ValueError("Unknown reservation status")
        with self.connection() as db:
            db.execute("UPDATE demo_ai_reservations SET status=? WHERE id=?", (status, receipt))

    def summary(self):
        now = self.clock().astimezone(timezone.utc)
        with self.connection() as db:
            daily = db.execute("SELECT COALESCE(SUM(nanodollars),0) FROM demo_ai_reservations WHERE day=?", (now.strftime("%Y-%m-%d"),)).fetchone()[0]
            monthly = db.execute("SELECT COALESCE(SUM(nanodollars),0) FROM demo_ai_reservations WHERE month=?", (now.strftime("%Y-%m"),)).fetchone()[0]
        return {"reserved_day_usd": daily / 1e9, "reserved_month_usd": monthly / 1e9,
                "day_cap_usd": self.day_limit / 1e9, "month_cap_usd": self.month_limit / 1e9,
                "accounting": "conservative-reservations", "timezone": "UTC"}
