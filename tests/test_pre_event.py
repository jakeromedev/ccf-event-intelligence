import io
import unittest
from unittest.mock import patch

from app.db import get_db
from app.pre_event import MAX_BYTES, summarize_tickets
from tests import test_phase1 as fixtures


CSV = (b'Ticket Code,Pre-Event Check-in Date Time,Check-in Date Time\n'
       b'T1,2026-11-27 09:00:00,\nT2,   ,2026-11-27 10:00:00\n'
       b'T3,2026-11-27 09:30:00,\n\n')


class TicketSummaryTests(unittest.TestCase):
    def test_counts_only_pre_event_values_and_accepts_export_header_variants(self):
        self.assertEqual((3, 2), summarize_tickets(CSV))
        for header in ('Pre-event Checkin Datetime', 'Pre Event Check-In DateTime'):
            content = '\ufeffTicket Code,' + header + '\nT1,any non-empty value\nT2,\n'
            self.assertEqual((2, 1), summarize_tickets(content.encode()))
        self.assertEqual((1, 0), summarize_tickets(b'Ticket Code,Pre-event checkin datetime\nT1,\n'))
        self.assertEqual((1, 1), summarize_tickets(b'Ticket Code,Pre-event checkin datetime\nT1,value\n'))

    def test_rejects_ambiguous_or_malformed_exports(self):
        invalid = [b'', b'Ticket Code,Check-in Date Time\nT1,date\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\n,date\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\nT1,\n t1 ,date\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\nT1\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\nT1,date,extra\n',
                   b'Ticket Code,Pre-Event Check-in Date Time\nT1,"unfinished\n',
                   b'Ticket Code,Ticket Code,Pre-Event Check-in Date Time\nT1,T1,\n',
                   b'\xff', b'x' * (MAX_BYTES + 1)]
        for content in invalid:
            with self.subTest(content=content[:80]), self.assertRaises(ValueError):
                summarize_tickets(content)


class PreEventPageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.app.test_client()
        self.event = self.fixture.event_a
        self.url = f'/events/{self.event}/pre-event'

    def upload(self, content=CSV, filename='tickets.csv'):
        return self.client.post(self.url + '/upload', data={
            'tickets': (io.BytesIO(content), filename),
        }, follow_redirects=True)

    def activate_registrants(self):
        batch = self.fixture._process(self.event)
        with self.app.app_context():
            db = get_db()
            for number in range(1, 6):
                db.execute('UPDATE registrants SET ticket_code=? WHERE batch_id=? AND registration_code=?',
                           (f'T{number}', batch, f'R-{number}'))
            db.commit()

    def test_latest_upload_replaces_summary_and_is_isolated_from_other_events_and_imports(self):
        self.assertIn(b'No tickets uploaded yet', self.client.get(self.url).data)
        self.activate_registrants()
        response = self.upload()
        self.assertEqual(200, response.status_code)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn(b'2 checked in; 3 not checked in; 5 total registrants.', response.data)
        self.assertIn(b'40.0%', response.data)
        self.assertEqual(1, response.data.count(b'class="pre-event-pie"'))
        self.assertIn(b'aria-label="Pre-Event"', response.data)
        self.assertIn(b'No tickets uploaded yet', self.client.get(
            f'/events/{self.fixture.event_b}/pre-event').data)
        replacement = b'Ticket Code,Pre-event checkin datetime\nT4,\n'
        response = self.upload(replacement, 'latest.csv')
        self.assertIn(b'0 checked in; 5 not checked in; 5 total registrants.', response.data)
        self.assertIn(b'latest.csv', self.client.get(self.url).data)
        with self.app.app_context():
            db = get_db()
            self.assertEqual(1, db.execute('SELECT COUNT(*) FROM pre_event_snapshots').fetchone()[0])
            self.assertEqual(1, db.execute('SELECT COUNT(*) FROM import_batches').fetchone()[0])

    def test_bad_replacement_keeps_previous_summary_and_missing_event_is_404(self):
        self.activate_registrants()
        self.upload()
        for content, name in [(b'bad', 'bad.csv'), (CSV, 'bad.xlsx')]:
            response = self.upload(content, name)
            self.assertIn(b'2 checked in; 3 not checked in; 5 total registrants.', response.data)
        self.assertEqual(404, self.client.get('/events/999999/pre-event').status_code)
        self.assertEqual(404, self.client.post('/events/999999/pre-event/upload').status_code)

    def test_chart_excludes_extra_tickets_and_tracks_the_active_registrant_import(self):
        response = self.upload()
        self.assertIn(b'Upload registrants to set the base quantity', response.data)
        self.assertNotIn(b'class="pre-event-pie"', response.data)
        self.activate_registrants()
        self.upload(CSV + b'T-NOT-A-REGISTRANT,date,\n')
        self.assertIn(b'2 checked in; 3 not checked in; 5 total registrants.', self.client.get(self.url).data)
        checked = self.client.get(self.url + '/people?scope=registrants&metric=checked_in')
        self.assertIn(b'2 records', checked.data)
        self.assertNotIn(b't-not-a-registrant', checked.data)
        missing = self.client.get(self.url + '/people?scope=registrants&metric=not_checked_in')
        self.assertIn(b'3 records', missing.data)
        self.assertIn(b'No matching ticket in the latest upload', missing.data)
        self.fixture._write_fixture(registrant_limit=2)
        self.fixture._process(self.event)
        self.assertIn(b'0 checked in; 2 not checked in; 2 total registrants.', self.client.get(self.url).data)

    def test_authentication_authorization_and_csrf(self):
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.get(self.url).status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + '/upload').status_code)
        self.app.config.update(WTF_CSRF_ENABLED=False)
        with patch('app.pre_event.can_view_imports', return_value=False):
            self.assertEqual(403, self.client.get(self.url).status_code)
            self.assertEqual(403, self.client.post(self.url + '/upload').status_code)
        with patch('app.auth.import_mutations_allowed', return_value=False):
            self.assertEqual(403, self.client.post(self.url + '/upload').status_code)


if __name__ == '__main__':
    unittest.main()
