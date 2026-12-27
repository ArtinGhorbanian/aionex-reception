"""Local reception workflows, with atomic availability and an operator audit trail.

Staff can issue a private invitation. Only the customer can opt into a notice.
Marking a request booked requires a matching, already committed booking.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import re
import uuid
from typing import Literal

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import watch_invites
from .watch import AvailabilityWatch
from .store import NotFound, StoreError, normalize_phone, normalize_text


WAITLIST_STATUSES = ('waiting', 'contacted', 'booked', 'cancelled')


class Desk:
    def __init__(self, store):
        self.store = store
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS desk_waitlist (
                id TEXT PRIMARY KEY, customer_name TEXT NOT NULL, phone TEXT NOT NULL,
                service_id TEXT NOT NULL REFERENCES services(id), staff_id TEXT REFERENCES staff(id),
                date_from TEXT NOT NULL, date_to TEXT NOT NULL CHECK(date_to >= date_from),
                status TEXT NOT NULL CHECK(status IN ('waiting','contacted','booked','cancelled')),
                notes TEXT NOT NULL DEFAULT '', appointment_id INTEGER REFERENCES appointments(id),
                version INTEGER NOT NULL DEFAULT 1, idempotency_key TEXT NOT NULL UNIQUE,
                request_fingerprint TEXT NOT NULL, created_by TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
            watch_invites.initialize(db)
            db.execute('CREATE INDEX IF NOT EXISTS desk_waitlist_queue ON desk_waitlist(status,date_from,created_at)')
            db.execute('''CREATE TABLE IF NOT EXISTS desk_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, actor_role TEXT NOT NULL,
                action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
                details TEXT NOT NULL, created_at TEXT NOT NULL)''')

    @staticmethod
    def _actor(role, *, manager=False):
        if role not in ('manager', 'receptionist') or (manager and role != 'manager'):
            raise StoreError('اجازه انجام این عملیات را ندارید.')
        return role

    @staticmethod
    def _key(value):
        value = str(value)
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', value):
            raise StoreError('شناسه درخواست معتبر نیست.')
        return value

    @staticmethod
    def _fingerprint(data):
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _text(value, label, maximum, *, required=False):
        text = normalize_text(value)
        if len(text) > maximum or (required and not text):
            raise StoreError(f'{label} معتبر نیست.')
        return text

    def _audit(self, db, role, action, entity_type, entity_id, details):
        db.execute('INSERT INTO desk_audit(actor_role,action,entity_type,entity_id,details,created_at) VALUES (?,?,?,?,?,?)',
                   (role, action, entity_type, entity_id, json.dumps(details, ensure_ascii=False), self.store._utc(self.store.now())))

    @staticmethod
    def _staff(db, staff_id):
        if staff_id is not None and not db.execute('SELECT 1 FROM staff WHERE id=? AND active=1', (staff_id,)).fetchone():
            raise NotFound('همکار فعال پیدا نشد.')

    def _closure(self, row):
        item = dict(row)
        for key in ('request_fingerprint', 'idempotency_key'):
            item.pop(key, None)
        for key in ('start_at', 'end_at'):
            item[key] = datetime.fromisoformat(item[key]).astimezone(self.store.timezone).isoformat(timespec='seconds')
        return item

    _CLOSURE_QUERY = 'SELECT d.*,s.name AS staff_name FROM desk_closures d LEFT JOIN staff s ON s.id=d.staff_id'

    def closures(self, date_from=None, date_to=None):
        clauses, params = ['d.deleted_at IS NULL'], []
        if date_from:
            clauses.append('d.end_at>?')
            params.append(self.store._bounds(date_from)[0])
        if date_to:
            clauses.append('d.start_at<?')
            params.append(self.store._bounds(date_to)[1])
        if date_from and date_to and self.store._day(date_from) > self.store._day(date_to):
            raise StoreError('بازه تاریخ معتبر نیست.')
        with self.store.connection() as db:
            rows = db.execute(self._CLOSURE_QUERY + (' WHERE ' + ' AND '.join(clauses) if clauses else '') +
                              ' ORDER BY d.start_at,d.id LIMIT 1000', params).fetchall()
        return [self._closure(row) for row in rows]

    def create_closure(self, *, start_at, end_at, title, idempotency_key, staff_id=None, actor_role):
        role = self._actor(actor_role, manager=True)
        start, end = self.store._utc(start_at), self.store._utc(end_at)
        title = self._text(title, 'عنوان تعطیلی یا مرخصی', 200, required=True)
        staff_id = str(staff_id) if staff_id is not None else None
        key = self._key(idempotency_key)
        fingerprint = self._fingerprint([start, end, title, staff_id])
        with self.store.connection(write=True) as db:
            old = db.execute(self._CLOSURE_QUERY + ' WHERE d.idempotency_key=?', (key,)).fetchone()
            if old:
                if old['request_fingerprint'] != fingerprint:
                    raise StoreError('این شناسه درخواست قبلاً برای مشخصات دیگری استفاده شده است.')
                if old['deleted_at'] is not None:
                    raise StoreError('این تعطیلی قبلاً حذف شده است؛ برای ثبت دوباره درخواست تازه‌ای بفرستید.')
                return self._closure(old)
            first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
            if last <= first or last - first > timedelta(days=366) or last <= self.store.now():
                raise StoreError('پایان بازه باید بعد از شروع و در آینده باشد؛ حداکثر بازه یک سال است.')
            self._staff(db, staff_id)
            cid = uuid.uuid4().hex
            db.execute('''INSERT INTO desk_closures(id,start_at,end_at,title,staff_id,idempotency_key,
                request_fingerprint,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)''',
                (cid, start, end, title, staff_id, key, fingerprint, role, self.store._utc(self.store.now())))
            self._audit(db, role, 'closure_created', 'closure', cid, {'start_at': start, 'end_at': end, 'staff_id': staff_id, 'title': title})
            return self._closure(db.execute(self._CLOSURE_QUERY + ' WHERE d.id=?', (cid,)).fetchone())

    def delete_closure(self, closure_id, *, actor_role):
        role = self._actor(actor_role, manager=True)
        with self.store.connection(write=True) as db:
            row = db.execute('SELECT * FROM desk_closures WHERE id=?', (str(closure_id),)).fetchone()
            if not row or row['deleted_at'] is not None:
                # Repeating an acknowledged delete has no side effect.
                return False
            db.execute('UPDATE desk_closures SET deleted_at=? WHERE id=?', (self.store._utc(self.store.now()), str(closure_id)))
            self._audit(db, role, 'closure_deleted', 'closure', str(closure_id),
                        {key: row[key] for key in ('start_at', 'end_at', 'title', 'staff_id')})
            return True

    _WAIT_QUERY = '''SELECT w.*,i.expires_at AS invitation_expires,s.name AS service_name,st.name AS staff_name,
        a.status AS appointment_status,a.start_at AS appointment_start_at,
        a.service_id AS appointment_service_id,a.staff_id AS appointment_staff_id,c.phone AS appointment_phone
        FROM desk_waitlist w JOIN services s ON s.id=w.service_id
        LEFT JOIN desk_watch_invites i ON i.entry_id=w.id
        LEFT JOIN staff st ON st.id=w.staff_id LEFT JOIN appointments a ON a.id=w.appointment_id
        LEFT JOIN customers c ON c.id=a.customer_id'''

    def _entry(self, row):
        item = dict(row)
        for key in ('request_fingerprint', 'idempotency_key'):
            item.pop(key, None)
        expires = item.pop('invitation_expires')
        item['alert_status'] = ('invited' if expires > self.store.now().timestamp() else 'invite_expired') if expires else None
        item['expired'] = item['date_to'] < self.store.now().date().isoformat() and item['status'] in ('waiting', 'contacted')
        day = (datetime.fromisoformat(item['appointment_start_at']).astimezone(self.store.timezone).date().isoformat()
               if item['appointment_start_at'] else '')
        item['booking_needs_review'] = item['status'] == 'booked' and (
            item['appointment_status'] in ('cancelled', 'no_show', None)
            or item['appointment_phone'] != item['phone'] or item['appointment_service_id'] != item['service_id']
            or not item['date_from'] <= day <= item['date_to']
            or (item['staff_id'] is not None and item['appointment_staff_id'] != item['staff_id']))
        for key in ('appointment_phone', 'appointment_service_id', 'appointment_staff_id'):
            item.pop(key, None)
        return item

    def waitlist(self, status=None, limit=500):
        if status is not None and status not in WAITLIST_STATUSES:
            raise StoreError('وضعیت فهرست انتظار معتبر نیست.')
        with self.store.connection() as db:
            rows = db.execute(self._WAIT_QUERY + (' WHERE w.status=?' if status else '') +
                              ' ORDER BY w.date_from,w.created_at,w.id LIMIT ?',
                              (*((status,) if status else ()), max(1, min(int(limit), 1000)))).fetchall()
        entries = [self._entry(row) for row in rows]
        statuses = AvailabilityWatch(self.store).desk_statuses(e['id'] for e in entries)
        for entry in entries:
            if not entry['alert_status']:
                entry['alert_status'] = statuses.get(entry['id'])
        return entries

    def add_waitlist(self, *, customer_name, phone, service_id, date_from, date_to,
                     idempotency_key, actor_role, staff_id=None, notes=''):
        role = self._actor(actor_role)
        name = self._text(customer_name, 'نام مشتری', 120, required=True)
        phone = normalize_phone(phone)
        if not phone:
            raise StoreError('برای پیگیری فهرست انتظار شماره تماس لازم است.')
        service_id = str(service_id)
        staff_id = str(staff_id) if staff_id is not None else None
        first, last = self.store._day(date_from), self.store._day(date_to)
        notes = self._text(notes, 'یادداشت', 2000)
        key = self._key(idempotency_key)
        fingerprint = self._fingerprint([name, phone, service_id, staff_id, first.isoformat(), last.isoformat(), notes])
        with self.store.connection(write=True) as db:
            old = db.execute(self._WAIT_QUERY + ' WHERE w.idempotency_key=?', (key,)).fetchone()
            if old:
                if old['request_fingerprint'] != fingerprint:
                    raise StoreError('این شناسه درخواست قبلاً برای مشخصات دیگری استفاده شده است.')
                return self._entry(old)
            today = self.store.now().date()
            if first < today or last < first or last > today + timedelta(days=366):
                raise StoreError('بازه انتظار باید از امروز به بعد و حداکثر تا یک سال آینده باشد.')
            if not db.execute('SELECT 1 FROM services WHERE id=? AND active=1', (service_id,)).fetchone():
                raise NotFound('خدمت فعال پیدا نشد.')
            self._staff(db, staff_id)
            if staff_id is not None:
                self.store._validate_service_staff(db, service_id, staff_id)
            # A double-click with different request IDs must not create the same
            # active request twice; this check is inside the writer transaction.
            if db.execute('''SELECT 1 FROM desk_waitlist WHERE phone=? AND service_id=?
                AND staff_id IS ? AND date_from=? AND date_to=? AND status IN ('waiting','contacted')''',
                (phone, service_id, staff_id, first.isoformat(), last.isoformat())).fetchone():
                raise StoreError('این درخواست فعال قبلاً در فهرست انتظار ثبت شده است.')
            wid = uuid.uuid4().hex
            now = self.store._utc(self.store.now())
            db.execute('''INSERT INTO desk_waitlist(id,customer_name,phone,service_id,staff_id,date_from,date_to,
                status,notes,idempotency_key,request_fingerprint,created_by,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,'waiting',?,?,?,?,?,?)''',
                (wid, name, phone, service_id, staff_id, first.isoformat(), last.isoformat(), notes, key, fingerprint, role, now, now))
            self._audit(db, role, 'waitlist_created', 'waitlist', wid,
                        {'service_id': service_id, 'staff_id': staff_id, 'date_from': first.isoformat(), 'date_to': last.isoformat()})
            return self._entry(db.execute(self._WAIT_QUERY + ' WHERE w.id=?', (wid,)).fetchone())

    def update_waitlist(self, entry_id, *, expected_version, actor_role, **changes):
        role = self._actor(actor_role)
        if not changes or set(changes) - {'status', 'notes', 'appointment_id'}:
            raise StoreError('تغییرات فهرست انتظار معتبر نیست.')
        with self.store.connection(write=True) as db:
            row = db.execute('SELECT * FROM desk_waitlist WHERE id=?', (str(entry_id),)).fetchone()
            if not row:
                raise NotFound('درخواست فهرست انتظار پیدا نشد.')
            if row['version'] != expected_version:
                raise StoreError('این درخواست توسط همکار دیگری تغییر کرده است؛ فهرست را تازه کنید.')
            values = {**dict(row), **changes}
            if values['status'] not in WAITLIST_STATUSES:
                raise StoreError('وضعیت فهرست انتظار معتبر نیست.')
            values['notes'] = self._text(values['notes'], 'یادداشت', 2000)
            if values['status'] == 'booked':
                appointment = db.execute('''SELECT a.*,c.phone FROM appointments a
                    JOIN customers c ON c.id=a.customer_id WHERE a.id=?''', (values['appointment_id'],)).fetchone()
                if not appointment or appointment['status'] in ('cancelled', 'no_show'):
                    raise StoreError('ابتدا نوبت را ثبت کنید و شناسه نوبت معتبر را وارد کنید.')
                day = datetime.fromisoformat(appointment['start_at']).astimezone(self.store.timezone).date().isoformat()
                if (appointment['phone'] != row['phone'] or appointment['service_id'] != row['service_id']
                        or not row['date_from'] <= day <= row['date_to']
                        or (row['staff_id'] is not None and appointment['staff_id'] != row['staff_id'])):
                    raise StoreError('نوبت انتخاب‌شده با مشتری، خدمت، همکار یا بازه این درخواست مطابقت ندارد.')
                if db.execute("SELECT 1 FROM desk_waitlist WHERE appointment_id=? AND status='booked' AND id!=?",
                              (values['appointment_id'], str(entry_id))).fetchone():
                    raise StoreError('این نوبت قبلاً به درخواست انتظار دیگری متصل شده است.')
            else:
                if changes.get('appointment_id') is not None:
                    raise StoreError('شناسه نوبت فقط برای وضعیت رزروشده مجاز است.')
                values['appointment_id'] = None
                if values['status'] in ('waiting', 'contacted'):
                    if row['date_to'] < self.store.now().date().isoformat():
                        raise StoreError('بازه این درخواست گذشته است؛ یک درخواست تازه ثبت کنید.')
                    if db.execute('''SELECT 1 FROM desk_waitlist WHERE id!=? AND phone=? AND service_id=?
                        AND staff_id IS ? AND date_from=? AND date_to=? AND status IN ('waiting','contacted')''',
                        (str(entry_id), row['phone'], row['service_id'], row['staff_id'], row['date_from'], row['date_to'])).fetchone():
                        raise StoreError('یک درخواست فعال مشابه در فهرست انتظار وجود دارد.')
            changed = {key: values[key] for key in ('status', 'notes', 'appointment_id') if row[key] != values[key]}
            if changed:
                db.execute('''UPDATE desk_waitlist SET status=?,notes=?,appointment_id=?,version=version+1,updated_at=? WHERE id=?''',
                           (values['status'], values['notes'], values['appointment_id'], self.store._utc(self.store.now()), str(entry_id)))
                if row['status'] == 'waiting' and values['status'] != 'waiting':
                    watch_invites.deactivate(self.store, db, str(entry_id))
                self._audit(db, role, 'waitlist_updated', 'waitlist', str(entry_id),
                            {'from_status': row['status'], 'to_status': values['status'],
                             'notes_changed': 'notes' in changed, 'appointment_id': values['appointment_id']})
            return self._entry(db.execute(self._WAIT_QUERY + ' WHERE w.id=?', (str(entry_id),)).fetchone())

    def audit(self, *, limit=100, before_id=None):
        with self.store.connection() as db:
            rows = db.execute('''SELECT a.*,COALESCE(w.customer_name,d.title,'') AS entity_label FROM desk_audit a
                LEFT JOIN desk_waitlist w ON a.entity_type='waitlist' AND w.id=a.entity_id
                LEFT JOIN desk_closures d ON a.entity_type='closure' AND d.id=a.entity_id'''
                + (' WHERE a.id<?' if before_id is not None else '') + ' ORDER BY a.id DESC LIMIT ?',
                (*((before_id,) if before_id is not None else ()), max(1, min(int(limit), 500)))).fetchall()
        return [{**dict(row), 'details': json.loads(row['details'])} for row in rows]


class _Body(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ClosureBody(_Body):
    start_at: str = Field(min_length=10, max_length=60)
    end_at: str = Field(min_length=10, max_length=60)
    title: str = Field(min_length=1, max_length=200)
    staff_id: str | None = Field(default=None, max_length=100)
    idempotency_key: str = Field(min_length=16, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class WaitlistBody(_Body):
    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=1, max_length=40)
    service_id: str = Field(min_length=1, max_length=100)
    date_from: str = Field(min_length=10, max_length=10)
    date_to: str = Field(min_length=10, max_length=10)
    staff_id: str | None = Field(default=None, max_length=100)
    notes: str = Field(default='', max_length=2000)
    idempotency_key: str = Field(min_length=16, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class InviteAction(_Body):
    expected_version: int = Field(ge=1, strict=True)


class WaitlistPatch(_Body):
    expected_version: int = Field(ge=1)
    status: Literal['waiting', 'contacted', 'booked', 'cancelled'] | None = None
    notes: str | None = Field(default=None, max_length=2000)
    appointment_id: int | None = Field(default=None, ge=1)


def register_routes(app):
    """Attach routes; the application's session + CSRF middleware still applies."""
    desk = app.state.desk = Desk(app.state.store)

    def actor(request, *, manager=False):
        operator = getattr(request.state, 'operator', None) or {}
        role = operator.get('role')
        if role not in ('manager', 'receptionist'):
            raise HTTPException(status_code=401, detail='ابتدا وارد حساب شوید.')
        if manager and role != 'manager':
            raise HTTPException(status_code=403, detail='این بخش فقط برای مدیر است.')
        return role

    @app.get('/api/desk/closures')
    def get_closures(request: Request, date_from: str | None = None, date_to: str | None = None):
        actor(request)
        return {'closures': desk.closures(date_from, date_to)}

    @app.post('/api/desk/closures')
    def create_closure(request: Request, body: ClosureBody):
        return {'closure': desk.create_closure(**body.model_dump(), actor_role=actor(request, manager=True))}

    @app.delete('/api/desk/closures/{closure_id}')
    def delete_closure(request: Request, closure_id: str):
        return {'deleted': desk.delete_closure(closure_id, actor_role=actor(request, manager=True))}

    @app.get('/api/desk/waitlist')
    def get_waitlist(request: Request, status: Literal['waiting', 'contacted', 'booked', 'cancelled'] | None = None,
                     limit: int = Query(default=500, ge=1, le=1000)):
        actor(request)
        return {'entries': desk.waitlist(status, limit)}

    @app.post('/api/desk/waitlist')
    def create_waitlist(request: Request, body: WaitlistBody):
        return {'entry': desk.add_waitlist(**body.model_dump(), actor_role=actor(request))}

    @app.post('/api/desk/waitlist/{entry_id}/invite')
    def issue_invitation(request: Request, entry_id: str, body: InviteAction):
        role = actor(request)
        bot = app.state.telegram
        status = bot.status()
        if not status['running']:
            raise StoreError('ابتدا از تنظیمات مدیر، بات تلگرام را روشن کنید.')
        result = watch_invites.issue(desk, entry_id, body.expected_version, actor_role=role, bot_id=bot._bot_id)
        return {**result, 'bot_username': status['username']}

    @app.post('/api/desk/waitlist/{entry_id}/withdraw')
    def stop_alert(request: Request, entry_id: str, body: InviteAction):
        return watch_invites.withdraw(desk, entry_id, body.expected_version, actor_role=actor(request))

    @app.patch('/api/desk/waitlist/{entry_id}')
    def update_waitlist(request: Request, entry_id: str, body: WaitlistPatch):
        data = body.model_dump(exclude_unset=True)
        if 'notes' in data and data['notes'] is None:
            raise StoreError('یادداشت معتبر نیست.')
        return {'entry': desk.update_waitlist(entry_id, **data, actor_role=actor(request))}

    @app.get('/api/desk/audit')
    def get_audit(request: Request, limit: int = Query(default=100, ge=1, le=500), before_id: int | None = Query(default=None, ge=1)):
        actor(request, manager=True)
        return {'events': desk.audit(limit=limit, before_id=before_id)}
