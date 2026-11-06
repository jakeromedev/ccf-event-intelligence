import io
import json
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from app.db import get_db
from app.registrations import update_attestation_verification
from tests import test_registrations as fixtures
from tests import test_auth as auth_fixtures


class RegistrationExportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RegistrationsIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.app.test_client()
        self.event = self.fixture.event_a
        self.batch = self.fixture._process(self.event)
        self.url = f'/events/{self.event}/registrations/export'

    def export(self, **params):
        response = self.client.get(self.url, query_string=params)
        self.assertEqual(200, response.status_code)
        self.assertIn('attachment', response.headers['Content-Disposition'])
        self.assertIn('no-store', response.headers['Cache-Control'])
        workbook = load_workbook(io.BytesIO(response.data))
        self.addCleanup(workbook.close)
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        return sheet, [dict(zip(headers, row)) for row in sheet.iter_rows(min_row=2, values_only=True)]

    def test_all_pages_include_current_af_payment_contact_and_safe_literals(self):
        row = self.fixture._data()['rows'][0]
        with self.app.app_context():
            db = get_db()
            update_attestation_verification(db, self.event, self.batch, row['id'], None, 'verified', None)
            db.execute('UPDATE registrants SET first_name = ? WHERE id = ?', ('=1+1', row['id']))
            db.commit()
        sheet, rows = self.export(page=2, per_page=25)
        self.assertEqual(30, len(rows))
        first = rows[0]
        self.assertEqual('Verified', first['AF Status'])
        self.assertEqual('https://files.example.com/form-1.pdf', first['AF Form Link'])
        self.assertEqual('Payment Validated', first['Payment Status'])
        self.assertEqual('0917001', first['Mobile Number'])
        self.assertEqual('T-001', first['Ticket Code'])
        self.assertEqual('=1+1', first['First Name'])
        self.assertEqual('s', sheet['B2'].data_type)
        self.assertEqual(['Last Name', 'First Name'], [sheet['A1'].value, sheet['B1'].value])
        self.assertTrue({'FB Outreach Count', 'Pending Remarks', 'Resolved Remarks',
                         'Last Reviewed By', 'Last Reviewed At (PHT)', 'Batch ID',
                         'Registration Code'}.isdisjoint(first))
        self.assertIsNone(rows[2]['AF Form Link'])
        self.assertNotIn('source_data_json', first)

    def test_filter_search_sort_and_batch_boundaries(self):
        params = dict(search='person', filters=json.dumps([
            {'field': 'shirt_size', 'operator': 'equals', 'value': 'S'}]),
            sort='registration_code', direction='desc')
        _, rows = self.export(**params)
        expected = self.fixture._data(**params)['rows']
        self.assertEqual([row['ticket_code'] for row in expected],
                         [row['Ticket Code'] for row in rows])
        other_batch = self.fixture._process(self.fixture.event_b)
        self.assertEqual(400, self.client.get(self.url, query_string={'batch': other_batch}).status_code)
        self.fixture._process(self.event)
        _, historical = self.export(batch=self.batch)
        _, all_batches = self.export(batch='all')
        self.assertEqual(30, len(historical))
        self.assertEqual(60, len(all_batches))
        self.assertEqual(400, self.client.get(self.url, query_string={'filters': 'invalid'}).status_code)

    def test_default_export_orders_last_then_first_name_with_blanks_last(self):
        with self.app.app_context():
            db = get_db()
            for code, last, first in [('R-001', 'zulu', 'Jane'), ('R-002', 'alpha', 'Zoe'),
                                      ('R-003', 'Alpha', 'Amy'), ('R-004', '', 'Blank')]:
                db.execute('UPDATE registrants SET last_name = ?, first_name = ? WHERE registration_code = ?',
                           (last, first, code))
            db.commit()
        _, rows = self.export()
        self.assertEqual(['Amy', 'Zoe'], [row['First Name'] for row in rows[:2]])
        self.assertEqual('zulu', rows[-2]['Last Name'])
        self.assertIsNone(rows[-1]['Last Name'])

    def test_empty_results_auth_and_registration_role(self):
        _, rows = self.export(search='no-such-person')
        self.assertEqual([], rows)
        self.app.config['AUTHENTICATION_DISABLED'] = False
        self.assertEqual(302, self.client.get(self.url).status_code)
        self.app.config['AUTHENTICATION_DISABLED'] = True
        with patch('app.routes.can_view_registrations', return_value=False):
            self.assertEqual(403, self.client.get(self.url).status_code)
        from app.auth import CAPABILITY_VIEW_REGISTRATIONS, REGISTRATION_ENDPOINT_CAPABILITIES
        self.assertEqual(CAPABILITY_VIEW_REGISTRATIONS,
                         REGISTRATION_ENDPOINT_CAPABILITIES['dashboard.export_registrations'])

    def test_approved_registration_operator_can_download(self):
        auth = auth_fixtures.AuthenticationTests()
        auth.setUp()
        self.addCleanup(auth.tearDown)
        auth.create_user('export-operator', role='registration')
        auth.login('export-operator', 'StrongPassword12!')
        with auth.app.app_context():
            db = get_db()
            event = db.execute("INSERT INTO events (name) VALUES ('Export access')").lastrowid
            db.commit()
        response = auth.client.get(f'/events/{event}/registrations/export')
        self.assertEqual(200, response.status_code)
        self.assertIn('spreadsheetml.sheet', response.content_type)
