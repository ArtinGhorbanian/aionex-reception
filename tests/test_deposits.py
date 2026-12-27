"""No real bank/provider calls: isolated deposit ledger and role-bound API tests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
import uuid

from fastapi.testclient import TestClient

from salon.api import create_app
from salon.config import Config
from salon.deposits import Deposits, DepositConflict, register_routes
from salon.store import Store, StoreError, PermissionDenied


def key():
    return uuid.uuid4().hex


class DepositTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.now = datetime(2026, 10, 1, 8, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        self.store.update_settings({'work_days': list(range(7))})
        self.ledger = Deposits(self.store)
        self.customer = self.store.upsert_customer('مشتری آزمایشی', '09120000001')
        self.appointment = self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=10))

    def tearDown(self):
        self.store._keeper.close()

    def create(self, **changes):
        return self.ledger.create(**({'appointment_id': self.appointment['id'], 'expected_amount_toman': 500000,
            'idempotency_key': key(), 'actor_role': 'manager'} | changes))

    def receipt(self, deposit, **changes):
        return self.ledger.add_receipt(deposit['id'], **({'amount_toman': 500000, 'reference': 'BANK-'+key(),
            'expected_version': deposit['version'], 'idempotency_key': key(), 'actor_role': 'receptionist'} | changes))

    def review(self, deposit, **changes):
        return self.ledger.review(deposit['id'], **({'receipt_id': deposit['receipts'][-1]['id'], 'decision': 'confirmed',
            'note': 'واریز در صورت حساب بانک توسط مدیر بررسی شد.', 'expected_version': deposit['version'],
            'idempotency_key': key(), 'actor_role': 'manager'} | changes))

    def reconcile(self, deposit, **changes):
        return self.ledger.reconcile(deposit['id'], **({'kind': 'refund_reported', 'appointment_status': 'cancelled',
            'reference': 'MANUAL-REF-1234', 'note': 'گزارش انجام بازپرداخت توسط مدیر، خارج از سامانه',
            'expected_version': deposit['version'], 'idempotency_key': key(), 'actor_role': 'manager'} | changes))

    def test_separate_claim_and_verification_do_not_change_appointment_or_revenue(self):
        before = self.store.get_appointment(self.appointment['id'])
        deposit = self.create()
        self.assertEqual(deposit['state'], 'awaiting_receipt')
        claimed = self.receipt(deposit)
        self.assertEqual(claimed['state'], 'pending_review')
        self.assertEqual(claimed['verified_amount_toman'], 0)
        self.assertEqual(claimed['receipts'][0]['recorded_by'], 'receptionist')
        confirmed = self.review(claimed)
        self.assertEqual(confirmed['state'], 'verified')
        self.assertEqual(confirmed['verification_remaining_toman'], 0)
        self.assertEqual(self.store.get_appointment(self.appointment['id']), before)
        self.assertNotIn('audit', self.ledger.get(deposit['id'], actor_role='receptionist'))
        self.assertEqual(len(confirmed['audit']), 3)

    def test_roles_cannot_self_authorize_financial_mutations(self):
        for role in ('receptionist', 'customer', None, 'owner'):
            with self.assertRaises(PermissionDenied):
                self.create(actor_role=role)
        claimed = self.receipt(self.create())
        for action in (lambda: self.review(claimed, actor_role='receptionist'),
                       lambda: self.reconcile(claimed, actor_role='receptionist'),
                       lambda: self.ledger.update(claimed['id'], expected_amount_toman=1, note='',
                           expected_version=claimed['version'], idempotency_key=key(), actor_role='receptionist')):
            with self.assertRaises(PermissionDenied):
                action()
        self.assertEqual(self.ledger.get(claimed['id'], actor_role='manager')['verified_amount_toman'], 0)

    def test_idempotency_on_create_claim_review_and_reconciliation(self):
        create_key = key()
        deposit = self.create(idempotency_key=create_key)
        self.assertEqual(self.create(idempotency_key=create_key), deposit)
        with self.assertRaises(DepositConflict):
            self.create(idempotency_key=create_key, expected_amount_toman=20)
        receipt_key = key()
        claimed = self.receipt(deposit, idempotency_key=receipt_key, reference='BANK-123456')
        self.assertEqual(self.receipt(deposit, idempotency_key=receipt_key, reference='BANK-123456'), claimed)
        review_key = key()
        confirmed = self.review(claimed, idempotency_key=review_key)
        self.assertEqual(self.review(claimed, idempotency_key=review_key), confirmed)
        self.store.cancel_appointment(self.appointment['id'])
        rec_key = key()
        closed = self.reconcile(confirmed, idempotency_key=rec_key)
        self.assertEqual(self.reconcile(confirmed, idempotency_key=rec_key), closed)
        self.assertEqual(len(closed['audit']), 4)

    def test_unique_appointment_and_receipt_reference(self):
        deposit = self.create()
        with self.assertRaises(DepositConflict):
            self.create()
        first = self.receipt(deposit, reference='Bank ۱۲۳-۴۵۶')
        second_appointment = self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=12))
        second = self.create(appointment_id=second_appointment['id'])
        with self.assertRaises(DepositConflict):
            self.receipt(second, reference='bank123456')
        self.assertEqual(first['receipt_count'], 1)
        self.assertEqual(self.ledger.get(second['id'], actor_role='manager')['receipt_count'], 0)

    def test_partial_multi_receipt_and_overpayment_stay_ledger_only(self):
        part = self.review(self.receipt(self.create(), amount_toman=200000))
        self.assertEqual(part['state'], 'partial')
        self.assertEqual(part['verification_remaining_toman'], 300000)
        extra = self.review(self.receipt(part, amount_toman=400000))
        self.assertEqual(extra['verified_amount_toman'], 600000)
        self.assertEqual(extra['verification_remaining_toman'], 0)
        self.assertEqual(extra['excess_amount_toman'], 100000)
        self.assertEqual(extra['state'], 'reconciliation_needed')
        self.assertEqual(extra['reconciliation_reason'], 'excess_verified')
        self.assertIsNone(self.store.get_appointment(self.appointment['id'])['paid_amount_toman'])

    def test_rejected_claim_is_not_verified_or_reviewed_twice(self):
        rejected = self.review(self.receipt(self.create()), decision='rejected', note='شناسه با واریز تطبیق ندارد.')
        self.assertEqual(rejected['state'], 'awaiting_receipt')
        self.assertEqual(rejected['verified_amount_toman'], 0)
        with self.assertRaises(DepositConflict):
            self.review(rejected)
        verified = self.review(self.receipt(rejected))
        self.assertEqual(verified['state'], 'verified')

    def test_review_cannot_steal_receipt_from_other_appointment(self):
        one = self.receipt(self.create())
        other_appointment = self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=12))
        two = self.receipt(self.create(appointment_id=other_appointment['id']))
        with self.assertRaises(StoreError):
            self.review(one, receipt_id=two['receipts'][0]['id'])
        self.assertEqual(self.ledger.get(one['id'], actor_role='manager')['verified_amount_toman'], 0)
        self.assertEqual(self.ledger.get(two['id'], actor_role='manager')['verified_amount_toman'], 0)

    def test_stale_versions_and_duplicate_decisions_do_not_write(self):
        first = self.create()
        second = self.receipt(first)
        with self.assertRaises(DepositConflict):
            self.receipt(first)
        with self.assertRaises(DepositConflict):
            self.review(second, expected_version=1)
        self.assertEqual(self.ledger.get(first['id'], actor_role='manager')['version'], 2)

    def test_amounts_require_strict_integer_toman_and_keys_are_validated(self):
        for bad in (True, False, 0, -1, 1.5, '5000', 10**12+1):
            with self.subTest(bad=bad), self.assertRaises(StoreError):
                self.create(expected_amount_toman=bad)
        with self.assertRaises(StoreError):
            self.create(idempotency_key='short')
        deposit = self.create()
        with self.assertRaises(StoreError):
            self.receipt(deposit, reference='- _')
        self.assertEqual(deposit['receipt_count'], 0)

    def test_expected_amount_can_change_only_before_receipts(self):
        deposit = self.create()
        edit_key = key()
        data = {'expected_amount_toman': 750000, 'note': 'توافق تازه', 'expected_version': 1,
                'idempotency_key': edit_key, 'actor_role': 'manager'}
        updated = self.ledger.update(deposit['id'], **data)
        self.assertEqual(updated['expected_amount_toman'], 750000)
        self.assertEqual(self.ledger.update(deposit['id'], **data), updated)
        claimed = self.receipt(updated)
        with self.assertRaises(StoreError):
            self.ledger.update(deposit['id'], **(data | {'expected_version': claimed['version'], 'idempotency_key': key()}))

    def test_cancelled_confirmed_deposit_requires_reconciliation_and_never_refunds(self):
        confirmed = self.review(self.receipt(self.create()))
        with self.assertRaises(StoreError):
            self.reconcile(confirmed, appointment_status='confirmed')
        self.store.cancel_appointment(self.appointment['id'])
        current = self.ledger.get(confirmed['id'], actor_role='manager')
        self.assertEqual(current['state'], 'reconciliation_needed')
        with self.assertRaises(StoreError):
            self.reconcile(current, kind='applied_to_invoice')
        reconciled = self.reconcile(current)
        self.assertEqual(reconciled['state'], 'reconciled')
        self.assertEqual(reconciled['reconciliation']['amount_toman'], 500000)
        self.assertIsNone(self.store.get_appointment(self.appointment['id'])['paid_amount_toman'])
        with self.assertRaises(StoreError):
            self.receipt(reconciled)
        with self.assertRaises(StoreError):
            self.reconcile(reconciled)

    def test_pending_receipts_prevent_final_reconciliation(self):
        confirmed = self.review(self.receipt(self.create(), amount_toman=300000))
        claimed = self.receipt(confirmed, amount_toman=200000)
        self.store.cancel_appointment(self.appointment['id'])
        with self.assertRaises(StoreError):
            self.reconcile(claimed)
        confirmed = self.review(claimed)
        self.assertEqual(self.reconcile(confirmed)['state'], 'reconciled')

    def test_cancel_reactivate_keeps_old_resolution_flagged_for_human_review(self):
        confirmed = self.review(self.receipt(self.create()))
        self.store.cancel_appointment(self.appointment['id'])
        reconciled = self.reconcile(confirmed)
        self.store.update_appointment(self.appointment['id'], status='confirmed')
        self.assertEqual(self.ledger.get(reconciled['id'], actor_role='manager')['state'], 'reconciliation_needed')
        with self.assertRaises(StoreError):
            self.reconcile(reconciled, appointment_status='confirmed', reference='NEW-1234', note='نوبت دوباره فعال شده است.')

    def test_changed_terminal_status_can_correct_reconciliation_with_full_audit_and_safe_replays(self):
        confirmed = self.review(self.receipt(self.create()))
        self.store.cancel_appointment(self.appointment['id'])
        original_key = key()
        original = self.reconcile(confirmed, idempotency_key=original_key)
        previous = dict(original['reconciliation'])
        self.now = self.now.replace(hour=12)
        self.store.update_appointment(self.appointment['id'], status='completed', paid_amount_toman=900000)
        before = self.store.get_appointment(self.appointment['id'])
        stale = self.ledger.get(original['id'], actor_role='manager')
        self.assertEqual(stale['reconciliation_reason'], 'appointment_changed')
        correction_key = key()
        changes = {'appointment_status': 'completed', 'kind': 'applied_to_invoice',
                   'reference': 'INVOICE-CORRECTION-5678', 'note': 'پس از اصلاح وضعیت نوبت، حسابداری و توافق مشتری دوباره بررسی شد.',
                   'idempotency_key': correction_key}
        corrected = self.reconcile(stale, **changes)
        self.assertEqual(corrected['state'], 'reconciled')
        self.assertFalse(corrected['reconciliation_needed'])
        self.assertEqual(corrected['audit'][0]['action'], 'reconciliation_corrected')
        self.assertEqual(corrected['audit'][0]['details']['previous'], previous)
        self.assertEqual(corrected['audit'][0]['details']['reference'], changes['reference'])
        self.assertEqual(corrected['version'], stale['version']+1)
        self.assertEqual(self.reconcile(stale, **changes), corrected)
        # A delayed replay of the old successful request returns latest state;
        # it must not restore its earlier disposition or append a second event.
        self.assertEqual(self.reconcile(confirmed, idempotency_key=original_key), corrected)
        self.assertEqual(self.store.get_appointment(self.appointment['id']), before)
        with self.assertRaises(DepositConflict):
            self.reconcile(stale, **(changes | {'idempotency_key': key()}))
        self.assertEqual(self.ledger.get(stale['id'], actor_role='manager'), corrected)

    def test_reconciliation_correction_requires_changed_status_new_reference_and_new_explanation(self):
        confirmed = self.review(self.receipt(self.create()))
        self.store.cancel_appointment(self.appointment['id'])
        original = self.reconcile(confirmed)
        with self.assertRaises(StoreError):
            self.reconcile(original, reference='DIFFERENT-REF', note='توضیح تازه بدون تغییر وضعیت')
        self.now = self.now.replace(hour=12)
        self.store.update_appointment(self.appointment['id'], status='no_show')
        for changes in ({'reference': 'NEW-REF-5678'}, {'note': 'شرح تازه برای اصلاح وضعیت'}):
            with self.subTest(changes=changes), self.assertRaises(StoreError):
                self.reconcile(original, appointment_status='no_show', **changes)
        with self.assertRaises(PermissionDenied):
            self.reconcile(original, appointment_status='no_show', reference='NEW-REF-5678',
                           note='شرح تازه برای اصلاح وضعیت', actor_role='receptionist')
        self.assertEqual(self.ledger.get(original['id'], actor_role='manager')['version'], original['version'])

    def test_reconciliation_rejects_stale_appointment_status(self):
        confirmed = self.review(self.receipt(self.create()))
        self.store.cancel_appointment(self.appointment['id'])
        with self.assertRaises(DepositConflict):
            self.reconcile(confirmed, appointment_status='no_show')

    def test_completed_service_reconciles_without_double_counting_income(self):
        confirmed = self.review(self.receipt(self.create()))
        self.now = self.now.replace(hour=12)
        self.store.update_appointment(self.appointment['id'], status='completed', paid_amount_toman=900000)
        before = self.store.get_appointment(self.appointment['id'])
        resolved = self.reconcile(confirmed, appointment_status='completed', kind='applied_to_invoice')
        self.assertEqual(resolved['state'], 'reconciled')
        self.assertEqual(self.store.get_appointment(self.appointment['id']), before)

    def test_list_filters_derived_states_and_paginates_without_financial_report(self):
        first = self.create()
        other_appointment = self.store.create_appointment(self.customer['id'], 'haircut', self.now.replace(hour=12))
        second = self.receipt(self.create(appointment_id=other_appointment['id']))
        filtered = self.ledger.list(actor_role='receptionist', state='pending_review', limit=1)
        self.assertEqual(filtered['deposits'][0]['id'], second['id'])
        self.assertFalse(filtered['has_more'])
        page = self.ledger.list(actor_role='manager', limit=1)
        self.assertTrue(page['has_more'])
        page2 = self.ledger.list(actor_role='manager', limit=1, offset=1)
        self.assertFalse(page2['has_more'])
        self.assertNotEqual(page['deposits'][0]['id'], page2['deposits'][0]['id'])
        self.assertNotIn('total', page)
        self.assertNotIn('audit', page['deposits'][0])

    def test_concurrent_opposite_reviews_have_one_winner_and_one_audit_entry(self):
        claimed = self.receipt(self.create())
        barrier = threading.Barrier(2)
        def review(decision):
            barrier.wait()
            try:
                return self.review(claimed, decision=decision)['state']
            except DepositConflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(review, decision) for decision in ('confirmed', 'rejected')]
            results = [f.result(timeout=20) for f in futures]
        self.assertEqual(results.count('conflict'), 1)
        current = self.ledger.get(claimed['id'], actor_role='manager')
        self.assertEqual(current['version'], 3)
        self.assertEqual(len(current['audit']), 3)

    def test_new_deposit_requires_existing_active_appointment(self):
        with self.assertRaises(StoreError):
            self.create(appointment_id=9999)
        self.store.cancel_appointment(self.appointment['id'])
        with self.assertRaises(StoreError):
            self.create()


class DepositAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.app = create_app(Config(data_dir=Path(cls.temp.name), offline=True))
        if not hasattr(cls.app.state, 'deposits'):
            register_routes(cls.app)
        cls.manager = TestClient(cls.app)
        csrf = cls.manager.get('/api/bootstrap').json()['csrf_token']
        setup = cls.manager.post('/api/auth/setup', json={'password': 'Deposit-manager-test-123!'}, headers={'X-CSRF-Token': csrf})
        assert setup.status_code == 200, setup.text
        cls.mheaders = {'X-CSRF-Token': setup.json()['csrf_token']}
        cls.app.state.accounts.set_receptionist('Deposit-reception-test-123!')
        cls.reception = TestClient(cls.app)
        csrf = cls.reception.get('/api/bootstrap').json()['csrf_token']
        login = cls.reception.post('/api/auth/login', json={'role': 'receptionist', 'password': 'Deposit-reception-test-123!'}, headers={'X-CSRF-Token': csrf})
        assert login.status_code == 200, login.text
        cls.rheaders = {'X-CSRF-Token': login.json()['csrf_token']}
        cls.app.state.store.now = lambda: datetime(2026, 10, 1, 8, tzinfo=cls.app.state.store.timezone)
        cls.app.state.store.update_settings({'work_days': list(range(7))})
        cls.customer = cls.app.state.store.upsert_customer('مشتری آزمون API', '09120000001')
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        cls.manager.close()
        cls.reception.close()
        cls.temp.cleanup()

    def setUp(self):
        type(self).counter += 1
        day = 1 + self.counter
        self.appointment = self.app.state.store.create_appointment(self.customer['id'], 'haircut',
            datetime(2026, 10, day, 10, tzinfo=self.app.state.store.timezone))
        self.body = {'appointment_id': self.appointment['id'], 'expected_amount_toman': 500000, 'idempotency_key': key()}

    def create(self):
        result = self.manager.post('/api/deposits', json=self.body, headers=self.mheaders)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()['deposit']

    def test_auth_csrf_and_receptionist_denied_mutation_routes(self):
        with TestClient(self.app) as anonymous:
            self.assertEqual(anonymous.get('/api/deposits').status_code, 401)
        self.assertEqual(self.manager.post('/api/deposits', json=self.body).status_code, 403)
        self.assertEqual(self.reception.post('/api/deposits', json=self.body, headers=self.rheaders).status_code, 403)
        deposit = self.create()
        path = '/api/deposits/'+deposit['id']
        self.assertEqual(self.reception.get(path).status_code, 200)
        for method, suffix in [('patch',''),('post','/review'),('post','/reconcile')]:
            result = getattr(self.reception,method)(path+suffix,json={},headers=self.rheaders)
            self.assertEqual(result.status_code, 403, result.text)

    def test_reception_can_record_unverified_receipt_but_not_spoof_actor(self):
        deposit = self.create()
        path = '/api/deposits/'+deposit['id']+'/receipts'
        body = {'amount_toman': 500000, 'reference': 'BANK-'+key(), 'expected_version': 1, 'idempotency_key': key()}
        spoof = self.reception.post(path, json={**body, 'actor_role': 'manager'}, headers=self.rheaders)
        self.assertEqual(spoof.status_code, 422, spoof.text)
        self.assertEqual(self.reception.post(path, json=body).status_code, 403)
        result = self.reception.post(path, json=body, headers=self.rheaders)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['deposit']['verified_amount_toman'], 0)
        self.assertNotIn('audit', result.json()['deposit'])
        self.assertEqual(result.json()['deposit']['receipts'][0]['recorded_by'], 'receptionist')

    def test_api_strict_toman_and_version_conflicts(self):
        for value in (True, '500000', 500000.25, 0):
            result = self.manager.post('/api/deposits', json={**self.body, 'expected_amount_toman': value}, headers=self.mheaders)
            self.assertEqual(result.status_code, 422, result.text)
        deposit = self.create()
        path = '/api/deposits/'+deposit['id']
        body = {'expected_amount_toman': 300000, 'expected_version': 1, 'idempotency_key': key()}
        self.assertEqual(self.manager.patch(path, json=body, headers=self.mheaders).status_code, 200)
        stale = self.manager.patch(path, json={**body, 'idempotency_key': key()}, headers=self.mheaders)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()['code'], 'deposit_conflict')


if __name__ == '__main__':
    unittest.main()
