"""Deterministic Persian calendar understanding, without guessed business facts.

Dates at the storage boundary are Gregorian ISO dates. Every user-facing label is
Jalali, and omitted years/relative periods are made explicit in the report scope.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
import re

import jdatetime

from .knowledge import normalize

MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")
WEEKDAYS = {"شنبه": 5, "یکشنبه": 6, "دوشنبه": 0, "سه شنبه": 1, "چهارشنبه": 2, "پنجشنبه": 3, "جمعه": 4}
DAY_NAMES = {0: "دوشنبه", 1: "سه‌شنبه", 2: "چهارشنبه", 3: "پنجشنبه", 4: "جمعه", 5: "شنبه", 6: "یکشنبه"}
NUMBERS = {"صفر": 0, "یک": 1, "یه": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5, "شش": 6, "شیش": 6, "هفت": 7, "هشت": 8, "نه": 9, "ده": 10, "یازده": 11, "دوازده": 12, "سیزده": 13, "چهارده": 14, "پانزده": 15, "شانزده": 16, "هفده": 17, "هجده": 18, "نوزده": 19, "بیست": 20, "سی": 30, "چهل": 40, "پنجاه": 50, "شصت": 60, "هفتاد": 70, "هشتاد": 80, "نود": 90, "صد": 100, "یکصد": 100, "دویست": 200, "سیصد": 300, "چهارصد": 400, "پانصد": 500, "ششصد": 600, "هفتصد": 700, "هشتصد": 800, "نهصد": 900, "هزار": 1000}
ORDINALS = {"اول": "یک", "دوم": "دو", "سوم": "سه", "چهارم": "چهار", "پنجم": "پنج", "ششم": "شش", "هفتم": "هفت", "هشتم": "هشت", "نهم": "نه", "دهم": "ده", "یازدهم": "یازده", "دوازدهم": "دوازده", "سیزدهم": "سیزده", "چهاردهم": "چهارده", "پانزدهم": "پانزده", "شانزدهم": "شانزده", "هفدهم": "هفده", "هجدهم": "هجده", "نوزدهم": "نوزده", "بیستم": "بیست", "سی ام": "سی", "سی‌ام": "سی"}
_NUMBER_WORDS = set(NUMBERS) | set(ORDINALS) | {"و"}


def fa(value):
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def jalali_label(value: date | str, weekday=True):
    value = date.fromisoformat(value) if isinstance(value, str) else value
    jalali = jdatetime.date.fromgregorian(date=value)
    prefix = DAY_NAMES[value.weekday()] + " " if weekday else ""
    return f"{prefix}{fa(jalali.day)} {MONTHS[jalali.month - 1]} {fa(jalali.year)}"


def number_value(text):
    """Read Persian cardinal/ordinal numbers; return None instead of guessing."""
    text = normalize(text).strip(" ،,.؟?")
    for ordinal, cardinal in ORDINALS.items():
        text = re.sub(r"(?<!\w)" + re.escape(ordinal) + r"(?!\w)", cardinal, text)
    if text.isdigit():
        return int(text)
    words = text.split()
    if not words or any(w not in NUMBERS and w != "و" and not w.isdigit() for w in words):
        return None
    total, current = 0, 0
    for word in words:
        if word == "و":
            continue
        value = int(word) if word.isdigit() else NUMBERS[word]
        if value == 1000:
            total += (current or 1) * 1000
            current = 0
        else:
            current += value
    return total + current


def _number_before(text):
    words = re.findall(r"[\w]+", normalize(text))
    captured = []
    for word in reversed(words):
        if word.isdigit() or word in _NUMBER_WORDS:
            captured.insert(0, word)
        elif captured:
            break
    while captured and captured[0] == "و":
        captured.pop(0)
    return number_value(" ".join(captured)) if captured else None


def _number_after(text):
    words = re.findall(r"[\w]+", normalize(text))
    captured = []
    for word in words:
        if not captured and word in {"سال", "ماه", "روز"}:
            continue
        if word.isdigit() or word in _NUMBER_WORDS:
            captured.append(word)
        else:
            break
    return number_value(" ".join(captured)) if captured else None


@dataclass(frozen=True)
class Period:
    start_date: str
    end_date: str | None
    kind: str = "day"
    assumed_year: bool = False
    note: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        start = date.fromisoformat(value["start_date"])
        end = date.fromisoformat(value["end_date"]) if value.get("end_date") else None
        if end and end < start:
            raise ValueError("invalid stored period")
        return cls(start.isoformat(), end.isoformat() if end else None, str(value.get("kind", "day")), bool(value.get("assumed_year")), str(value.get("note", "")))

    @property
    def label(self):
        if self.end_date is None:
            result = f"از {jalali_label(self.start_date)} به بعد، در تمام نوبت‌های ثبت‌شدهٔ آینده"
        elif self.start_date == self.end_date:
            result = jalali_label(self.start_date)
        else:
            result = f"از {jalali_label(self.start_date)} تا پایان {jalali_label(self.end_date)}"
        if self.assumed_year:
            result += " (سال ذکر نشده بود؛ سال جاری شمسی در نظر گرفته شد)"
        if self.note:
            result += " — " + self.note
        return result


@dataclass(frozen=True)
class TemporalResult:
    periods: tuple[Period, ...] = ()
    explicit: bool = False
    error: str | None = None


def _day(value, assumed=False, note=""):
    return Period(value.isoformat(), value.isoformat(), assumed_year=assumed, note=note)


def _jalali_day(year, month, day, assumed=False):
    if not 1200 <= year <= 1600:
        raise ValueError("سال شمسی باید چهاررقمی و بین ۱۲۰۰ تا ۱۶۰۰ باشد.")
    return _day(jdatetime.date(year, month, day).togregorian(), assumed)


def _month_period(year, month, *, assumed=False):
    start = jdatetime.date(year, month, 1).togregorian()
    next_month = jdatetime.date(year + (month == 12), 1 if month == 12 else month + 1, 1).togregorian()
    return Period(start.isoformat(), (next_month - timedelta(days=1)).isoformat(), "month", assumed)


def _speech_date(text):
    """A spoken D M YYYY form such as «بیست و هشت شش هزار و چهارصد و پنج»."""
    words = re.findall(r"[\w]+", text)
    if "هزار" not in words:
        return None
    year_index = words.index("هزار")
    year_words = []
    for word in words[year_index:]:
        if word in _NUMBER_WORDS or word.isdigit():
            year_words.append(word)
        else:
            break
    year = number_value(" ".join(year_words))
    prefix = words[:year_index]
    while prefix and prefix[-1] in {"سال", "و"}:
        prefix.pop()
    if prefix and prefix[-1] in {"یک", "یه"} and len(prefix) > 3:
        prefix.pop()  # spoken «یک هزار و ...»
    groups, current = [], []
    for word in prefix:
        if word in {"روز", "ماه", "تاریخ"}:
            if current:
                groups.append(number_value(" ".join(current)))
                current = []
            continue
        if word not in _NUMBER_WORDS and not word.isdigit():
            if current:
                groups.append(number_value(" ".join(current)))
                current = []
            continue
        if current and word != "و" and current[-1] != "و":
            groups.append(number_value(" ".join(current)))
            current = []
        current.append(word)
    if current:
        groups.append(number_value(" ".join(current)))
    groups = [g for g in groups if g is not None]
    if len(groups) != 2 or year is None:
        return None
    return year, groups[1], groups[0]


def parse_period(text: str, now: datetime | date, *, context: Period | None = None) -> TemporalResult:
    """Resolve explicit temporal language. Absence/ambiguity never means today."""
    today = now.date() if isinstance(now, datetime) else now
    current = jdatetime.date.fromgregorian(date=today)
    n = normalize(text).lower()
    n = n.replace("چندروز", "چند روز")
    n = re.sub(r"(هفته|ماه)\s+(دیگه|دیگر)", r"\1 بعد", n)
    n = re.sub(r"سال(?=\d)", "سال ", n)
    n = re.sub(r"(?<=\d)(?=(?:" + "|".join(MONTHS) + r"))", " ", n)
    n = re.sub(r"(" + "|".join(MONTHS) + r")(?=\d|ماه)", r"\1 ", n)
    n = n.replace("پنج شنبه", "پنجشنبه").replace("یک شنبه", "یکشنبه").replace("دو شنبه", "دوشنبه").replace("سهشنبه", "سه شنبه").replace("چهار شنبه", "چهارشنبه")
    n = re.sub(r"فرداشی|فرداچی|فرداش چی", "فردا چی", n)
    n = n.replace("پسفردا", "پس فردا")
    invalid = "تاریخ یا بازه را معتبر و روشن نفهمیدم. لطفاً مثلاً «۲۸ شهریور ۱۴۰۵» یا «از فردا تا سه روز بعد» را بگویید؛ آمار امروز را جایگزین نمی‌کنم."
    try:
        # Ranges precede single-date matching so «از امروز تا فردا» stays a range.
        range_match = re.search(r"(?:از|بین)\s+(.+?)\s+تا\s+(.+)", n)
        if range_match:
            left = parse_period(range_match.group(1), today, context=context)
            right = parse_period(range_match.group(2), today, context=context)
            # Allow conventional abbreviated calendar ranges such as
            # «از ۲۸ تا ۳۰ شهریور ۱۴۰۴» without replacing an explicit old year.
            if not left.periods and not left.error and len(right.periods) == 1 and right.periods[0].kind == "day":
                day = number_value(range_match.group(1))
                if day is not None:
                    other = jdatetime.date.fromgregorian(date=date.fromisoformat(right.periods[0].start_date))
                    left = TemporalResult((_jalali_day(other.year, other.month, day, right.periods[0].assumed_year),), True)
            if not right.periods and not right.error and len(left.periods) == 1 and left.periods[0].kind == "day":
                day = _number_after(range_match.group(2))
                if day is not None:
                    other = jdatetime.date.fromgregorian(date=date.fromisoformat(left.periods[0].start_date))
                    right = TemporalResult((_jalali_day(other.year, other.month, day, left.periods[0].assumed_year),), True)
            if left.error or right.error or len(left.periods) != 1 or len(right.periods) != 1:
                return TemporalResult(explicit=True, error=invalid)
            if left.periods[0].assumed_year != right.periods[0].assumed_year:
                explicit_period = right.periods[0] if left.periods[0].assumed_year else left.periods[0]
                assumed_period = left.periods[0] if left.periods[0].assumed_year else right.periods[0]
                explicit_year = jdatetime.date.fromgregorian(date=date.fromisoformat(explicit_period.start_date)).year
                assumed_date = jdatetime.date.fromgregorian(date=date.fromisoformat(assumed_period.start_date))
                corrected = _month_period(explicit_year, assumed_date.month) if assumed_period.kind == "month" else _jalali_day(explicit_year, assumed_date.month, assumed_date.day)
                if left.periods[0].assumed_year:
                    left = TemporalResult((corrected,), True)
                else:
                    right = TemporalResult((corrected,), True)
            start, end = left.periods[0].start_date, right.periods[0].end_date
            if end is None or end < start:
                return TemporalResult(explicit=True, error="پایان بازه باید بعد از شروع آن باشد. لطفاً روز، ماه و سال هر دو طرف بازه را مشخص کنید.")
            return TemporalResult((Period(start, end, "range", left.periods[0].assumed_year or right.periods[0].assumed_year),), True)
        if re.search(r"\bتا\s+(?:امروز|فردا|دیروز|\d)", n):
            return TemporalResult(explicit=True, error="شروع این بازه مشخص نیست. بگویید از چه روزی تا چه روزی بررسی کنم.")
        numeric = re.findall(r"(?<!\d)(\d{1,4})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{1,4})(?!\d)", n)
        if numeric:
            periods = []
            for first, middle, last in numeric:
                a, b, c = int(first), int(middle), int(last)
                if a >= 1200:
                    year, month, day = a, b, c
                elif c >= 1200:
                    year, month, day = c, b, a
                else:
                    raise ValueError("ambiguous short year")
                if year >= 1700 and not 1700 <= year <= 2300:
                    raise ValueError("Gregorian year outside supported range")
                periods.append(_jalali_day(year, month, day) if year < 1700 else _day(date(year, month, day)))
            return TemporalResult(tuple(periods), True)
        month_matches = list(re.finditer(r"(?<!\w)(" + "|".join(MONTHS) + r")(?!\w)", n))
        if month_matches:
            if len(month_matches) > 1:
                return TemporalResult(explicit=True, error="برای چند تاریخ، لطفاً هر تاریخ را کامل بنویسید یا از عبارت «از ... تا ...» استفاده کنید.")
            match = month_matches[0]
            month = MONTHS.index(match.group(1)) + 1
            day = _number_before(n[:match.start()])
            year_value = _number_after(n[match.end():])
            if year_value is not None and year_value < 1200:
                raise ValueError("explicit year invalid")
            year = year_value if year_value is not None else current.year
            if day is not None:
                return TemporalResult((_jalali_day(year, month, day, year_value is None),), True)
            return TemporalResult((_month_period(year, month, assumed=year_value is None),), True)
        spoken = _speech_date(n)
        if spoken:
            return TemporalResult((_jalali_day(*spoken),), True)
        if "هزار" in n:
            return TemporalResult(explicit=True, error=invalid)
        if any(phrase in n for phrase in ("چند روز بعد", "چند روز دیگه", "چند روز دیگر", "چند روز آینده", "روزهای آینده", "روز های آینده", "رزروهای آینده", "رزرو های آینده", "نوبت های آینده", "نوبتهای آینده", "از فردا به بعد", "بعد از امروز", "آینده نزدیک")):
            return TemporalResult((Period((today + timedelta(days=1)).isoformat(), None, "upcoming", note="منظور از چند روز بعد را تمام روزهای بعد از امروز در نظر گرفتم"),), True)
        # A quantified period: three days later is one day; next three days is a range.
        quantified = re.search(r"(?P<number>(?:\d+|(?:" + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r")(?:\s+و\s+(?:" + "|".join(NUMBERS) + r"))*))\s+(?P<unit>روز|هفته)\s+(?P<direction>بعد|دیگه|دیگر|آینده|قبل|پیش|گذشته)", n)
        if quantified:
            count = number_value(quantified.group("number"))
            if count is None or not 1 <= count <= 366:
                raise ValueError("invalid relative span")
            length = count * (7 if quantified.group("unit") == "هفته" else 1)
            direction = quantified.group("direction")
            if direction in {"آینده", "گذشته"}:
                start = today + timedelta(days=1) if direction == "آینده" else today - timedelta(days=length)
                end = today + timedelta(days=length) if direction == "آینده" else today - timedelta(days=1)
                return TemporalResult((Period(start.isoformat(), end.isoformat(), "range"),), True)
            value = today + timedelta(days=length * (-1 if direction in {"قبل", "پیش"} else 1))
            return TemporalResult((_day(value),), True)
        weekday_match = re.search(r"(?<!\w)(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")(?!\w)", n)
        if weekday_match:
            weekday = WEEKDAYS[weekday_match.group(1)]
            week_start = today - timedelta(days=(today.weekday() - 5) % 7)
            if re.search(r"هفته\s+(بعد|آینده)", n):
                chosen = week_start + timedelta(days=7 + (weekday - 5) % 7)
            elif re.search(r"هفته\s+(قبل|پیش|گذشته)", n):
                chosen = week_start + timedelta(days=-7 + (weekday - 5) % 7)
            elif re.search(r"این\s+هفته", n):
                chosen = week_start + timedelta(days=(weekday - 5) % 7)
            elif re.search(r"(?:قبل|پیش|گذشته)", n):
                chosen = today - timedelta(days=(today.weekday() - weekday) % 7 or 7)
            else:
                chosen = today + timedelta(days=(weekday - today.weekday()) % 7)
            return TemporalResult((_day(chosen, note="تاریخ دقیق روز هفته در بالا آمده است"),), True)
        week = re.search(r"(?:(این)\s+هفته|هفته\s+(بعد|آینده|قبل|گذشته|پیش|جاری))", n)
        if week:
            shift = -7 if week.group(2) in {"قبل", "گذشته", "پیش"} else 7 if week.group(2) in {"بعد", "آینده"} else 0
            start = today - timedelta(days=(today.weekday() - 5) % 7) + timedelta(days=shift)
            return TemporalResult((Period(start.isoformat(), (start + timedelta(days=6)).isoformat(), "week", note="هفته از شنبه تا جمعه"),), True)
        month = re.search(r"(?:(این)\s+ماه|ماه\s+(بعد|آینده|قبل|گذشته|پیش|جاری))", n)
        if month:
            shift = -1 if month.group(2) in {"قبل", "گذشته", "پیش"} else 1 if month.group(2) in {"بعد", "آینده"} else 0
            absolute = current.year * 12 + current.month - 1 + shift
            return TemporalResult((_month_period(absolute // 12, absolute % 12 + 1),), True)
        year = re.search(r"امسال|پارسال|سال\s+(بعد|آینده|قبل|گذشته|جاری)", n)
        if year:
            shift = -1 if year.group(0) == "پارسال" or year.group(1) in {"قبل", "گذشته"} else 1 if year.group(1) in {"بعد", "آینده"} else 0
            y = current.year + shift
            start = jdatetime.date(y, 1, 1).togregorian()
            end = jdatetime.date(y + 1, 1, 1).togregorian() - timedelta(days=1)
            return TemporalResult((Period(start.isoformat(), end.isoformat(), "year"),), True)
        if context and context.start_date == context.end_date and re.search(r"روز\s+(بعدش|قبلش)|فردای\s+(آن|اون)", n):
            offset = -1 if "قبلش" in n else 1
            return TemporalResult((_day(date.fromisoformat(context.start_date) + timedelta(days=offset)),), True)
        relative = [(m.start(), m.group(0)) for m in re.finditer(r"پس فردا|امروز|پریروز|دیروز|فردا", n)]
        if relative:
            offsets = {"امروز": 0, "فردا": 1, "پس فردا": 2, "دیروز": -1, "پریروز": -2}
            return TemporalResult(tuple(_day(today + timedelta(days=offsets[word])) for _, word in relative), True)
        if any(word in n for word in ("آینده", "روز بعد", "بعدا", "بعداً")):
            return TemporalResult((Period((today + timedelta(days=1)).isoformat(), None, "upcoming"),), True)
        if re.search(r"\d\s*[/-]\s*\d|\b\d{4}\b|تاریخ|چند روز|چند هفته|هفته|ماه|گذشته|قبلا|قبلاً", n):
            return TemporalResult(explicit=True, error=invalid)
        return TemporalResult()
    except (ValueError, TypeError, OverflowError):
        return TemporalResult(explicit=True, error=invalid)
