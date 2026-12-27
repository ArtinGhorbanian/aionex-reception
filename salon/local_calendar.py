"""Jalali calendar and private ICS export over the existing local salon facts.

No authorization, provider client or external synchronization is involved. Old
Google identifiers and busy blocks are preserved exactly as they were stored.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re

import jdatetime

from .store import StoreError


MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
          "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")
WEEKDAYS = ("شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه")
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _escape_text(value):
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _fold_line(line):
    """Fold at 75 UTF-8 octets, never inside a multibyte Persian character."""
    lines, current, length = [], "", 0
    for character in line:
        size = len(character.encode("utf-8"))
        if length + size > 75:
            lines.append(current)
            current, length = " ", 1
        current += character
        length += size
    lines.append(current)
    return "\r\n".join(lines)


def _timestamp(value):
    instant = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise StoreError("زمان ذخیره‌شده برای خروجی تقویم منطقه زمانی ندارد.")
    return instant.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class LocalCalendar:
    def __init__(self, store, config=None):
        self.store = store
        self.config = config

    def status(self):
        with self.store.connection() as db:
            blocks = db.execute("SELECT COUNT(*) FROM calendar_blocks").fetchone()[0]
            closures = db.execute("SELECT COUNT(*) FROM desk_closures WHERE deleted_at IS NULL").fetchone()[0]
            appointments = db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
        return {
            "provider": "local", "source": "sqlite", "mode": "local", "name": "تقویم داخلی سالن",
            "configured": True, "connected": True, "requires_auth": False, "authorized": True,
            "automatic": True, "last_sync_at": None, "error": None,
            "timezone": self.store.timezone_name, "preserved_blocks_count": blocks,
            "calendar_blocks_count": blocks + closures, "closures_count": closures, "appointments_count": appointments,
            "message": "تقویم داخلی فعال است؛ نوبت‌ها مستقیم و بدون ورود به حساب دیگری ثبت می‌شوند.",
        }

    def sync(self):
        return {**self.status(), "complete": True, "refreshed": True, "synced": 0,
                "refreshed_at": self.store.now().isoformat(timespec="seconds")}

    def push_appointment(self, appointment_id):
        appointment = self.store.get_appointment(appointment_id)
        return {"provider": "local", "synced": True, "appointment_id": appointment["id"],
                "message": "نوبت در تقویم داخلی سالن ذخیره شده است."}

    def _month_bounds(self, year=None, month=None):
        if (year is None) != (month is None):
            raise StoreError("سال و ماه تقویم را با هم مشخص کنید.")
        if year is None:
            today = jdatetime.date.fromgregorian(date=self.store.now().date())
            year, month = today.year, today.month
        if type(year) is not int or type(month) is not int or not 1 <= month <= 12:
            raise StoreError("سال یا ماه شمسی معتبر نیست.")
        try:
            first = jdatetime.date(year, month, 1)
            following = jdatetime.date(year + 1, 1, 1) if month == 12 else jdatetime.date(year, month + 1, 1)
            start = first.togregorian()
            end = following.togregorian() - timedelta(days=1)
        except (ValueError, OverflowError, TypeError):
            raise StoreError("سال یا ماه شمسی خارج از بازه معتبر است.") from None
        return year, month, start, end

    def month(self, year=None, month=None):
        year, month, start, end = self._month_bounds(year, month)
        today = self.store.now().date()
        days, intervals = [], []
        for index in range((end - start).days + 1):
            day = start + timedelta(days=index)
            lower, upper = self.store._bounds(day)
            intervals.extend((day.isoformat(), lower, upper))
            days.append({"date": day.isoformat(), "jalali_day": index + 1,
                         "weekday": (day.weekday() + 2) % 7, "is_today": day == today})
        # A 29/30/31-row day table keeps counts exact without loading or capping
        # customer appointments. Python supplies timezone-aware midnight bounds,
        # including historic Tehran daylight-saving dates.
        values = ",".join("(?,?,?)" for _ in days)
        with self.store.connection() as db:
            rows = db.execute("""WITH days(day,lower_bound,upper_bound) AS (VALUES """ + values + """)
                SELECT d.day AS date, COUNT(a.id) AS appointment_count,
                COALESCE(SUM(a.status IN ('scheduled','confirmed','arrived')),0) AS reserved,
                COALESCE(SUM(a.status='completed'),0) AS completed,
                COALESCE(SUM(a.status='cancelled'),0) AS cancelled,
                (SELECT COUNT(*) FROM calendar_blocks b WHERE b.start_at<d.upper_bound AND b.end_at>d.lower_bound)
                  + (SELECT COUNT(*) FROM desk_closures b WHERE b.deleted_at IS NULL
                     AND b.start_at<d.upper_bound AND b.end_at>d.lower_bound) AS blocked_count,
                (SELECT COUNT(*) FROM desk_closures b WHERE b.deleted_at IS NULL AND b.staff_id IS NULL
                     AND b.start_at<d.upper_bound AND b.end_at>d.lower_bound) AS closure_count,
                (SELECT COUNT(*) FROM desk_closures b WHERE b.deleted_at IS NULL AND b.staff_id IS NOT NULL
                     AND b.start_at<d.upper_bound AND b.end_at>d.lower_bound) AS staff_timeoff_count
                FROM days d LEFT JOIN appointments a ON a.start_at>=d.lower_bound AND a.start_at<d.upper_bound
                GROUP BY d.day ORDER BY d.day""", intervals).fetchall()
            counts = {row["date"]: dict(row) for row in rows}
            block_count = db.execute("SELECT COUNT(*) FROM calendar_blocks").fetchone()[0]
        return {"year": year, "month": month, "title": MONTHS[month - 1] + " " + str(year).translate(PERSIAN_DIGITS),
                "start_date": start.isoformat(), "end_date": end.isoformat(), "timezone": self.store.timezone_name,
                "weekday_system": "saturday_zero", "weekdays": list(WEEKDAYS),
                "days": [{**day, **counts[day["date"]]} for day in days],
                "totals": self.store.report_stats(start, end), "preserved_blocks_count": block_count}

    def export_ics(self, start_date=None, end_date=None):
        """Return a complete bounded UTF-8 iCalendar file, without customer PII."""
        if start_date is None and end_date is None:
            _, _, start, end = self._month_bounds()
        elif start_date is None or end_date is None:
            raise StoreError("تاریخ شروع و پایان خروجی تقویم را با هم مشخص کنید.")
        else:
            start, end = self.store._day(start_date), self.store._day(end_date)
        if end < start:
            raise StoreError("تاریخ پایان خروجی باید برابر یا بعد از تاریخ شروع باشد.")
        if (end - start).days >= 366:
            raise StoreError("هر خروجی تقویم حداکثر ۳۶۶ روز را پوشش می‌دهد؛ بازه کوتاه‌تری انتخاب کنید.")
        lower, upper = self.store._bounds(start)[0], self.store._bounds(end)[1]
        with self.store.connection() as db:
            # No UI-list limit: export every matching record in this bounded range.
            appointments = db.execute("""SELECT a.id,a.start_at,a.end_at,a.status,a.created_at,a.updated_at,s.name AS service_name
                FROM appointments a JOIN services s ON s.id=a.service_id
                WHERE a.start_at<? AND a.end_at>? ORDER BY a.start_at,a.id""", (upper, lower)).fetchall()
            blocks = db.execute("SELECT external_id,start_at,end_at,updated_at FROM calendar_blocks WHERE start_at<? AND end_at>? ORDER BY start_at,external_id",
                                (upper, lower)).fetchall()
            closures = db.execute('''SELECT id,start_at,end_at,staff_id,created_at,deleted_at FROM desk_closures
                WHERE start_at<? AND end_at>? ORDER BY start_at,id''', (upper, lower)).fetchall()
        settings = self.store.settings()
        stamp = _timestamp(self.store.now())
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Aionex//Local Salon Calendar//FA",
                 "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:" + _escape_text(settings["salon_name"]),
                 "X-WR-TIMEZONE:" + _escape_text(self.store.timezone_name)]

        def uid(kind, key):
            digest = sha256(f"{settings['instance_id']}:{kind}:{key}".encode("utf-8")).hexdigest()
            return digest + "@salon.local"

        for appointment in appointments:
            state = appointment["status"]
            cancelled = state in ("cancelled", "no_show")
            status = "CANCELLED" if cancelled else "TENTATIVE" if state == "scheduled" else "CONFIRMED"
            lines.extend(["BEGIN:VEVENT", "UID:" + uid("appointment", appointment["id"]), "DTSTAMP:" + stamp,
                "CREATED:" + _timestamp(appointment["created_at"]), "LAST-MODIFIED:" + _timestamp(appointment["updated_at"]),
                "DTSTART:" + _timestamp(appointment["start_at"]), "DTEND:" + _timestamp(appointment["end_at"]),
                "SUMMARY:" + _escape_text(appointment["service_name"]), "CLASS:PRIVATE", "STATUS:" + status,
                "TRANSP:" + ("TRANSPARENT" if cancelled else "OPAQUE"), "X-SALON-STATUS:" + state.upper(), "END:VEVENT"])
        for block in blocks:
            lines.extend(["BEGIN:VEVENT", "UID:" + uid("busy", block["external_id"]), "DTSTAMP:" + stamp,
                "LAST-MODIFIED:" + _timestamp(block["updated_at"]), "DTSTART:" + _timestamp(block["start_at"]),
                "DTEND:" + _timestamp(block["end_at"]), "SUMMARY:" + _escape_text("زمان مسدودشده از تقویم قبلی"),
                "CLASS:PRIVATE", "STATUS:CONFIRMED", "TRANSP:OPAQUE", "X-SALON-SOURCE:PRESERVED-BUSY", "END:VEVENT"])
        for closure in closures:
            cancelled = closure['deleted_at'] is not None
            staff_only = closure['staff_id'] is not None
            # Do not disclose the employee's name or potentially private reason.
            # Staff leave is informational in a shared calendar, not whole-salon
            # occupancy. Deleted records retain their UID so imports can cancel.
            lines.extend(["BEGIN:VEVENT", "UID:" + uid("closure", closure['id']), "DTSTAMP:" + stamp,
                "LAST-MODIFIED:" + _timestamp(closure['deleted_at'] or closure['created_at']),
                "DTSTART:" + _timestamp(closure['start_at']), "DTEND:" + _timestamp(closure['end_at']),
                "SUMMARY:" + _escape_text('مرخصی یکی از همکاران' if staff_only else 'بازه تعطیلی سالن'),
                "CLASS:PRIVATE", "STATUS:" + ('CANCELLED' if cancelled else 'CONFIRMED'),
                "TRANSP:" + ('TRANSPARENT' if cancelled or staff_only else 'OPAQUE'),
                "X-SALON-SOURCE:AVAILABILITY", "X-SALON-SCOPE:" + ('STAFF' if staff_only else 'SALON'), "END:VEVENT"])
        lines.append("END:VCALENDAR")
        return ("\r\n".join(_fold_line(line) for line in lines) + "\r\n").encode("utf-8")
