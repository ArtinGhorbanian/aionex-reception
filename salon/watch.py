"""One-shot, explicitly requested availability notices, independent of booking.

Each claim commits *before* external delivery. An ambiguous timeout or process
exit cannot safely be retried. Only a transport's definite rejection can requeue
a notice. Opening a slot never changes, cancels or reserves an appointment.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import re
from uuid import uuid4

from .store import DIGITS, NotFound, StaffSelectionRequired, StoreError
from .temporal import fa, jalali_label


_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_TELEGRAM = re.compile(r"tg:([1-9][0-9]*):([1-9][0-9]*)")
_LIVE = "status IN ('waiting','sending')"
_RETRY_DELAYS = (15, 60, 240)
_CLAIM_SECONDS = 120
_FIELDS = ('id', 'status', 'service_id', 'day', 'date_to', 'start', 'end', 'staff_id', 'desk_entry_id')


def _clock(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().translate(DIGITS)
        if _CLOCK.fullmatch(value):
            return value
    raise StoreError('ساعت را به شکل «۱۴:۳۰» وارد کنید.')


def provider_delay(response):
    """Read Telegram's retry interval without exposing a response or credentials."""
    try:
        delay = response.json().get("parameters", {}).get("retry_after")
    except (ValueError, AttributeError, TypeError):
        return 0
    return delay if type(delay) is int and 0 < delay <= 2**31 - 1 else 0


def _identity(owner):
    if not isinstance(owner, str) or not owner or len(owner) > 240 or not owner.isprintable() or owner != owner.strip():
        raise StoreError('شناسهٔ گفت‌وگو معتبر نیست.')
    return owner


def _entry(row):
    # No claim credentials, phone numbers or account identifiers in responses.
    return {k: row[k] for k in _FIELDS}


def _installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='availability_watch'").fetchone()


def _install(db):
    # This can run inside an atomic invitation redemption. Never executescript.
    db.execute("""CREATE TABLE availability_watch (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, service_id TEXT NOT NULL REFERENCES services(id),
        day TEXT NOT NULL, date_to TEXT NOT NULL, start TEXT, end TEXT, staff_id TEXT REFERENCES staff(id),
        desk_entry_id TEXT, invited INTEGER NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('waiting','sending','cancelled','expired','sent','failed','unknown')),
        due INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, token TEXT UNIQUE, claimed INTEGER)""")
    db.execute("CREATE INDEX watch_pending ON availability_watch(status,owner,due)")
    db.execute("CREATE INDEX watch_desk ON availability_watch(desk_entry_id)")
    db.execute(f"CREATE UNIQUE INDEX watch_desk_active ON availability_watch(desk_entry_id) WHERE {_LIVE}")
    db.execute(f"""CREATE UNIQUE INDEX watch_active ON availability_watch(
        owner, service_id, day, date_to, ifnull(start,'00:00'), ifnull(end,'23:59'), ifnull(staff_id,''))
        WHERE {_LIVE}""")


