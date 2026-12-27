"""An operator-reviewed deposit ledger; never a bank, refund, or revenue API.

Expected amounts, customer claims, and human verification are separate facts.
This module deliberately never changes appointment status or paid_amount_toman.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .store import NotFound, PermissionDenied, StoreError, normalize_text


class DepositConflict(StoreError):
    pass


class Deposits:
    def __init__(self, store):
        self.store = store
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS deposits (
                id TEXT PRIMARY KEY, appointment_id INTEGER NOT NULL UNIQUE REFERENCES appointments(id),
                expected_amount_toman INTEGER NOT NULL CHECK(expected_amount_toman BETWEEN 1 AND 1000000000000),
                note TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS deposit_receipts (
                id TEXT PRIMARY KEY, deposit_id TEXT NOT NULL REFERENCES deposits(id),
                amount_toman INTEGER NOT NULL CHECK(amount_toman BETWEEN 1 AND 1000000000000),
                reference TEXT NOT NULL, reference_normalized TEXT NOT NULL UNIQUE,
                note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','confirmed','rejected')),
                recorded_by TEXT NOT NULL, created_at TEXT NOT NULL,
                reviewed_at TEXT, review_note TEXT NOT NULL DEFAULT '')''')
            db.execute('CREATE INDEX IF NOT EXISTS deposit_receipt_status ON deposit_receipts(deposit_id,status)')
            db.execute('''CREATE TABLE IF NOT EXISTS deposit_reconciliations (
                id TEXT PRIMARY KEY, deposit_id TEXT NOT NULL UNIQUE REFERENCES deposits(id),
                kind TEXT NOT NULL CHECK(kind IN ('applied_to_invoice','refund_reported','retained')),
                amount_toman INTEGER NOT NULL CHECK(amount_toman>0),
                appointment_status TEXT NOT NULL, reference TEXT NOT NULL,
                note TEXT NOT NULL, created_at TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS deposit_requests (
                request_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, deposit_id TEXT NOT NULL REFERENCES deposits(id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS deposit_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, deposit_id TEXT NOT NULL REFERENCES deposits(id),
                action TEXT NOT NULL, actor_role TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL)''')

    @staticmethod
    def _actor(role, *, manager=False):
        if role not in ('manager', 'receptionist') or (manager and role != 'manager'):
            raise PermissionDenied('این تغییر بیعانه فقط در اختیار مدیر سالن است.')
        return role

    @staticmethod
    def _integer(value, label, maximum=10**12):
        if type(value) is not int or not 1 <= value <= maximum:
            raise StoreError(f'{label} باید یک عدد صحیح مثبت باشد.')
        return value

    @staticmethod
    def _text(value, label, maximum=1000, required=False):
        if not isinstance(value, str):
            raise StoreError(f'{label} معتبر نیست.')
        value = normalize_text(value)
        if len(value) > maximum or (required and not value):
            raise StoreError(f'{label} کامل یا معتبر نیست.')
        return value

    def _request(self, db, key, action, data):
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', key):
            raise StoreError('شناسه درخواست معتبر نیست.')
        fingerprint = hashlib.sha256(json.dumps([action, data], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        old = db.execute('SELECT * FROM deposit_requests WHERE request_key=?', (key,)).fetchone()
        if old and old['fingerprint'] != fingerprint:
            raise DepositConflict('این شناسه برای درخواست دیگری استفاده شده است.')
        return fingerprint, old['deposit_id'] if old else None

    def _save_request(self, db, key, fingerprint, deposit_id):
        db.execute('INSERT INTO deposit_requests VALUES (?,?,?)', (key, fingerprint, deposit_id))

    def _audit(self, db, deposit_id, role, action, details):
        db.execute('INSERT INTO deposit_audit(deposit_id,action,actor_role,details,created_at) VALUES (?,?,?,?,?)',
                   (deposit_id, action, role, json.dumps(details, ensure_ascii=False), self.store._utc(self.store.now())))

    def _change(self, db, deposit_id):
        db.execute('UPDATE deposits SET version=version+1,updated_at=? WHERE id=?',
                   (self.store._utc(self.store.now()), deposit_id))

    def _locked(self, db, deposit_id, version):
        row = db.execute('SELECT * FROM deposits WHERE id=?', (str(deposit_id),)).fetchone()
        if not row:
            raise NotFound('پرونده بیعانه پیدا نشد.')
        self._integer(version, 'نسخه پرونده')
        if row['version'] != version:
            raise DepositConflict('این پرونده توسط همکار دیگری تغییر کرده است؛ آن را دوباره باز کنید.')
        return row

    _QUERY = '''SELECT d.*,a.status AS appointment_status,a.start_at AS appointment_start_at,
        c.name AS customer_name,c.phone,s.name AS service_name,
        COALESCE((SELECT SUM(r.amount_toman) FROM deposit_receipts r WHERE r.deposit_id=d.id AND r.status='confirmed'),0) AS verified_amount_toman,
        (SELECT COUNT(*) FROM deposit_receipts r WHERE r.deposit_id=d.id AND r.status='pending') AS pending_count,
        (SELECT COUNT(*) FROM deposit_receipts r WHERE r.deposit_id=d.id) AS receipt_count,
        x.kind AS reconciliation_kind,x.appointment_status AS reconciled_appointment_status
        FROM deposits d JOIN appointments a ON a.id=d.appointment_id
        JOIN customers c ON c.id=a.customer_id JOIN services s ON s.id=a.service_id
        LEFT JOIN deposit_reconciliations x ON x.deposit_id=d.id'''

    def _serialize(self, row):
        result = dict(row)
        result['appointment_start_at'] = datetime.fromisoformat(result['appointment_start_at']).astimezone(self.store.timezone).isoformat(timespec='seconds')
        closed = result['appointment_status'] in ('completed', 'cancelled', 'no_show')
        mismatch = bool(result['reconciliation_kind'] and result['reconciled_appointment_status'] != result['appointment_status'])
        result['excess_amount_toman'] = max(0, result['verified_amount_toman'] - result['expected_amount_toman'])
        result['reconciliation_needed'] = bool(result['verified_amount_toman'] and (
            ((closed or result['excess_amount_toman']) and not result['reconciliation_kind']) or mismatch))
        result['reconciliation_reason'] = ('appointment_changed' if mismatch else
            'excess_verified' if result['excess_amount_toman'] and not result['reconciliation_kind'] else
            'appointment_finished' if result['reconciliation_needed'] else None)
        result['verification_remaining_toman'] = max(0, result['expected_amount_toman'] - result['verified_amount_toman'])
        result['state'] = ('reconciliation_needed' if result['reconciliation_needed'] else
                           'reconciled' if result['reconciliation_kind'] else
                           'pending_review' if result['pending_count'] else
                           'verified' if result['verified_amount_toman'] >= result['expected_amount_toman'] else
                           'partial' if result['verified_amount_toman'] else 'awaiting_receipt')
        return result

    def _get(self, db, deposit_id, *, role):
        row = db.execute(self._QUERY + ' WHERE d.id=?', (str(deposit_id),)).fetchone()
        if not row:
            raise NotFound('پرونده بیعانه پیدا نشد.')
        item = self._serialize(row)
        item['receipts'] = [dict(r) for r in db.execute('''SELECT id,amount_toman,reference,note,status,recorded_by,
            created_at,reviewed_at,review_note FROM deposit_receipts WHERE deposit_id=? ORDER BY rowid''', (str(deposit_id),))]
        rec = db.execute('SELECT kind,amount_toman,appointment_status,reference,note,created_at FROM deposit_reconciliations WHERE deposit_id=?', (str(deposit_id),)).fetchone()
        item['reconciliation'] = dict(rec) if rec else None
        if role == 'manager':
            item['audit'] = [{**dict(r), 'details': json.loads(r['details'])} for r in db.execute(
                'SELECT action,actor_role,details,created_at FROM deposit_audit WHERE deposit_id=? ORDER BY id DESC LIMIT 100', (str(deposit_id),))]
        return item

    def get(self, deposit_id, *, actor_role):
        role = self._actor(actor_role)
        with self.store.connection() as db:
            return self._get(db, deposit_id, role=role)

    def list(self, *, actor_role, state=None, limit=100, offset=0):
        self._actor(actor_role)
        states = ('awaiting_receipt', 'partial', 'pending_review', 'verified', 'reconciliation_needed', 'reconciled')
        if state is not None and state not in states:
            raise StoreError('وضعیت بیعانه معتبر نیست.')
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise StoreError('صفحه درخواست معتبر نیست.')
        # Filtering is computed in SQL's outer query to avoid truncating the queue
        # before its derived operational state has been selected.
        sql = '''SELECT q.*,CASE
          WHEN verified_amount_toman>0 AND (((appointment_status IN ('completed','cancelled','no_show') OR verified_amount_toman>expected_amount_toman) AND reconciliation_kind IS NULL)
            OR (reconciliation_kind IS NOT NULL AND reconciled_appointment_status!=appointment_status)) THEN 'reconciliation_needed'
          WHEN reconciliation_kind IS NOT NULL THEN 'reconciled'
          WHEN pending_count>0 THEN 'pending_review'
          WHEN verified_amount_toman>=expected_amount_toman THEN 'verified'
          WHEN verified_amount_toman>0 THEN 'partial' ELSE 'awaiting_receipt' END AS queue_state FROM (''' + self._QUERY + ') q'
        with self.store.connection() as db:
            rows = db.execute('SELECT * FROM (' + sql + ')' + (' WHERE queue_state=?' if state else '') +
                              ' ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?',
                              (*((state,) if state else ()), limit+1, offset)).fetchall()
        records = [self._serialize(row) for row in rows[:limit]]
        for item in records:
            item.pop('queue_state', None)
        return {'deposits': records, 'has_more': len(rows)>limit, 'offset': offset, 'limit': limit}

    def create(self, *, appointment_id, expected_amount_toman, note='', idempotency_key, actor_role):
        role = self._actor(actor_role, manager=True)
        appointment_id = self._integer(appointment_id, 'شناسه نوبت')
        amount = self._integer(expected_amount_toman, 'بیعانه مورد انتظار')
        note = self._text(note, 'توضیح')
        with self.store.connection(write=True) as db:
            fingerprint, replay = self._request(db, idempotency_key, 'create', [appointment_id, amount, note, role])
            if replay:
                return self._get(db, replay, role=role)
            appointment = db.execute('SELECT status FROM appointments WHERE id=?', (appointment_id,)).fetchone()
            if not appointment:
                raise NotFound('نوبت پیدا نشد؛ ابتدا نوبت مشتری را ثبت کنید.')
            if appointment['status'] not in ('scheduled', 'confirmed', 'arrived'):
                raise StoreError('بیعانه تازه فقط برای نوبت فعال ثبت می‌شود.')
            if db.execute('SELECT 1 FROM deposits WHERE appointment_id=?', (appointment_id,)).fetchone():
                raise DepositConflict('برای این نوبت پرونده بیعانه وجود دارد؛ همان پرونده را باز کنید.')
            did, now = uuid.uuid4().hex, self.store._utc(self.store.now())
            db.execute('INSERT INTO deposits(id,appointment_id,expected_amount_toman,note,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                       (did, appointment_id, amount, note, now, now))
            self._audit(db, did, role, 'created', {'appointment_id': appointment_id, 'expected_amount_toman': amount})
            self._save_request(db, idempotency_key, fingerprint, did)
            return self._get(db, did, role=role)

    def update(self, deposit_id, *, expected_amount_toman, note, expected_version, idempotency_key, actor_role):
        role = self._actor(actor_role, manager=True)
        amount = self._integer(expected_amount_toman, 'بیعانه مورد انتظار')
        note = self._text(note, 'توضیح')
        with self.store.connection(write=True) as db:
            fp, replay = self._request(db, idempotency_key, 'update', [deposit_id, amount, note, expected_version, role])
            if replay:
                return self._get(db, replay, role=role)
            self._locked(db, deposit_id, expected_version)
            if db.execute('SELECT 1 FROM deposit_receipts WHERE deposit_id=?', (deposit_id,)).fetchone():
                raise StoreError('پس از ثبت رسید، مبلغ مورد انتظار قابل بازنویسی نیست؛ توضیح اختلاف را هنگام بررسی ثبت کنید.')
            db.execute('UPDATE deposits SET expected_amount_toman=?,note=? WHERE id=?', (amount, note, deposit_id))
            self._change(db, deposit_id)
            self._audit(db, deposit_id, role, 'expected_updated', {'expected_amount_toman': amount})
            self._save_request(db, idempotency_key, fp, deposit_id)
            return self._get(db, deposit_id, role=role)

    def add_receipt(self, deposit_id, *, amount_toman, reference, note='', expected_version, idempotency_key, actor_role):
        role = self._actor(actor_role)
        amount = self._integer(amount_toman, 'مبلغ اعلام‌شده')
        reference = self._text(reference, 'شناسه پیگیری واریز', 120, required=True)
        normalized = re.sub(r'[\s\-_/]', '', reference).casefold()
        if len(normalized) < 4:
            raise StoreError('شناسه پیگیری واریز باید دست‌کم چهار نویسه داشته باشد.')
        note = self._text(note, 'توضیح')
        with self.store.connection(write=True) as db:
            fp, replay = self._request(db, idempotency_key, 'receipt', [deposit_id, amount, normalized, note, expected_version, role])
            if replay:
                return self._get(db, replay, role=role)
            self._locked(db, deposit_id, expected_version)
            if db.execute('SELECT 1 FROM deposit_reconciliations WHERE deposit_id=?', (deposit_id,)).fetchone():
                raise StoreError('این پرونده تعیین تکلیف شده است و رسید تازه نمی‌پذیرد.')
            if db.execute('SELECT 1 FROM deposit_receipts WHERE reference_normalized=?', (normalized,)).fetchone():
                raise DepositConflict('این شناسه واریز قبلاً ثبت شده است؛ رسید قبلی را بررسی کنید.')
            db.execute('''INSERT INTO deposit_receipts(id,deposit_id,amount_toman,reference,reference_normalized,note,recorded_by,created_at)
                VALUES (?,?,?,?,?,?,?,?)''', (uuid.uuid4().hex, deposit_id, amount, reference, normalized, note, role, self.store._utc(self.store.now())))
            self._change(db, deposit_id)
            self._audit(db, deposit_id, role, 'receipt_recorded', {'amount_toman': amount})
            self._save_request(db, idempotency_key, fp, deposit_id)
            return self._get(db, deposit_id, role=role)

    def review(self, deposit_id, *, receipt_id, decision, note, expected_version, idempotency_key, actor_role):
        role = self._actor(actor_role, manager=True)
        if decision not in ('confirmed', 'rejected'):
            raise StoreError('نتیجه بررسی معتبر نیست.')
        note = self._text(note, 'توضیح بررسی مدیر', required=True)
        with self.store.connection(write=True) as db:
            fp, replay = self._request(db, idempotency_key, 'review', [deposit_id, receipt_id, decision, note, expected_version, role])
            if replay:
                return self._get(db, replay, role=role)
            self._locked(db, deposit_id, expected_version)
            receipt = db.execute('SELECT * FROM deposit_receipts WHERE id=? AND deposit_id=?', (receipt_id, deposit_id)).fetchone()
            if not receipt:
                raise NotFound('این رسید متعلق به پرونده انتخاب‌شده نیست.')
            if receipt['status'] != 'pending':
                raise DepositConflict('این رسید قبلاً بررسی شده است و دوباره تأیید نمی‌شود.')
            if db.execute('SELECT 1 FROM deposit_reconciliations WHERE deposit_id=?', (deposit_id,)).fetchone():
                raise StoreError('این پرونده تعیین تکلیف شده است.')
            db.execute('UPDATE deposit_receipts SET status=?,review_note=?,reviewed_at=? WHERE id=?',
                       (decision, note, self.store._utc(self.store.now()), receipt_id))
            self._change(db, deposit_id)
            self._audit(db, deposit_id, role, 'receipt_'+decision, {'receipt_id': receipt_id, 'amount_toman': receipt['amount_toman']})
            self._save_request(db, idempotency_key, fp, deposit_id)
            return self._get(db, deposit_id, role=role)

    def reconcile(self, deposit_id, *, kind, appointment_status, reference, note, expected_version, idempotency_key, actor_role):
        role = self._actor(actor_role, manager=True)
        if kind not in ('applied_to_invoice', 'refund_reported', 'retained'):
            raise StoreError('نوع تعیین تکلیف معتبر نیست.')
        reference = self._text(reference, 'شماره سند یا مرجع', 120, required=True)
        note = self._text(note, 'توضیح تعیین تکلیف', required=True)
        with self.store.connection(write=True) as db:
            fp, replay = self._request(db, idempotency_key, 'reconcile', [deposit_id, kind, appointment_status, reference, note, expected_version, role])
            if replay:
                return self._get(db, replay, role=role)
            self._locked(db, deposit_id, expected_version)
            current = self._get(db, deposit_id, role=role)
            if current['appointment_status'] != appointment_status:
                raise DepositConflict('وضعیت نوبت تغییر کرده است؛ پرونده را تازه‌سازی کنید.')
            if appointment_status not in ('completed', 'cancelled', 'no_show'):
                raise StoreError('تعیین تکلیف نهایی پس از انجام خدمت، لغو یا عدم حضور انجام می‌شود.')
            previous = current['reconciliation']
            if previous:
                if previous['appointment_status'] == appointment_status:
                    raise StoreError('این پرونده برای همین وضعیت نوبت تعیین تکلیف شده است.')
                if (normalize_text(previous['reference']).casefold() == reference.casefold()
                        or normalize_text(previous['note']) == note):
                    raise StoreError('برای اصلاح پس از تغییر وضعیت نوبت، مرجع تازه و توضیح تازه درباره اصلاح وارد کنید.')
            if current['pending_count'] or not current['verified_amount_toman']:
                raise StoreError('ابتدا همه رسیدها را بررسی کنید؛ تعیین تکلیف به مبلغ تأییدشده نیاز دارد.')
            if kind == 'applied_to_invoice' and appointment_status != 'completed':
                raise StoreError('اعمال در صورتحساب فقط برای خدمت انجام‌شده ثبت می‌شود.')
            # Replace only the current disposition; preserve the complete former
            # operator report in the immutable audit event in this transaction.
            # Replays return current state before this branch and cannot repeat it.
            if previous:
                db.execute('DELETE FROM deposit_reconciliations WHERE deposit_id=?', (deposit_id,))
            db.execute('''INSERT INTO deposit_reconciliations(id,deposit_id,kind,amount_toman,appointment_status,reference,note,created_at)
                VALUES (?,?,?,?,?,?,?,?)''', (uuid.uuid4().hex, deposit_id, kind, current['verified_amount_toman'], appointment_status, reference, note, self.store._utc(self.store.now())))
            self._change(db, deposit_id)
            details = {'kind': kind, 'amount_toman': current['verified_amount_toman'], 'appointment_status': appointment_status}
            if previous:
                details.update(previous=previous, reference=reference, note=note)
            self._audit(db, deposit_id, role, 'reconciliation_corrected' if previous else 'reconciled', details)
            self._save_request(db, idempotency_key, fp, deposit_id)
            return self._get(db, deposit_id, role=role)


class _Body(BaseModel):
    model_config = ConfigDict(extra='forbid')
    idempotency_key: str = Field(min_length=16, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class DepositBody(_Body):
    appointment_id: int = Field(strict=True, ge=1)
    expected_amount_toman: int = Field(strict=True, ge=1, le=10**12)
    note: str = Field(default='', max_length=1000)


class VersionBody(_Body):
    expected_version: int = Field(strict=True, ge=1)


class DepositPatch(VersionBody):
    expected_amount_toman: int = Field(strict=True, ge=1, le=10**12)
    note: str = Field(default='', max_length=1000)


class ReceiptBody(VersionBody):
    amount_toman: int = Field(strict=True, ge=1, le=10**12)
    reference: str = Field(min_length=4, max_length=120)
    note: str = Field(default='', max_length=1000)


class ReviewBody(VersionBody):
    receipt_id: str = Field(min_length=1, max_length=100)
    decision: Literal['confirmed', 'rejected']
    note: str = Field(min_length=1, max_length=1000)


class ReconcileBody(VersionBody):
    kind: Literal['applied_to_invoice', 'refund_reported', 'retained']
    appointment_status: Literal['completed', 'cancelled', 'no_show']
    reference: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=1, max_length=1000)


def register_routes(app):
    ledger = app.state.deposits = Deposits(app.state.store)

    def actor(request, *, manager=False):
        role = (getattr(request.state, 'operator', None) or {}).get('role')
        if role not in ('manager', 'receptionist'):
            raise HTTPException(401, 'ابتدا وارد حساب شوید.')
        if manager and role != 'manager':
            raise HTTPException(403, 'این عملیات فقط برای مدیر سالن است.')
        return role

    @app.exception_handler(DepositConflict)
    async def conflict(request, exc):
        return JSONResponse({'detail': str(exc), 'code': 'deposit_conflict'}, status_code=409)

    @app.get('/api/deposits')
    def listing(request: Request, state: str | None = None, limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0)):
        return ledger.list(actor_role=actor(request), state=state, limit=limit, offset=offset)

    @app.get('/api/deposits/{deposit_id}')
    def detail(request: Request, deposit_id: str):
        return {'deposit': ledger.get(deposit_id, actor_role=actor(request))}

    @app.post('/api/deposits')
    def create(request: Request, body: DepositBody):
        return {'deposit': ledger.create(**body.model_dump(), actor_role=actor(request, manager=True))}

    @app.patch('/api/deposits/{deposit_id}')
    def update(request: Request, deposit_id: str, body: DepositPatch):
        return {'deposit': ledger.update(deposit_id, **body.model_dump(), actor_role=actor(request, manager=True))}

    @app.post('/api/deposits/{deposit_id}/receipts')
    def receipt(request: Request, deposit_id: str, body: ReceiptBody):
        return {'deposit': ledger.add_receipt(deposit_id, **body.model_dump(), actor_role=actor(request))}

    @app.post('/api/deposits/{deposit_id}/review')
    def review(request: Request, deposit_id: str, body: ReviewBody):
        return {'deposit': ledger.review(deposit_id, **body.model_dump(), actor_role=actor(request, manager=True))}

    @app.post('/api/deposits/{deposit_id}/reconcile')
    def reconcile(request: Request, deposit_id: str, body: ReconcileBody):
        return {'deposit': ledger.reconcile(deposit_id, **body.model_dump(), actor_role=actor(request, manager=True))}
