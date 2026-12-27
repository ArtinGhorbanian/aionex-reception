"""Durable attempt quotas for optional model consultations only.

Call ``acquire`` immediately before one provider request. Accepted attempts are
never refunded, including timeouts or failed requests. Booking, fixed replies and
local reports should bypass this class entirely.
"""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256

from .store import StoreError


class ConsultationBudget:
    def __init__(self, store, *, per_user_limit=12, global_limit=200, retention_days=7):
        for name, value in (("per_user_limit", per_user_limit), ("global_limit", global_limit)):
            if type(value) is not int or not 1 <= value <= 1_000_000:
                raise ValueError(f"{name} must be a positive integer no greater than 1000000")
        if type(retention_days) is not int or not 1 <= retention_days <= 90:
            raise ValueError("retention_days must be an integer between 1 and 90")
        self.store = store
        self.per_user_limit = per_user_limit
        self.global_limit = global_limit
        self.retention_days = retention_days
        # Reuse Store's connection factory, including its :memory: shared URI,
        # WAL database and cross-process BEGIN IMMEDIATE transaction convention.
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS consultation_budget_usage (
                day TEXT NOT NULL,
                session_hash TEXT NOT NULL CHECK(length(session_hash)=64),
                calls INTEGER NOT NULL CHECK(calls>0),
                PRIMARY KEY(day,session_hash)
            ) WITHOUT ROWID""")
            self._purge(db, self._today())

    def _today(self):
        now = self.store.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.store.timezone)
        return now.astimezone(self.store.timezone).date()

    def _purge(self, connection, today):
        cutoff = (today - timedelta(days=self.retention_days - 1)).isoformat()
        connection.execute("DELETE FROM consultation_budget_usage WHERE day<?", (cutoff,))

    @staticmethod
    def _session_hash(session_key):
        if not isinstance(session_key, str) or not session_key.strip() or len(session_key) > 1000:
            raise StoreError("شناسه گفت‌وگو برای محدودیت مشاوره معتبر نیست.")
        return sha256(session_key.encode("utf-8")).hexdigest()

    def acquire(self, session_key):
        """Atomically reserve an attempt, returning False at either hard cap.

        Storage failures propagate: callers must not send an unreserved request.
        Rejected attempts insert no row, keeping daily storage bounded by the
        number of accepted attempts even when many new users hit the global cap.
        """
        session_hash = self._session_hash(session_key)
        with self.store.connection(write=True) as db:
            # Determine the date after obtaining the write lock so requests
            # queued across Tehran midnight are charged to the actual new day.
            today = self._today()
            self._purge(db, today)
            usage = db.execute("""SELECT COALESCE(SUM(calls),0) AS global_used,
                COALESCE(MAX(CASE WHEN session_hash=? THEN calls END),0) AS user_used
                FROM consultation_budget_usage WHERE day=?""", (session_hash, today.isoformat())).fetchone()
            if usage["user_used"] >= self.per_user_limit or usage["global_used"] >= self.global_limit:
                return False
            db.execute("""INSERT INTO consultation_budget_usage(day,session_hash,calls) VALUES (?,?,1)
                ON CONFLICT(day,session_hash) DO UPDATE SET calls=calls+1""", (today.isoformat(), session_hash))
        # Store.connection commits before returning True. A provider call can
        # therefore never start on an uncommitted successful reservation.
        return True

    def status(self):
        today = self._today().isoformat()
        with self.store.connection() as db:
            usage = db.execute("SELECT COALESCE(SUM(calls),0) AS used,COUNT(*) AS users_count FROM consultation_budget_usage WHERE day=?",
                               (today,)).fetchone()
        return {"date": today, "timezone": self.store.timezone_name,
                "per_user_limit": self.per_user_limit, "global_limit": self.global_limit,
                "used": usage["used"], "remaining": max(0, self.global_limit - usage["used"]),
                "users_count": usage["users_count"]}
