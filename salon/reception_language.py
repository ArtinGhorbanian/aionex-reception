"""Pure parsing of normalized Persian requests. No ledger access or writes."""
from dataclasses import dataclass
import re


_PRICE = re.compile(
    r"قیمت|هزینه|تعرفه|چنده|مبلغ|چقد(?:ر)?ی?\s*(?:میشه|می شه|درمیاد|در میاد|می گیرین|میگیرین|می گیرید|میگیرید|توم|هست|است|حساب)"
    r"|چند\s*(?:تومن|تومان|درمیاد|در میاد|می گیرین|میگیرین|می گیرید|میشه|می شه)|چقد(?:ر)?\s*[؟?]?$"
)
_DURATION = re.compile(r"مدت(?: زمان|ش)?\b|چقدر\s*(?:زمان|وقت|طول)|چند\s*(?:دقیقه|ساعت)\s*(?:وقت|زمان|طول|می کش|میکش)")
_CONDITIONAL = re.compile(
    r"(?:لیست|فهرست|صف)\s*انتظار|رزرو\s*ذخیره|"
    r"(?<!\w)(?:در صورت|اگه|اگر|هر ?وقت|هر ?موقع|چنانچه)(?!\w).{0,85}"
    r"(?:کنسل|لغو|انصراف|(?:خالی|آزاد|جا باز)\s*(?:شد|بشه|شود|کرد))|"
    r"(?:کنسلی|نوبت خالی|نوبتی خالی|جا باز|خالی شد|آزاد شد).{0,42}(?:خبر|اطلاع|زنگ|پیام|بهم بگو)"
)
_LOOKUP = re.compile(r"وقت(?:ی)?\s*(?:خالی|آزاد|دار|هست|میدین|می دین)|(?:جا|نوبت)\s*(?:خالی|آزاد|دار|هست)|چه\s*(?:ساعت|زمان|وقت)|کی\s*(?:خالی|وقت|آزاد)|ساعت(?:ای|های)?\s*(?:خالی|آزاد)|خالیه|آزاده")
_WORDS = "یک دو سه چهار پنج شش هفت هشت نه ده یازده دوازده".split()
_HOUR = r"(?:[01]?\d|2[0-3]|" + "|".join(_WORDS) + r")"
_TIME = re.compile(
    r"(?<![\d/:])(?P<prefix>ساعت\s*|بعد\s*از\s*(?:ساعت\s*)?|قبل\s*از\s*(?:ساعت\s*)?|از\s+ساعت\s*)?"
    r"(?P<hour>" + _HOUR + r")(?P<minute>[:٫][0-5]\d|\s*و\s*(?:نیم|ربع))?(?![\w/:])"
)
_WINDOW = re.compile(
    r"(?<!\w)(?:بین|از)\s+(?:ساعت\s*)?(" + _HOUR + r")(?::([0-5]\d))?\s+(?:تا|و)\s+(?:ساعت\s*)?(" + _HOUR + r")(?::([0-5]\d))?(?!\w)")
_PARTS = (
    (r"بعد\s*از\s*ظهر|بعد\s*ظهر|بعدظهر", "بعدازظهر", 720, 1080),
    (r"عصر|غروب", "عصر", 960, 1200),
    (r"شب", "شب", 1080, 1440),
    (r"صبح", "صبح", 0, 720),
    (r"ظهر", "ظهر", 720, 840),
)
_ORDINAL = re.compile(r"^(?:(?:همون|همان|گزینه|ساعت)\s*)?(اول|دوم|سوم|چهارم|پنجم|ششم|آخر)ی?(?:\s*(?:رو|را|خوبه|باشه|میخوام|می خوام|لطفا|رزرو کن))*[.!، ]*$")


def date_text(text):
    """Keep clock ranges out of the Persian date-range parser."""
    return _WINDOW.sub(" ", text) if not re.search(r"\b(?:روز|هفته|ماه)\s+(?:آینده|بعد|دیگر|دیگه)", text) else text


