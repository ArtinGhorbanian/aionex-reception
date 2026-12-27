"""Exact manager reports across date ranges and open future bounds."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from salon.store import Store, StoreError


class ReportStatsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "reports.db")
        self.store.now = lambda: datetime(2026, 9, 16, 16, 0, tzinfo=self.store.timezone)
        self.first = self.store.upsert_customer("مشتری آزمایش اول")["id"]
        self.second = self.store.upsert_customer("مشتری آزمایش دوم")["id"]
        rows = [
            (self.first, "2026-09-14T10:00:00+03:30", "completed", None, 100),
            (self.first, "2026-09-15T10:00:00+03:30", "completed", None, 200),
            (self.second, "2026-09-14T12:00:00+03:30", "completed", None, None),
            (self.second, "2026-09-15T12:00:00+03:30", "arrived", None, None),
            (self.second, "2026-09-17T10:00:00+03:30", "confirmed", 500, None),
            (self.first, "2026-09-17T12:00:00+03:30", "cancelled", 900, 999),
            (self.first, "2026-09-15T14:00:00+03:30", "no_show", None, None),
        ]
        for customer, start, status, price, paid in rows:
            self.store.create_appointment(customer, "haircut", start, status=status, price_toman=price,
                                          paid_amount_toman=paid, allow_past=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_range_counts_distinct_people_not_sum_of_daily_people(self):
        stats = self.store.report_stats("2026-09-14", "2026-09-17")
        self.assertEqual(stats["total_appointments"], 7)
        self.assertEqual(stats["completed"], 3)
        self.assertEqual(stats["completed_customers"], 2)
        self.assertEqual(stats["attended_customers"], 2)
        self.assertEqual(stats["reserved"], 2)
        self.assertEqual(stats["reserved_customers"], 1)
        self.assertEqual(stats["cancelled"], 1)
        self.assertEqual(stats["no_show"], 1)
        self.assertEqual(stats["revenue_toman"], 300)
        self.assertEqual(stats["payments_unrecorded"], 1)
        self.assertEqual(stats["expected_revenue_toman"], 500)
        self.assertEqual(stats["prices_unset"], 1)

    def test_open_future_and_open_past_ranges(self):
        future = self.store.report_stats("فردا")
        past = self.store.report_stats(end_date="2026-09-14")
        self.assertEqual(future["start_date"], "2026-09-17")
        self.assertIsNone(future["end_date"])
        self.assertEqual(future["reserved"], 1)
        self.assertEqual(future["total_appointments"], 2)
        self.assertIsNone(past["start_date"])
        self.assertEqual(past["completed"], 2)
        self.assertEqual(past["revenue_toman"], 100)
        self.assertEqual(self.store.report_stats()["total_appointments"], 7)

    def test_single_day_range_has_same_financial_semantics_as_daily_stats(self):
        daily = self.store.daily_stats("2026-09-15")
        report = self.store.report_stats("2026-09-15", "2026-09-15")
        for key, value in daily.items():
            if key != "date":
                self.assertEqual(report[key], value, key)

    def test_empty_range_returns_zeros_not_fabricated_estimates(self):
        empty = self.store.report_stats("2027-01-01", "2027-12-31")
        self.assertEqual(empty["total_appointments"], 0)
        self.assertEqual(empty["attended_customers"], 0)
        self.assertEqual(empty["revenue_toman"], 0)
        self.assertEqual(self.store.report_appointments("2027-01-01"), [])

    def test_report_details_filter_status_before_limiting(self):
        for hour in range(1, 9):
            self.store.create_appointment(self.first, "haircut", f"2026-09-17T{hour:02d}:00:00+03:30",
                                          status="cancelled", allow_past=True)
        details = self.store.report_appointments("2026-09-17", statuses=("confirmed", "scheduled", "arrived"), limit=1)
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["status"], "confirmed")
        self.assertEqual(details[0]["time"], "10:00")

    def test_reversed_ranges_and_invalid_filters_rejected(self):
        with self.assertRaises(StoreError):
            self.store.report_stats("2026-09-17", "2026-09-14")
        with self.assertRaises(StoreError):
            self.store.report_appointments("2026-09-17", "2026-09-14")
        for statuses in ((), ("invented",), 42):
            with self.subTest(statuses=statuses), self.assertRaises(StoreError):
                self.store.report_appointments(statuses=statuses)


if __name__ == "__main__":
    unittest.main()
