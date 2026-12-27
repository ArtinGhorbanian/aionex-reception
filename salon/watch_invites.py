"""Private, expiring opt-in commands for staff-created waitlist entries.

Staff share a command out of band. No Telegram recipient is inferred from
contact data. Only the authenticated bot may redeem for its current sender.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import re
import secrets

from .store import NotFound, StoreError


_BAD = 'این دعوت معتبر نیست یا اعتبارش تمام شده است. از پذیرش دعوت تازه بگیرید.'
_COMMAND = re.compile(r'/wait\s+([A-Za-z0-9_-]{32})', re.ASCII)
_OWNER = re.compile(r'tg:([1-9][0-9]{0,18}):([1-9][0-9]{0,18})')


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS desk_watch_invites (
        entry_id TEXT PRIMARY KEY REFERENCES desk_waitlist(id),
        digest TEXT UNIQUE NOT NULL, bot_id TEXT NOT NULL, expires_at REAL NOT NULL)''')


def _digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def _check_entry(db, entry_id, expected_version):
    entry = db.execute('SELECT * FROM desk_waitlist WHERE id=?', (entry_id,)).fetchone()
    if not entry:
        raise NotFound('درخواست فهرست انتظار پیدا نشد.')
    if entry['version'] != expected_version:
        raise StoreError('این درخواست تغییر کرده است. فهرست را تازه کنید.')
    return entry


def _touch(db, entry_id, now):
    db.execute('UPDATE desk_waitlist SET version=version+1,updated_at=? WHERE id=?', (now, entry_id))


def issue(desk, entry_id, expected_version, *, actor_role, bot_id):
    from .watch import AvailabilityWatch

    role = desk._actor(actor_role)
    if type(bot_id) is not int or bot_id < 1:
        raise StoreError('ابتدا از تنظیمات مدیر، بات تلگرام را روشن کنید.')
    store = desk.store
    with store.connection(write=True) as db:
        now = store.now()
        entry = _check_entry(db, entry_id, expected_version)
        if entry['status'] != 'waiting' or entry['date_to'] < now.date().isoformat():
            raise StoreError('فقط برای درخواست باز با تاریخ معتبر می‌توانید دعوت بسازید.')
        if not store.settings()['business_hours_confirmed']:
            raise StoreError('ابتدا مدیر سالن باید ساعت کاری را تأیید کند.')
        if not db.execute('SELECT 1 FROM services WHERE id=? AND active=1', (entry['service_id'],)).fetchone():
            raise StoreError('خدمت این درخواست غیرفعال است.')
        desk._staff(db, entry['staff_id'])
        if entry['staff_id'] is not None:
            store._validate_service_staff(db, entry['service_id'], entry['staff_id'])
        if AvailabilityWatch(store).desk_status(entry_id) in ('waiting', 'sending'):
            raise StoreError('اعلان این درخواست فعال است. فهرست را تازه کنید.')
        token = secrets.token_urlsafe(24)
        expires = now + timedelta(minutes=15)
        db.execute('DELETE FROM desk_watch_invites WHERE entry_id=?', (entry_id,))
        db.execute('INSERT INTO desk_watch_invites(entry_id,digest,bot_id,expires_at) VALUES (?,?,?,?)',
                   (entry_id, _digest(token), str(bot_id), expires.timestamp()))
        _touch(db, entry_id, store._utc(now))
        desk._audit(db, role, 'invite_created', 'waitlist', entry_id, {})
        return {'command': '/wait ' + token, 'expires_at': expires.isoformat(), 'version': expected_version + 1}


def deactivate(store, db, entry_id):
    from .watch import AvailabilityWatch

    revoked = db.execute('DELETE FROM desk_watch_invites WHERE entry_id=?', (entry_id,)).rowcount
    return revoked + AvailabilityWatch(store).cancel_desk(entry_id)


def withdraw(desk, entry_id, expected_version, *, actor_role):
    role = desk._actor(actor_role)
    with desk.store.connection(write=True) as db:
        _check_entry(db, entry_id, expected_version)
        if not deactivate(desk.store, db, entry_id):
            raise StoreError('دعوت یا اعلان فعالی برای توقف وجود ندارد. فهرست را تازه کنید.')
        _touch(db, entry_id, desk.store._utc(desk.store.now()))
        desk._audit(db, role, 'invite_withdrawn', 'waitlist', entry_id, {})
        return {'version': expected_version + 1}


def redeem(store, raw_text, owner):
    """Call only for a verified private Telegram sender, before logging text."""
    from .watch import AvailabilityWatch

    command = _COMMAND.fullmatch(raw_text.strip()) if isinstance(raw_text, str) else None
    target = _OWNER.fullmatch(owner) if isinstance(owner, str) else None
    if not command or not target:
        return _BAD
    bot, user = target.groups()
    try:
        with store.connection(write=True) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_watch_invites'").fetchone():
                return _BAD
            now = store.now()
            today = now.date().isoformat()
            entry = db.execute("""SELECT w.* FROM desk_watch_invites i JOIN desk_waitlist w ON w.id=i.entry_id
                WHERE i.digest=? AND i.bot_id=? AND i.expires_at>? AND w.status='waiting' AND w.date_to>=?""",
                (_digest(command[1]), bot, now.timestamp(), today)).fetchone()
            if not entry:
                return _BAD
            # A matching number cannot prove identity. A conflicting existing
            # binding, on the other hand, must always block redemption.
            if db.execute("""SELECT 1 FROM customers WHERE
                (phone=? AND COALESCE(telegram_id,'') NOT IN ('',?))
                OR (telegram_id=? AND phone NOT IN ('',?))""",
                    (entry['phone'], user, user, entry['phone'])).fetchone():
                return _BAD
            db.execute('DELETE FROM desk_watch_invites WHERE entry_id=?', (entry['id'],))
            AvailabilityWatch(store).subscribe(
                owner, entry['service_id'], max(today, entry['date_from']), consent=True,
                staff_id=entry['staff_id'], date_to=entry['date_to'], desk_entry_id=entry['id'], invited=True)
            _touch(db, entry['id'], store._utc(now))
    except StoreError:
        # Keep the invitation usable after a failed subscription. Avoid
        # returning details of the waitlist request to an unverified caller.
        return 'اعلان فعال نشد. اگر دعوت هنوز اعتبار دارد، کمی بعد دوباره امتحان کنید یا با پذیرش هماهنگ کنید.'
    return ('اعلان فهرست انتظار فعال شد. اگر زمانی آزاد باشد، یک بار در همین گفت‌وگو خبر می‌دهم. '
            'هنوز نوبتی رزرو نشده است. برای بررسی «اعلان‌های من» و برای توقف همهٔ اعلان‌ها در این گفت‌وگو «لغو اعلان» را بفرستید.')
