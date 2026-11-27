import io
import json
import re
import unittest
from html import unescape
from unittest.mock import patch

from flask import template_rendered

from openpyxl import Workbook
from sqlalchemy.exc import SQLAlchemyError

from app.db import get_db
from app.pre_event_colors import MAX_BYTES, summarize_colors
from tests import test_pre_event as page_fixtures


def color_workbook(rows=None):
    book = Workbook()
    sheet = book.active
    sheet.title = 'PARTICIPANTS(90)'
    sheet.append(['#', 'Team Color', 'Role', 'Room', None, 'First name', 'Last name', 'Check In'])
    if rows is None:
        rows = [
            ['Ararat Lodge'],
            [1, 'Green / Emerald', None, 'A101', None, 'Alex', 'One', False],
            [2, 'Green / Emerald', None, 'A101', None, 'Bea', 'Two', True],
            ['Bethel Lodge'],
            [3, 'Red / Crimson', None, 'B101', None, 'Cam', 'Three', False],
            [4, '', None, 'B101', None, 'Dan', 'Four', None],
        ]
    for row in rows:
        sheet.append(row)
    # Side pivot counts and formatting-only rows must not inflate the result.
    sheet['R3'] = 'Team Color'
    sheet['R4'] = 'Green / Emerald'
    sheet['S4'] = 999
    sheet['R40'] = 'Grand Total'
    sheet['S40'] = 999
    sheet['A50'].number_format = '0'
    output = io.BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


class ColorWorkbookTests(unittest.TestCase):
    def test_counts_roster_people_ignoring_checkboxes_lodges_and_pivots(self):
        result = summarize_colors(color_workbook())
        self.assertEqual(4, result['total'])
        self.assertEqual({'Green / Emerald': 2, 'Red / Crimson': 1, 'Unassigned': 1},
                         {row['label']: row['count'] for row in result['colors']})
        self.assertEqual('PARTICIPANTS(90)', result['sheet'])
        self.assertEqual('Alex One', result['participants'][0]['name'])

    def test_color_labels_merge_case_and_spacing_and_unknown_colors_are_safe(self):
        result = summarize_colors(color_workbook([
            [1, ' Green  / Emerald ', None, None, None, 'Alex', 'One'],
            [2, 'green / emerald', None, None, None, 'Bea', 'Two'],
            [3, '<script>alert(1)</script>', None, None, None, 'Cam', 'Three'],
        ]))
        self.assertEqual(3, result['total'])
        self.assertEqual(2, next(row['count'] for row in result['colors'] if row['label'] == 'Green / Emerald'))
        self.assertEqual('#64748b', result['colors'][0]['swatch'])

    def test_rejects_bad_empty_incomplete_and_duplicate_rosters(self):
        invalid = [b'bad', b'x' * (MAX_BYTES + 1), color_workbook([]),
                   color_workbook([[1, 'Green', None, None, None, 'Alex', None]]),
                   color_workbook([[1, 'Green', None, None, None, 'Alex', 'One'],
                                   [2, 'Red', None, None, None, ' alex ', 'ONE']])]
        for content in invalid:
            with self.subTest(size=len(content)), self.assertRaises(ValueError):
                summarize_colors(content)


