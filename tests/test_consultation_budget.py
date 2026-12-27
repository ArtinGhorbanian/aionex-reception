"""Offline hard-quota tests with isolated SQLite databases and concurrent writers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import tempfile
import threading
import unittest

from salon.consultation_budget import ConsultationBudget
from salon.store import Store, StoreError


class ConsultationBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "salon.db"
        self.store = Store(self.path)
        self.now = datetime(2026, 9, 16, 10, 0, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now

    def tearDown(self):
        self.temp.cleanup()

    def peer_store(self):
        store = Store(self.path)
        store.now = lambda: self.now
        return store

    def parallel_acquire(self, budgets, keys):
        start = threading.Event()
        def attempt(item):
            index, key = item
            if not start.wait(timeout=5):
                raise AssertionError("Concurrency test gate was not released")
            return budgets[index % len(budgets)].acquire(key)
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(attempt, item) for item in enumerate(keys)]
            start.set()
            return [future.result(timeout=15) for future in futures]

    def test_defaults_limit_each_user_without_blocking_another_user(self):
        budget = ConsultationBudget(self.store)
        self.assertEqual([budget.acquire("telegram:111") for _ in range(15)], [True] * 12 + [False] * 3)
        self.assertTrue(budget.acquire("telegram:222"))
        self.assertEqual(budget.status(), {"date": "2026-09-16", "timezone": "Asia/Tehran",
            "per_user_limit": 12, "global_limit": 200, "used": 13, "remaining": 187, "users_count": 2})

    def test_concurrent_multiple_instances_enforce_exact_global_cap(self):
        budgets = [ConsultationBudget(store, per_user_limit=12, global_limit=17)
                   for store in (self.store, self.peer_store(), self.peer_store())]
        results = self.parallel_acquire(budgets, [f"telegram:{1000 + index}" for index in range(64)])
        self.assertEqual(sum(results), 17)
        self.assertEqual(budgets[0].status()["used"], 17)
        self.assertEqual(budgets[1].status()["remaining"], 0)
        with self.store.connection() as db:
            row_count = db.execute("SELECT COUNT(*) FROM consultation_budget_usage").fetchone()[0]
        self.assertEqual(row_count, 17)  # Denied users do not create permanent rows.

    def test_concurrent_same_user_never_exceeds_personal_cap(self):
        budgets = [ConsultationBudget(self.store, per_user_limit=7, global_limit=200),
                   ConsultationBudget(self.peer_store(), per_user_limit=7, global_limit=200)]
        results = self.parallel_acquire(budgets, ["telegram:same-person"] * 40)
        self.assertEqual(sum(results), 7)
        self.assertEqual(budgets[0].status()["used"], 7)
        self.assertEqual(budgets[0].status()["users_count"], 1)

    def test_usage_persists_after_restart_and_failed_provider_attempt(self):
        budget = ConsultationBudget(self.store, per_user_limit=2, global_limit=4)
        self.assertTrue(budget.acquire("telegram:111"))
        # A network failure happens AFTER acquisition and cannot refund a call.
        try:
            raise RuntimeError("synthetic provider timeout")
        except RuntimeError:
            pass
        reopened = ConsultationBudget(self.peer_store(), per_user_limit=2, global_limit=4)
        self.assertEqual(reopened.status()["used"], 1)
        self.assertTrue(reopened.acquire("telegram:111"))
        self.assertFalse(budget.acquire("telegram:111"))
        self.assertTrue(reopened.acquire("telegram:222"))
        self.assertEqual(budget.status()["used"], 3)

    def test_day_rollover_is_tehran_local_date_not_utc_date(self):
        self.now = datetime(2026, 9, 16, 20, 29, tzinfo=timezone.utc)  # 23:59 Tehran.
        budget = ConsultationBudget(self.store, per_user_limit=1, global_limit=1)
        self.assertTrue(budget.acquire("person"))
        self.assertFalse(budget.acquire("person"))
        self.assertEqual(budget.status()["date"], "2026-09-16")
        self.now = datetime(2026, 9, 16, 20, 31, tzinfo=timezone.utc)  # 00:01 Tehran.
        self.assertEqual(budget.status()["date"], "2026-09-17")
        self.assertEqual(budget.status()["used"], 0)
        self.assertTrue(budget.acquire("person"))
        self.assertFalse(budget.acquire("another-person"))

    def test_expired_day_rows_are_purged_without_touching_current_usage(self):
        budget = ConsultationBudget(self.store, retention_days=3)
        for index in range(10):
            self.assertTrue(budget.acquire(f"private-user-{index}"))
            if index < 9:
                self.now += timedelta(days=1)
        with self.store.connection() as db:
            days = [row[0] for row in db.execute("SELECT DISTINCT day FROM consultation_budget_usage ORDER BY day")]
        self.assertEqual(days, ["2026-09-23", "2026-09-24", "2026-09-25"])
        self.assertEqual(budget.status()["used"], 1)
        self.now += timedelta(days=20)
        reopened = ConsultationBudget(self.peer_store(), retention_days=3)
        self.assertEqual(reopened.status()["used"], 0)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM consultation_budget_usage").fetchone()[0], 0)

    def test_only_sha256_session_hashes_are_stored_and_status_has_no_identifiers(self):
        key = "telegram:987654321-private-identity"
        budget = ConsultationBudget(self.store)
        self.assertTrue(budget.acquire(key))
        with self.store.connection() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM consultation_budget_usage")]
        self.assertEqual(rows[0]["session_hash"], sha256(key.encode()).hexdigest())
        self.assertNotIn(key, str(rows))
        self.assertNotIn(key, str(budget.status()))
        self.assertNotIn("session_hash", budget.status())

    def test_invalid_constructor_limits_and_session_keys_are_rejected(self):
        for name in ("per_user_limit", "global_limit"):
            for value in (0, -1, True, 1.5, "12", None, 1_000_001):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    ConsultationBudget(self.store, **{name: value})
        for value in (0, -1, True, 1.5, "7", 91):
            with self.subTest(retention_days=value), self.assertRaises(ValueError):
                ConsultationBudget(self.store, retention_days=value)
        budget = ConsultationBudget(self.store)
        for key in (None, "", "   ", 123, "a" * 1001):
            with self.subTest(key=key), self.assertRaises(StoreError):
                budget.acquire(key)
        self.assertEqual(budget.status()["used"], 0)

    def test_lowered_config_limits_never_erase_usage_or_allow_extra_calls(self):
        original = ConsultationBudget(self.store, per_user_limit=5, global_limit=5)
        for _ in range(3):
            self.assertTrue(original.acquire("person"))
        lowered = ConsultationBudget(self.peer_store(), per_user_limit=1, global_limit=2)
        self.assertFalse(lowered.acquire("person"))
        self.assertFalse(lowered.acquire("new-person"))
        self.assertEqual(lowered.status()["used"], 3)
        self.assertEqual(lowered.status()["remaining"], 0)


if __name__ == "__main__":
    unittest.main()
