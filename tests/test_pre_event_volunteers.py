import io
import re
import unittest
from html import unescape
from unittest.mock import patch

from flask import template_rendered
from openpyxl import Workbook, load_workbook

from app.db import get_db
from app.pre_event_volunteers import cluster_roster
from app.volunteer_storage import load_snapshot
from tests import test_phase1 as fixtures
from tests.test_volunteer_registration import csv_bytes, exports


def volunteer_files():
    tickets, registrants = exports()
    for index, first, last in [(2, 'Ben', 'Bello'), (3, 'Cara', 'Cruz')]:
        tickets.append(dict(tickets[0], **{'Ticket Code': f'T{index}'}))
        registrants.append(dict(registrants[0], **{
            'Registration Code': f'R{index}', 'Ticket Code': f'T{index}',
            'First Name': first, 'Last Name': last, 'Email Address': f'{first.lower()}@example.test',
            'Mobile Number': f'0917000000{index}',
        }))
    tickets.append(dict(tickets[0], **{'Ticket Code': 'UNUSED'}))
    for row in tickets:
        row['Pre-Event Check-in Date Time'] = '' if row['Ticket Code'] == 'T2' else '2026-11-27 09:00:00'
    return tickets, registrants


def cluster_workbook(ben_cluster='Programs', include_cluster=True):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Volunteers Database'
    sheet.append(['First name', 'Last name', 'Email Address', 'Contact Number', 'Cluster' if include_cluster else 'Other'])
    sheet.append(['Ana', 'Alba', 'ana@example.test', '09171234567', 'Logistics'])
    sheet.append(['Ben', 'Bello', 'ben@example.test', '09170000002', ben_cluster])
    sheet.append(['Cara', 'Cruz', 'not-cara@example.test', '09999999999', 'Logistics'])
    sheet.append(['Dan', 'Dale', 'dan@example.test', '09170000004', 'Programs'])
    output = io.BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


class PreEventVolunteersTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app, self.event = self.fixture.app, self.fixture.event_a
        self.client = self.app.test_client()
        self.url = f'/events/{self.event}/pre-event/volunteers'

    def upload_roster(self, content=None):
        return self.client.post(self.url + '/clusters/upload', data={
            'workbook': (io.BytesIO(content if content is not None else cluster_workbook()), 'volunteers.xlsx'),
        }, follow_redirects=True)

    def upload_tickets(self, tickets=None, registrants=True):
        source, people = volunteer_files()
        data = {'tickets': (io.BytesIO(csv_bytes(source if tickets is None else tickets)), 'volunteer-tickets.csv')}
        if registrants:
            data['registrants'] = (io.BytesIO(csv_bytes(people)), 'volunteer-registrants.csv')
        return self.client.post(self.url + '/upload', data=data, follow_redirects=True)

    def context(self, path=None):
        contexts = []

        def capture(sender, template, context, **extra):
            contexts.append(context)

        template_rendered.connect(capture, self.app)
        try:
            response = self.client.get(path or self.url)
            self.assertEqual(200, response.status_code)
        finally:
            template_rendered.disconnect(capture, self.app)
        return contexts[-1]

    def test_tabs_reuse_volunteer_sources_and_require_contact_verified_identity(self):
        self.assertIn(b'Volunteers', self.client.get(self.url).data)
        self.upload_roster()
        response = self.upload_tickets()
        self.assertEqual(200, response.status_code)
        self.assertIn(b'Attendance per cluster', response.data)
        self.assertIn(b'2 checked in; 1 not checked in; 3 total registrants.', response.data)
        self.assertIn(b'50.0 percent checked in for logistics; 1 of 2 roster volunteers.', response.data)
        context = self.context()
        self.assertEqual(3, context['registrant_report']['total'])
        result = context['attendance']
        self.assertEqual((4, 1, 1, 2), (result['total'], result['checked_in'], result['not_checked_in'], result['unmatched']))
        self.assertEqual(2, result['unmatched_checked_in'])
        with self.app.app_context():
            self.assertEqual(3, load_snapshot(self.event, registrations=True)['registrant_count'])
            self.assertEqual(4, len(load_snapshot(self.event)['rows']))
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_all_count_lists_and_export_match_the_cluster_population(self):
        self.upload_roster()
        self.upload_tickets()
        page = self.client.get(self.url)
        links = re.findall(rb'<a class="pre-event-count-link"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', page.data)
        self.assertGreater(len(links), 15)
        for href, number in links:
            if number.isdigit():
                path = unescape(href.decode())
                self.assertIn('/pre-event/volunteers/people', path)
                self.assertEqual(int(number), len(self.context(path)['rows']))
        unmatched = self.context(self.url + '/people?metric=unmatched')['rows']
        self.assertEqual(['Cara Cruz', 'Dan Dale'], [row['name'] for row in unmatched])
        response = self.client.get(self.url + '/clusters/export')
        self.assertEqual(200, response.status_code)
        self.assertIn('attachment', response.headers['Content-Disposition'])
        workbook = load_workbook(io.BytesIO(response.data))
        sheet = workbook.active
        self.assertEqual('Volunteer Clusters', sheet.title)
        self.assertEqual('Cluster', sheet['A1'].value)
        self.assertEqual([('Logistics', 'Ana Alba'), ('Programs', 'Ben Bello')],
                         [(row[0], row[1]) for row in sheet.iter_rows(min_row=2, values_only=True)])
        workbook.close()

    def test_latest_ticket_and_roster_uploads_recalculate_without_touching_participants(self):
        participant_url = f'/events/{self.event}/pre-event/upload'
        self.client.post(participant_url, data={'tickets': (io.BytesIO(
            b'Ticket Code,Pre-Event Check-in Date Time\nP1,date\n'), 'participants.csv')})
        self.upload_roster()
        self.upload_tickets()
        tickets, _ = volunteer_files()
        for row in tickets:
            row['Pre-Event Check-in Date Time'] = ''
        self.upload_tickets(tickets, registrants=False)
        self.assertEqual(0, self.context()['registrant_report']['checked_in'])
        self.upload_roster(cluster_workbook('Admin'))
        self.assertIn('Admin', [row['label'] for row in self.context()['attendance']['colors']])
        with self.app.app_context():
            db = get_db()
            self.assertEqual(1, db.execute('SELECT checked_in FROM pre_event_snapshots WHERE event_id=?', (self.event,)).fetchone()[0])
            self.assertEqual(1, db.execute('SELECT COUNT(*) FROM pre_event_volunteer_snapshots').fetchone()[0])
        other = self.client.get(f'/events/{self.fixture.event_b}/pre-event/volunteers')
        self.assertNotIn(b'Attendance per cluster', other.data)
        self.assertEqual(409, self.client.get(f'/events/{self.fixture.event_b}/pre-event/volunteers/clusters/export').status_code)

    def test_bad_uploads_preserve_prior_sources_and_reject_participant_or_other_event_tickets(self):
        self.upload_roster()
        self.upload_tickets()
        for changed in ('Ticket Name', 'Event Name', 'Slug'):
            tickets, _ = volunteer_files()
            for row in tickets:
                row[changed] = 'Wrong value'
            response = self.upload_tickets(tickets, registrants=False)
            self.assertIn(b'class="flash error"', response.data)
            self.assertEqual(2, self.context()['registrant_report']['checked_in'])
        response = self.upload_roster(cluster_workbook(include_cluster=False))
        self.assertIn(b'Cluster', response.data)
        self.assertEqual(4, self.context()['attendance']['total'])
        with self.app.app_context():
            self.assertEqual(1, get_db().execute('SELECT COUNT(*) FROM pre_event_volunteer_snapshots').fetchone()[0])

    def test_access_csrf_event_boundaries_and_delete_cascade(self):
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.get(self.url).status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + '/upload').status_code)
        self.app.config.update(WTF_CSRF_ENABLED=False)
        with patch('app.pre_event.can_view_imports', return_value=False):
            self.assertEqual(403, self.client.get(self.url).status_code)
            self.assertEqual(403, self.client.get(self.url + '/clusters/export').status_code)
        with patch('app.auth.import_mutations_allowed', return_value=False):
            self.assertEqual(403, self.client.post(self.url + '/upload').status_code)
        self.assertEqual(404, self.client.get('/events/999999/pre-event/volunteers').status_code)
        self.upload_roster()
        self.upload_tickets()
        with self.app.app_context():
            db = get_db()
            db.execute('DELETE FROM events WHERE id=?', (self.event,))
            db.commit()
            self.assertEqual(0, db.execute('SELECT COUNT(*) FROM pre_event_volunteer_snapshots').fetchone()[0])

    def test_existing_roster_and_registration_sources_work_without_new_uploads(self):
        self.upload_roster()
        self.upload_tickets()
        with self.app.app_context():
            get_db().execute('DELETE FROM pre_event_volunteer_snapshots')
            get_db().commit()
            groups, people = cluster_roster(load_snapshot(self.event), load_snapshot(self.event, registrations=True))
            self.assertEqual(4, groups['total'])
            self.assertEqual(3, len(people))
        context = self.context()
        self.assertEqual(3, context['registrant_report']['total'])
        self.assertIsNone(context['attendance'])
        self.assertIn('latest volunteer Generated Tickets', context['attendance_message'])
        self.assertEqual(4, len(self.context(self.url + '/people')['rows']))


if __name__ == '__main__':
    unittest.main()