class ColorUploadTests(unittest.TestCase):
    def setUp(self):
        self.fixture = page_fixtures.PreEventPageTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app, self.client, self.event, self.url = (
            self.fixture.app, self.fixture.client, self.fixture.event, self.fixture.url)

    def upload(self, content=None, filename='Participant Color.xlsx'):
        return self.client.post(self.url + '/colors/upload', data={
            'colors': (io.BytesIO(content if content is not None else color_workbook()), filename),
        }, follow_redirects=True)

    def test_latest_color_snapshot_is_independent_persistent_and_event_scoped(self):
        response = self.upload()
        self.assertEqual(200, response.status_code)
        self.assertIn(b'Attendance per color', response.data)
        self.assertIn(b'Green / Emerald', response.data)
        self.assertIn(b'Unassigned', response.data)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.fixture.upload(page_fixtures.CSV)
        replacement = color_workbook([[1, 'Purple', None, None, None, 'New', 'Person']])
        self.upload(replacement)
        with self.app.app_context():
            db = get_db()
            rows = db.execute('SELECT payload FROM pre_event_color_snapshots').fetchall()
            self.assertEqual(1, len(rows))
            self.assertEqual(1, json.loads(rows[0]['payload'])['total'])
            self.assertEqual(3, db.execute('SELECT total FROM pre_event_snapshots').fetchone()[0])
        page = self.client.get(self.url)
        self.assertIn(b'Upload registrants to set the base quantity', page.data)
        self.assertNotIn(b'Green / Emerald', page.data)
        other = self.client.get(f'/events/{self.fixture.fixture.event_b}/pre-event')
        self.assertNotIn(b'Purple', other.data)

    def test_rejected_upload_or_database_error_preserves_previous_snapshot(self):
        self.upload()
        for content, name in [(b'bad', 'bad.xlsx'), (color_workbook(), 'bad.csv')]:
            self.assertIn(b'Green / Emerald', self.upload(content, name).data)
        with patch('app.pre_event.summarize_colors', side_effect=SQLAlchemyError()):
            self.assertIn(b'previous color summary is unchanged', self.upload().data)
        self.assertIn(b'Green / Emerald', self.client.get(self.url).data)
        with self.app.app_context():
            db = get_db()
            db.execute('DELETE FROM events WHERE id = ?', (self.event,))
            db.commit()
            self.assertEqual(0, db.execute('SELECT COUNT(*) FROM pre_event_color_snapshots').fetchone()[0])

    def test_permissions_csrf_missing_event_and_escaping(self):
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.post(self.url + '/colors/upload').status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + '/colors/upload').status_code)
        self.app.config.update(WTF_CSRF_ENABLED=False)
        with patch('app.pre_event.can_view_imports', return_value=False):
            self.assertEqual(403, self.client.post(self.url + '/colors/upload').status_code)
        with patch('app.auth.import_mutations_allowed', return_value=False):
            self.assertEqual(403, self.client.post(self.url + '/colors/upload').status_code)
        self.assertEqual(404, self.client.post('/events/999999/pre-event/colors/upload').status_code)
        response = self.upload(color_workbook([[1, '<script>bad</script>', None, None, None, 'A', 'B']]))
        self.assertNotIn(b'<script>bad</script>', response.data)
        self.assertIn(b'&lt;script&gt;bad&lt;/script&gt;', response.data)

    def attendance_context(self, path=None):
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

    def test_attendance_uses_latest_tickets_and_recalculates_after_either_upload(self):
        batch = self.fixture.fixture._process(self.event)
        with self.app.app_context():
            db = get_db()
            for code, first, last in [('T-MAIN', 'Alex', 'One'), ('T-LOCAL', 'Bea', 'Two'),
                                      ('T-INTL', 'Cam', 'Three')]:
                db.execute('UPDATE registrants SET first_name=?, last_name=? WHERE batch_id=? AND ticket_code=?',
                           (first, last, batch, code))
            db.commit()
        self.upload()
        tickets = (b'Ticket Code,Pre-Event Check-in Date Time,Check-in Date Time,Buyer Name\n'
                   b'T-MAIN,date,,\nT-LOCAL,,date,\nT-INTL,date,,\nT-NOREG,date,,Dan Four\n')
        self.fixture.upload(tickets)
        result = self.attendance_context()['attendance']
        self.assertEqual((2, 1, 1), (result['checked_in'], result['not_checked_in'], result['unmatched']))
        green = next(row for row in result['colors'] if row['label'] == 'Green / Emerald')
        self.assertEqual((1, 1, 0), (green['checked_in'], green['not_checked_in'], green['unmatched']))
        self.assertEqual(1, result['unmatched_checked_in'])
        self.fixture.upload(tickets.replace(b'T-MAIN,date', b'T-MAIN,'))
        result = self.attendance_context()['attendance']
        self.assertEqual((1, 2), (result['checked_in'], result['not_checked_in']))
        self.upload(color_workbook([[1, 'Purple', None, None, None, 'Cam', 'Three', False]]))
        result = self.attendance_context()['attendance']
        self.assertEqual((1, 1, 0), (result['total'], result['checked_in'], result['unmatched']))
        self.assertEqual('Purple', result['colors'][0]['label'])
        # Registrants in another event cannot supply this event's identity links.
        with self.app.app_context():
            db = get_db()
            db.execute("UPDATE import_batches SET status='inactive', active_event_id=NULL WHERE id=?", (batch,))
            db.commit()
        context = self.attendance_context()
        self.assertIsNone(context['attendance'])
        self.assertIn('Activate a Registrants import', context['attendance_message'])

    def test_legacy_uploads_require_reupload_instead_of_showing_false_zeroes(self):
        self.upload()
        context = self.attendance_context()
        self.assertIsNone(context['attendance'])
        self.assertIn('Upload the latest Generated Tickets', context['attendance_message'])
        with self.app.app_context():
            db = get_db()
            row = db.execute('SELECT payload FROM pre_event_color_snapshots WHERE event_id=?', (self.event,)).fetchone()
            legacy = json.loads(row[0])
            legacy.pop('participants')
            db.execute('UPDATE pre_event_color_snapshots SET payload=? WHERE event_id=?', (json.dumps(legacy), self.event))
            db.commit()
        context = self.attendance_context()
        self.assertIsNone(context['attendance'])
        self.assertIn('Re-upload the Participant Color', context['attendance_message'])

    def test_every_count_opens_a_list_with_exactly_that_many_names(self):
        batch = self.fixture.fixture._process(self.event)
        with self.app.app_context():
            db = get_db()
            for code, first, last in [('T-MAIN', 'Alex', 'One'), ('T-LOCAL', 'Bea', 'Two'),
                                      ('T-INTL', 'Cam', 'Three')]:
                db.execute('UPDATE registrants SET first_name=?,last_name=? WHERE batch_id=? AND ticket_code=?',
                           (first, last, batch, code))
            db.commit()
        self.upload()
        self.fixture.upload(b'Ticket Code,Pre-Event Check-in Date Time\nT-MAIN,date\nT-LOCAL,\nT-INTL,date\nT-NOREG,date\n')
        page = self.client.get(self.url)
        links = re.findall(rb'<a class="pre-event-count-link"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', page.data)
        self.assertGreater(len(links), 20)
        self.assertIn(b'Check-in rate</th>', page.data)
        self.assertIn(b'50.0 percent checked in for green / emerald; 1 of 2 roster participants.', page.data)
        self.assertIn(b'100.0 percent checked in for red / crimson; 1 of 1 roster participants.', page.data)
        self.assertIn(b'0.0 percent checked in for unassigned; 0 of 1 roster participants.', page.data)
        for href, text in links:
            if not text.isdigit():
                continue
            context = self.attendance_context(unescape(href.decode()))
            self.assertEqual(int(text), len(context['rows']), href)
        context = self.attendance_context(self.url + '/people?metric=checked_in&color=green+%2F+emerald')
        self.assertEqual(['Alex One'], [row['name'] for row in context['rows']])
        context = self.attendance_context(self.url + '/people?metric=unmatched')
        self.assertEqual(['Dan Four'], [row['name'] for row in context['rows']])
        context = self.attendance_context(self.url + '/people?scope=unlinked&metric=checked_in')
        self.assertEqual('t-noreg', context['rows'][0]['ticket_code'])
        self.assertEqual('Name unavailable', context['rows'][0]['name'])

    def test_roster_names_work_without_tickets_and_detail_routes_validate_access(self):
        self.upload(color_workbook([[1, 'Green', None, None, None, '<script>bad</script>', 'Person']]))
        page = self.client.get(self.url + '/people')
        self.assertEqual(200, page.status_code)
        self.assertIn(b'&lt;script&gt;bad&lt;/script&gt; Person', page.data)
        self.assertNotIn(b'<script>bad</script>', page.data)
        for query in ('scope=unknown', 'metric=unknown', 'color=missing', 'scope=tickets&metric=unmatched'):
            self.assertEqual(400, self.client.get(self.url + '/people?' + query).status_code)
        self.assertEqual(404, self.client.get('/events/999999/pre-event/people').status_code)
        with patch('app.pre_event.can_view_imports', return_value=False):
            self.assertEqual(403, self.client.get(self.url + '/people').status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.get(self.url + '/people').status_code)


if __name__ == '__main__':
    unittest.main()
