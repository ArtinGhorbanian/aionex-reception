from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

from salon.temporal import Period, jalali_label, number_value, parse_period


class TemporalTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 9, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))  # 1405/06/25

    def one(self, text):
        result = parse_period(text, self.now)
        self.assertIsNone(result.error, text)
        self.assertEqual(len(result.periods), 1, text)
        return result.periods[0]

    def test_exact_upcoming_request_is_open_future_not_today(self):
        value = self.one("رزروهای چند روز بعد رو به من بگو، اصلا ببین رزرویی داریم یا نه.")
        self.assertEqual(value.start_date, "2026-09-17")
        self.assertIsNone(value.end_date)
        self.assertIn("تمام نوبت", value.label)

    def test_tomorrow_colloquial_and_transcription_variants(self):
        for phrase in ("برای فرداشی", "برای فردا چی", "فرداچی", "پسفردا", "پس فردا"):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.one(phrase).start_date, "2026-09-18" if "پس" in phrase else "2026-09-17")

    def test_named_date_without_year_states_current_jalali_year(self):
        value = self.one("28 شهریور")
        self.assertEqual(value.start_date, "2026-09-19")
        self.assertTrue(value.assumed_year)
        self.assertIn("۱۴۰۵", value.label)
        self.assertIn("سال جاری", value.label)

    def test_named_date_preserves_explicit_past_year(self):
        for phrase in ("28 شهریور 1404", "۲۸شهریور۱۴۰۴", "بیست و هشتم شهریور سال هزار و چهارصد و چهار"):
            value = self.one(phrase)
            self.assertEqual(value.start_date, "2025-09-19")
            self.assertFalse(value.assumed_year)
            self.assertIn("۱۴۰۴", value.label)

    def test_mixed_numerals_numeric_and_spoken_date_match(self):
        for phrase in ("۱۴۰۵/۰۶/۲8", "28/6/1405", "بیست و هشت شش هزار و چهارصد و پنج", "بیست و هشت، شش، هزار و چهارصد و پنج", "روز بیست و هشتم ماه ششم سال هزار و چهارصد و پنج"):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.one(phrase).start_date, "2026-09-19")

    def test_relative_numbers_are_single_days_or_explicit_ranges(self):
        self.assertEqual(self.one("سه روز بعد").start_date, "2026-09-19")
        self.assertEqual(self.one("دو هفته دیگه").start_date, "2026-09-30")
        self.assertEqual(self.one("دو روز قبل").start_date, "2026-09-14")
        next_days = self.one("سه روز آینده")
        self.assertEqual((next_days.start_date, next_days.end_date), ("2026-09-17", "2026-09-19"))
        past_days = self.one("سه روز گذشته")
        self.assertEqual((past_days.start_date, past_days.end_date), ("2026-09-13", "2026-09-15"))

    def test_weekday_and_saturday_based_weeks(self):
        self.assertEqual(self.one("پنجشنبه").start_date, "2026-09-17")
        self.assertEqual(self.one("شنبه هفته بعد").start_date, "2026-09-19")
        self.assertEqual(self.one("شنبه قبل").start_date, "2026-09-12")
        this_week = self.one("این هفته")
        next_week = self.one("هفته آینده")
        self.assertEqual((this_week.start_date, this_week.end_date), ("2026-09-12", "2026-09-18"))
        self.assertEqual((next_week.start_date, next_week.end_date), ("2026-09-19", "2026-09-25"))

    def test_jalali_months_and_year_boundary(self):
        previous = self.one("ماه گذشته")
        self.assertEqual((previous.start_date, previous.end_date), ("2026-07-23", "2026-08-22"))
        december = parse_period("ماه بعد", datetime(2027, 3, 15)).periods[0]
        self.assertEqual(december.start_date, "2027-03-21")
        self.assertIn("فروردین ۱۴۰۶", december.label)

    def test_ranges_and_inherited_explicit_year(self):
        for phrase in ("از 28 شهریور 1404 تا 30 شهریور", "از 28 تا 30 شهریور 1404", "از 28 شهریور 1404 تا 30"):
            with self.subTest(phrase=phrase):
                result = self.one(phrase)
                self.assertEqual((result.start_date, result.end_date), ("2025-09-19", "2025-09-21"))
        relative = self.one("از امروز تا سه روز بعد")
        self.assertEqual((relative.start_date, relative.end_date), ("2026-09-16", "2026-09-19"))

    def test_invalid_or_ambiguous_date_never_defaults_to_today(self):
        for phrase in ("۱۴۰۵/۱۳/۲۸", "۳۲ شهریور ۱۴۰۵", "۱۴۰۵/۱۲/۳۰", "28/6", "چند روز پیش", "از فردا تا دیروز", "تا فردا", "هفته", "۲۸ شهریور ۱۵۰"):
            with self.subTest(phrase=phrase):
                result = parse_period(phrase, self.now)
                self.assertTrue(result.error)
                self.assertFalse(result.periods)
        unrecognized = parse_period("منوی پاسخ", self.now)
        self.assertFalse(unrecognized.explicit)
        self.assertFalse(unrecognized.periods)

    def test_context_relative_day_and_multiple_named_relative_days(self):
        context = Period("2025-09-19", "2025-09-19")
        next_day = parse_period("روز بعدش چی", self.now, context=context)
        self.assertEqual(next_day.periods[0].start_date, "2025-09-20")
        both = parse_period("امروز و فردا", self.now)
        self.assertEqual([p.start_date for p in both.periods], ["2026-09-16", "2026-09-17"])

    def test_cardinal_reader_and_jalali_display(self):
        self.assertEqual(number_value("هزار و چهارصد و پنج"), 1405)
        self.assertEqual(number_value("بیست و هشتم"), 28)
        self.assertIsNone(number_value("چند"))
        self.assertIn("۲۸ شهریور ۱۴۰۵", jalali_label("2026-09-19"))


if __name__ == "__main__":
    unittest.main()
