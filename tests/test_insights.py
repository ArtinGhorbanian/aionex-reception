from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from salon.api import create_app
from salon.config import Config
from salon.insights import performance
from salon.store import Store
from tests.auth_helper import manager_headers


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.now = datetime(2026, 10, 1, 12, tzinfo=self.store.timezone)
        self.store.now = lambda: self.now
        self.customer = self.store.upsert_customer('آزمایش', '09120000001')['id']

    def tearDown(self):
        self.store._keeper.close()

    def row(self, day, status='completed', amount=100, customer=None):
        start = self.now.replace(hour=10)-timedelta(days=day)
        with self.store.connection(write=True) as db:
            db.execute('''INSERT INTO appointments(customer_id,service_id,start_at,end_at,status,
                paid_amount_toman,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)''',
                (customer or self.customer,'haircut',self.store._utc(start),self.store._utc(start+timedelta(hours=1)),
                 status,amount,'telegram',self.store._utc(self.now),self.store._utc(self.now)))

    def test_empty_percentages_are_unknown_not_zero(self):
        data = performance(self.store,7)
        self.assertIsNone(data['current']['no_show_rate'])
        self.assertEqual(data['current']['appointments'],0)
        self.assertEqual(data['current']['start_date'],'2026-09-24')
        self.assertEqual(data['current']['end_date'],'2026-09-30')
        self.assertEqual(data['previous']['end_date'],'2026-09-23')

    def test_complete_days_outcomes_sources_and_returning_customers(self):
        self.row(8)
        self.row(7,amount=250)
        self.row(6,'no_show',0)
        self.row(5,'cancelled',0)
        self.row(4,'confirmed',0)
        self.row(3,amount=None)
        self.row(0,amount=999)
        data=performance(self.store,7)
        current=data['current']
        self.assertEqual(current['appointments'],5)
        self.assertEqual(current['completed'],2)
        self.assertEqual(current['recorded_revenue_toman'],250)
        self.assertEqual(current['payments_unrecorded'],1)
        self.assertEqual(current['outcome_unknown'],1)
        self.assertEqual(current['no_show_rate'],33.3)
        self.assertEqual(current['cancellation_rate'],20)
        self.assertEqual(current['returning_customers'],1)
        self.assertEqual(current['completed_customers'],1)
        self.assertEqual(data['previous']['appointments'],1)
        self.assertEqual(data['sources'],[{'source':'telegram','appointments':5}])

    def test_first_customer_multiple_visits_is_not_returning_before_window(self):
        self.row(2);self.row(1)
        self.assertEqual(performance(self.store,7)['current']['returning_customers'],0)
        with self.assertRaises(ValueError):performance(self.store,365)

    def test_local_midnight_is_window_boundary(self):
        self.row(1)
        with self.store.connection(write=True) as db:
            db.execute('UPDATE appointments SET start_at=?,end_at=?',('2026-09-30T20:30:00+00:00','2026-09-30T21:30:00+00:00'))
        self.assertEqual(performance(self.store,7)['current']['appointments'],0)


class PerformanceApiTests(unittest.TestCase):
    def test_permissions_and_no_external_service_needed(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app(Config(data_dir=Path(directory),offline=True))
            with TestClient(app) as client:
                self.assertEqual(client.get('/api/insights/performance').status_code,401)
                manager_headers(client)
                result=client.get('/api/insights/performance?days=30')
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(client.get('/api/insights/performance?days=100').status_code,400)
                app.state.accounts.set_receptionist('reception isolated password')
                csrf=client.get('/api/bootstrap').json()['csrf_token']
                login=client.post('/api/auth/login',json={'role':'receptionist','password':'reception isolated password'},headers={'X-CSRF-Token':csrf})
                self.assertEqual(login.status_code,200,login.text)
                self.assertEqual(client.get('/api/insights/performance').status_code,403)