class AvailabilityWatch:
    """The owner is a server-derived chat identity, never an address from text."""

    def __init__(self, store):
        self.store = store

    @staticmethod
    def _expire(db, now):
        db.execute("""UPDATE availability_watch SET status='expired'
                      WHERE status='waiting' AND expires<=?""", (now,))
        db.execute("""UPDATE availability_watch SET status='unknown',token=NULL
                      WHERE status='sending' AND claimed<=?""", (now - _CLAIM_SECONDS,))

    @staticmethod
    def _matches_desk(db, row):
        match = _TELEGRAM.fullmatch(row['owner'])
        if not match or not db.execute("SELECT 1 FROM sqlite_master WHERE name='desk_waitlist'").fetchone():
            return False
        desk = db.execute("SELECT * FROM desk_waitlist WHERE id=? AND status='waiting'",
                          (row['desk_entry_id'],)).fetchone()
        if (not desk or desk['service_id'] != row['service_id'] or desk['staff_id'] != row['staff_id']
                or desk['date_from'] > row['day'] or desk['date_to'] != row['date_to']):
            return False
        user = match[2]
        customer = db.execute("SELECT telegram_id FROM customers WHERE phone=?", (desk['phone'],)).fetchone()
        if customer and customer['telegram_id']:
            return customer['telegram_id'] == user
        # A fresh invitation may establish consent for an unlinked number. It
        # must never override a link to a different customer in either direction.
        return bool(row['invited']) and not db.execute(
            "SELECT 1 FROM customers WHERE telegram_id=? AND phone<>'' AND phone<>?",
            (user, desk['phone'])).fetchone()

    def _options(self, db, row):
        sid = row['service_id']
        service = db.execute("SELECT * FROM services WHERE id=? AND active=1", (sid,)).fetchone()
        if not service:
            raise NotFound('خدمت فعال پیدا نشد.')
        allowed = self.store._allowed_staff(db, sid)
        if row['staff_id'] or not allowed:
            self.store._validate_service_staff(db, sid, row['staff_id'])
            choices = [row['staff_id']]
        else:
            choices = [s['id'] for s in self.store.list_staff(True) if s['id'] in allowed]
            if not choices:
                raise StaffSelectionRequired('برای این خدمت همکار فعالی در دسترس نیست.')
        return service, choices

    def _find(self, db, row, now, settings, choices):
        # The store owns duration, buffer, closure, staff and calendar rules.
        first = max(now.date(), date.fromisoformat(row['day']))
        last = min(date.fromisoformat(row['date_to']), now.date() + timedelta(days=settings['booking_max_days']))
        # Only assigned slots can collide with the customer's appointment
        # under another staff member. A desk invite may refer to a phone-only
        # customer, so resolve both identifiers inside the transaction.
        account = contact = None
        if choices != [None]:
            target = re.fullmatch(r"(?:tg:[0-9]+:([0-9]+)|demo:[0-9]+:([0-9]+):[^:]+)", row['owner'])
            if target:
                account = db.execute("SELECT id FROM customers WHERE telegram_id=?", (target[1] or target[2],)).fetchone()
            if row['desk_entry_id']:
                contact = db.execute("""SELECT c.id FROM customers c JOIN desk_waitlist d ON c.phone=d.phone
                                        WHERE d.id=?""", (row['desk_entry_id'],)).fetchone()
        for i in range((last - first).days + 1):
            day = first + timedelta(days=i)
            if day.weekday() not in settings['work_days']:
                continue
            slots = []
            for staff in choices:
                for slot in self.store.available_slots(day, row['service_id'], staff):
                    if not (row['start'] or '00:00') <= slot['time'] <= (row['end'] or '23:59'):
                        continue
                    if (account or contact) and db.execute("""SELECT 1 FROM appointments
                            WHERE customer_id IN (?,?) AND status IN ('scheduled','confirmed','arrived','completed')
                            AND start_at<? AND unixepoch(end_at)+buffer_after_minutes*60>unixepoch(?)""",
                            (account and account[0], contact and contact[0], self.store._utc(slot['occupied_until']),
                             self.store._utc(slot['start_at']))).fetchone():
                        continue
                    slots.append(slot)
                    break
            if slots:
                return min(slots, key=lambda x: x['start_at'])
        return None

    def subscribe(self, owner, service_id, day, *, consent, start=None, end=None, staff_id=None,
                  desk_entry_id=None, date_to=None, invited=False):
        if consent is not True:
            raise StoreError('برای دریافت اعلان باید خودتان آن را تأیید کنید.')
        owner = _identity(owner)
        start, end = _clock(start), _clock(end)
        if start and end and start > end:
            raise StoreError('بازهٔ ساعت معتبر نیست.')
        if day is None or day == '' or (desk_entry_id is not None and not desk_entry_id):
            raise StoreError('روز یا درخواست فهرست انتظار معتبر نیست.')
        first = self.store._day(day)
        last = self.store._day(date_to) if date_to is not None else first
        with self.store.connection(write=True) as db:
            clock = self.store.now()
            now = int(clock.timestamp())
            settings = self.store.settings()
            if not settings['business_hours_confirmed']:
                raise StoreError('اعلان زمان‌های آزاد پس از تأیید ساعت کاری سالن فعال می‌شود.')
            limit = 366 if desk_entry_id else settings['booking_max_days']
            if (last < first or last < clock.date() or last > clock.date() + timedelta(days=limit)
                    or (not desk_entry_id and last != first)):
                raise StoreError('روز درخواست باید در بازهٔ مجاز رزرو باشد.')
            expiry = datetime.combine(last, time.fromisoformat(end or '23:59'), self.store.timezone)
            if expiry <= clock:
                raise StoreError('زمان درخواستی گذشته است.')
            row = dict(id=uuid4().hex, owner=owner, service_id=str(service_id), day=first.isoformat(),
                       date_to=last.isoformat(), start=start, end=end, staff_id=str(staff_id) if staff_id else None,
                       desk_entry_id=desk_entry_id, invited=int(invited is True and bool(desk_entry_id)),
                       created=now, due=now, expires=int(expiry.timestamp()), status='waiting')
            if desk_entry_id and not self._matches_desk(db, row):
                raise StoreError('این درخواست انتظار برای این گفت‌وگو معتبر نیست.')
            if not _installed(db):
                _install(db)
            self._expire(db, now)
            current = db.execute(f"""SELECT * FROM availability_watch WHERE {_LIVE} AND owner=:owner
                    AND day=:day AND date_to=:date_to
                    AND ifnull(start,'00:00')=ifnull(:start,'00:00')
                    AND ifnull(end,'23:59')=ifnull(:end,'23:59')
                    AND service_id=:service_id AND staff_id IS :staff_id""", row).fetchone()
            if current:
                if desk_entry_id and current['desk_entry_id'] != desk_entry_id:
                    raise StoreError('برای این بازه از قبل اعلان فعالی دارید.')
                return dict(_entry(current), created=False, slot=None)
            service, choices = self._options(db, row)
            if not desk_entry_id:
                # Reject an impossible clock instead of promising an alert that
                # can never fire on this salon's appointment grid.
                cursor = datetime.combine(first, time.fromisoformat(settings['opening_time']), self.store.timezone)
                closing = datetime.combine(first, time.fromisoformat(settings['closing_time']), self.store.timezone)
                duration = timedelta(minutes=service['duration_minutes'] + service['buffer_after_minutes'])
                step = timedelta(minutes=settings['slot_step_minutes'])
                while cursor <= clock or cursor.strftime('%H:%M') < (start or '00:00'):
                    cursor += step
                    if cursor >= closing:
                        break
                if first.weekday() not in settings['work_days'] or cursor > expiry or cursor + duration > closing:
                    raise StoreError('در این بازه شروع نوبت با ساعت کاری یا مدت خدمت سازگار نیست.')
                slot = self._find(db, row, clock, settings, choices)
                if slot:
                    return dict(_entry(row), id=None, created=False, status='available', slot=slot)
            db.execute("""INSERT INTO availability_watch
                (id,owner,service_id,day,date_to,start,end,staff_id,desk_entry_id,invited,created,due,expires,status)
                VALUES (:id,:owner,:service_id,:day,:date_to,:start,:end,:staff_id,:desk_entry_id,:invited,
                        :created,:due,:expires,:status)""", row)
            return dict(_entry(row), created=True, slot=None)

    def _cancel(self, condition, args):
        with self.store.connection(write=True) as db:
            if not _installed(db):
                return 0
            self._expire(db, int(self.store.now().timestamp()))
            return db.execute(f"""UPDATE availability_watch SET status='cancelled',token=NULL
                                  WHERE {_LIVE} AND {condition}""", args).rowcount

    def cancel(self, owner, watch_id=None):
        return self._cancel('owner=? AND (? IS NULL OR id=?)', (_identity(owner), watch_id, watch_id))

    def cancel_desk(self, desk_entry_id):
        return self._cancel('desk_entry_id=?', (desk_entry_id,))

    def desk_statuses(self, entry_ids):
        ids = list(entry_ids)
        result = {}
        with self.store.connection() as db:
            if ids and _installed(db):
                now = int(self.store.now().timestamp())
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    marks = ','.join('?' for _ in chunk)
                    for row in db.execute(f"""SELECT desk_entry_id,status,expires,claimed FROM availability_watch
                                             WHERE desk_entry_id IN ({marks}) ORDER BY rowid""", chunk):
                        status = row['status']
                        if status == 'waiting' and row['expires'] <= now:
                            status = 'expired'
                        if status == 'sending' and row['claimed'] <= now - _CLAIM_SECONDS:
                            status = 'unknown'
                        result[row['desk_entry_id']] = status
        return result

    def desk_status(self, desk_entry_id):
        return self.desk_statuses([desk_entry_id]).get(desk_entry_id)

    def owners(self, prefix=''):
        with self.store.connection() as db:
            if not _installed(db):
                return []
            now = int(self.store.now().timestamp())
            return [row[0] for row in db.execute("""SELECT owner FROM availability_watch
                WHERE status='waiting' AND due<=? AND expires>? AND substr(owner,1,length(?))=?
                GROUP BY owner ORDER BY min(rowid)""", (now, now, prefix, prefix))]

    def active(self, owner):
        owner = _identity(owner)
        with self.store.connection() as db:
            if not _installed(db):
                return []
            now = int(self.store.now().timestamp())
            return [_entry(row) for row in db.execute("""SELECT * FROM availability_watch
                WHERE owner=? AND ((status='waiting' AND expires>?) OR (status='sending' AND claimed>?))
                ORDER BY rowid""", (owner, now, now - _CLAIM_SECONDS))]

    def can_send(self, owner, token):
        """Check consent again after an asynchronous reservation or identity lookup."""
        with self.store.connection() as db:
            now = int(self.store.now().timestamp())
            return _installed(db) and db.execute("""SELECT 1 FROM availability_watch
                WHERE token=? AND owner=? AND status='sending' AND expires>? AND claimed>?""",
                (token, _identity(owner), now, now - _CLAIM_SECONDS)).fetchone() is not None

    def claim(self, owner):
        """Recheck under the same writer lock used for booking. Send outside it."""
        owner = _identity(owner)
        with self.store.connection(write=True) as db:
            if not _installed(db):
                return None
            clock = self.store.now()
            now = int(clock.timestamp())
            self._expire(db, now)
            rows = db.execute("""SELECT * FROM availability_watch WHERE owner=? AND status='waiting'
                                 AND due<=? ORDER BY rowid""", (owner, now)).fetchall()
            if not rows:
                return None
            settings = self.store.settings()
            if not settings['business_hours_confirmed']:
                return None
            for row in rows:
                if row['desk_entry_id'] and not self._matches_desk(db, row):
                    db.execute("UPDATE availability_watch SET status='cancelled' WHERE id=?", (row['id'],))
                    continue
                try:
                    service, choices = self._options(db, row)
                except (NotFound, StaffSelectionRequired):
                    continue
                slot = self._find(db, row, clock, settings, choices)
                if slot is None:
                    continue
                day = jalali_label(slot['start_at'][:10])
                staff = ''
                if slot['staff_id']:
                    name = db.execute('SELECT name FROM staff WHERE id=?', (slot['staff_id'],)).fetchone()[0]
                    staff = f' با {name}'
                message = (f'برای {service["name"]}{staff} در {day} ساعت {fa(slot["time"])} وقت آزاد پیدا شد.\n'
                           'این ساعت برای شما نگه داشته نشده است. هنگام رزرو، زمان آزاد دوباره بررسی می‌شود.')
                token = uuid4().hex
                db.execute("""UPDATE availability_watch SET status='sending',token=?,claimed=?,
                              attempts=attempts+1 WHERE id=?""", (token, now, row['id']))
                return dict(_entry(row), status='sending', token=token, owner=owner, slot=slot, message=message)
            return None

    def finish(self, token, outcome='sent', *, retry_after=0):
        """Only retry a *confirmed* non-delivery. A token can be consumed once."""
        if outcome not in ('sent', 'failed', 'unknown', 'retry'):
            raise StoreError('نتیجهٔ ارسال اعلان معتبر نیست.')
        with self.store.connection(write=True) as db:
            if not _installed(db):
                return False
            now = int(self.store.now().timestamp())
            self._expire(db, now)
            row = db.execute("SELECT * FROM availability_watch WHERE status='sending' AND token=?", (token,)).fetchone()
            if not row:
                return False
            due = now
            if outcome == 'retry':
                attempt = row['attempts']
                if attempt > len(_RETRY_DELAYS):
                    outcome = 'failed'
                else:
                    due += max(_RETRY_DELAYS[attempt - 1], int(retry_after or 0))
                    outcome = 'waiting' if due < row['expires'] else 'expired'
            db.execute("UPDATE availability_watch SET status=?,due=?,token=NULL WHERE id=?",
                       (outcome, due, row['id']))
            entry_id = row['desk_entry_id']
            if outcome == 'sent' and entry_id and self._matches_desk(db, row):
                stamp = self.store._utc(self.store.now())
                db.execute("""UPDATE desk_waitlist SET status='contacted',version=version+1,updated_at=?
                              WHERE id=? AND status='waiting'""", (stamp, entry_id))
                details = json.dumps({'status': 'contacted', 'source': 'automatic_waitlist'})
                db.execute("""INSERT INTO desk_audit(actor_role,action,entity_type,entity_id,details,created_at)
                              VALUES ('system','waitlist_updated','waitlist',?,?,?)""", (entry_id, details, stamp))
            return True
