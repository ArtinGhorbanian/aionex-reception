"""Offline tests for the shared receptionist and demo transaction boundary."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from salon.store import Store, StoreError


class StoreTransactionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "salon.db")

    def names(self, store):
        return sorted(row["name"] for row in store.list_customers())

    def test_writer_and_readers_see_separate_snapshots(self):
        peer = Store(self.store.path)
        self.store.upsert_customer("Before")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.connection(write=True) as outer:
                with self.store.atomic():
                    self.store.upsert_customer("Pending")
                with self.store.connection() as active:
                    self.assertIs(active, outer)
                self.assertEqual(self.names(self.store), ["Before", "Pending"])
                for reader in (self.store, peer):
                    self.assertEqual(pool.submit(self.names, reader).result(timeout=3), ["Before"])
            self.assertEqual(pool.submit(self.names, peer).result(timeout=3), ["Before", "Pending"])

    def test_caught_nested_failure_discards_only_its_changes(self):
        with self.store.atomic():
            self.store.upsert_customer("Before")
            with self.assertRaisesRegex(ValueError, "inner"):
                with self.store.atomic():
                    self.store.upsert_customer("Discard")
                    with self.store.atomic():
                        self.store.upsert_customer("Also discard")
                    raise ValueError("inner")
            self.assertEqual(self.names(self.store), ["Before"])
            self.store.upsert_customer("After")
        self.assertEqual(self.names(self.store), ["After", "Before"])

    def test_successful_inner_write_is_rolled_back_by_outer_failure(self):
        with self.assertRaisesRegex(RuntimeError, "outer"):
            with self.store.atomic():
                with self.store.atomic():
                    self.store.upsert_customer("Discard")
                raise RuntimeError("outer")
        self.assertEqual(self.names(self.store), [])
        self.store.upsert_customer("Fresh")
        self.assertEqual(self.names(self.store), ["Fresh"])

    def test_caught_integrity_error_preserves_parent_transaction(self):
        with self.store.atomic():
            self.store.upsert_customer("Retained")
            with self.assertRaises(StoreError):
                with self.store.connection(write=True) as db:
                    db.execute("UPDATE customers SET name='Discard'")
                    db.execute("INSERT INTO settings (key, value) VALUES ('instance_id', 'duplicate')")
            self.assertEqual(self.names(self.store), ["Retained"])
        self.assertEqual(self.names(self.store), ["Retained"])
