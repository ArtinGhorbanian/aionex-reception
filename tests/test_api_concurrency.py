"""Concurrent manager booking requests against an isolated, offline ASGI app."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.config import Config
from tests.auth_helper import manager_headers


class ConcurrentBookingAPITests(unittest.TestCase):
    def test_simultaneous_replay_without_phone_creates_one_customer_and_booking(self):
        # Empty phone is deliberate: a unique phone index must not accidentally
        # hide a race between idempotency lookup and creating the new customer.
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data_dir=Path(directory), offline=True))
            store = app.state.store
            store.update_settings({"work_days": list(range(7)), "business_hours_confirmed": True})
            start = (store.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
            body = {"customer_name": "مشتری آزمایش هم‌زمان", "phone": "", "service_id": "haircut",
                    "start_at": start.isoformat(), "idempotency_key": "same-form-concurrent-replay"}
            clients = [TestClient(app) for _ in range(4)]
            try:
                headers = [manager_headers(client) for client in clients]
                start_requests = threading.Barrier(len(clients))
                first_upsert_entered = threading.Event()
                competing_upsert_entered = threading.Event()
                release_upserts = threading.Event()
                observation_lock = threading.Lock()
                entered = 0
                original_upsert = store.upsert_customer

                def pause_customer_creation(*args, **kwargs):
                    nonlocal entered
                    with observation_lock:
                        entered += 1
                        if entered == 1:
                            first_upsert_entered.set()
                        else:
                            competing_upsert_entered.set()
                    if not release_upserts.wait(timeout=5):
                        raise AssertionError("Concurrent booking test did not release its request gate")
                    return original_upsert(*args, **kwargs)

                def submit(index):
                    start_requests.wait(timeout=5)
                    return clients[index].post("/api/appointments", json=body, headers=headers[index])

                # Hold the first customer write briefly while the other requests
                # arrive. A correct aggregate lock keeps them at lookup until
                # the first request has committed both customer and reservation.
                with patch.object(store, "upsert_customer", side_effect=pause_customer_creation):
                    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
                        futures = [pool.submit(submit, index) for index in range(len(clients))]
                        try:
                            self.assertTrue(first_upsert_entered.wait(timeout=5), "No booking request reached customer creation")
                            competing_upsert_entered.wait(timeout=0.4)
                        finally:
                            release_upserts.set()
                        responses = [future.result(timeout=10) for future in futures]

                for response in responses:
                    self.assertEqual(response.status_code, 200, response.text)
                results = [response.json() for response in responses]
                self.assertEqual(len({result["id"] for result in results}), 1)
                self.assertEqual(len({result["customer_id"] for result in results}), 1)
                customers = store.list_customers()
                appointments = store.list_appointments(day=start.date())
                self.assertEqual(len(customers), 1)
                self.assertEqual(len(appointments), 1)
                self.assertEqual(appointments[0]["customer_id"], customers[0]["id"])
                self.assertEqual(appointments[0]["idempotency_key"], body["idempotency_key"])

                # A different customer cannot adopt an existing idempotency key.
                changed = clients[0].post("/api/appointments", json={**body, "customer_name": "مشتری دیگر"}, headers=headers[0])
                self.assertEqual(changed.status_code, 400)
                self.assertEqual(len(store.list_customers()), 1)
                self.assertEqual(len(store.list_appointments(day=start.date())), 1)
            finally:
                for client in clients:
                    client.close()


if __name__ == "__main__":
    unittest.main()