def waitlist_request(text):
    return bool(_CONDITIONAL.search(text))


def price_request(text):
    return bool(_PRICE.search(text) or (_DURATION.search(text) and not re.search(r"چقدر (?:وقت|زمان) (?:آزاد|خالی)", text)))


def lookup_request(text):
    return bool(_LOOKUP.search(text))


def part_of_day(text):
    for pattern, name, start, end in _PARTS:
        if re.search(r"(?<!\w)(?:" + pattern + r")(?:ها|ا)?(?!\w)", text):
            return name, start, end
    return "", 0, 1440


def quote_followup(text):
    if len(text) > 100:
        return False
    rest = re.sub(r"پس ?فردا|فردا|امروز|برای|صبح|عصر|شب|بعد ?از ?ظهر|چطور|چی|چه|ساعت|زمان|هایی|وقت|دارین|دارید|خالی|آزاد|هست|قیمتش|چنده|چقدر|می کشه|طول|مدتش", "", text)
    return not rest.strip(" 0123456789:؟?،.و")


def ordinal(text):
    match = _ORDINAL.fullmatch(text)
    if not match:
        return None
    return {"اول": 0, "دوم": 1, "سوم": 2, "چهارم": 3, "پنجم": 4, "ششم": 5, "آخر": -1}[match[1]]


def minutes(value):
    return int(value[:2]) * 60 + int(value[3:5])


@dataclass(frozen=True)
class TimeRequest:
    start: int = 0
    end: int = 1440
    wanted: str = ""
    label: str = ""

    def shortlist(self, times):
        usable = [t for t in times if self.start <= minutes(t) < self.end]
        if self.wanted:
            usable.sort(key=lambda t: (abs(minutes(t) - minutes(self.wanted)), t))
            return sorted(usable[:4])
        if len(usable) <= 6:
            return usable
        # Show a spread of valid starts, including the earliest and latest.
        return [usable[round(i * (len(usable) - 1) / 5)] for i in range(6)]


def time_request(text):
    label, start, end = part_of_day(text)
    window = _WINDOW.search(text)
    if window:
        def clock(hour, minute):
            h = int(hour) if hour.isdigit() else _WORDS.index(hour) + 1
            if label in ("ظهر", "بعدازظهر", "عصر", "شب") and 0 < h < 12:
                h += 12
            return h * 60 + int(minute or 0)
        lower, upper = clock(window[1], window[2]), clock(window[3], window[4])
        return TimeRequest(lower, upper + 1, label=f"بازهٔ {lower//60:02d}:{lower%60:02d} تا {upper//60:02d}:{upper%60:02d}")

    for match in _TIME.finditer(text):
        prefix, hour, minute = match["prefix"] or "", match["hour"], match["minute"] or ""
        if not (prefix or minute or (label and re.match(r"\s*(?:صبح|عصر|شب|بعد\s*از\s*ظهر|ظهر)", text[match.end():]))):
            continue
        h = int(hour) if hour.isdigit() else _WORDS.index(hour) + 1
        m = 30 if "نیم" in minute else 15 if "ربع" in minute else int(minute[1:] or 0)
        if label in ("ظهر", "بعدازظهر", "عصر", "شب") and 0 < h < 12:
            h += 12
        stamp = f"{h:02d}:{m:02d}"
        if "بعد" in prefix or "قبل" in prefix or prefix.startswith("از") or re.match(r"\s*به بعد", text[match.end():]):
            if "قبل" in prefix:
                return TimeRequest(start, min(end, h * 60 + m), label="قبل از " + stamp)
            return TimeRequest(max(start, h * 60 + m + int("بعد" in prefix)), end, label="از " + stamp + " به بعد")
        return TimeRequest(start, end, stamp, label)
    return TimeRequest(start, end, label=label)
