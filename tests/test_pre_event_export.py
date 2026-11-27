import io
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from app.db import get_db
from app.pre_event_export import participant_colors_workbook
from tests import test_phase1 as fixtures
from tests.test_pre_event_colors import color_workbook


class ParticipantColorExportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.app.test_client()
        self.event = self.fixture.event_a
        self.url = f'/events/{self.event}/pre-event'

    def prepare(self):
        batch = self.fixture._process(self.event)
        with self.app.app_context():
            db = get_db()
            for code, first in [('T-MAIN', 'Zulu'), ('T-LOCAL', 'Alex'), ('T-INTL', 'Bea')]:
                db.execute('UPDATE registrants SET first_name=?,last_name=? WHERE batch_id=? AND ticket_code=?',
                           (first, 'Person', batch, code))
            db.commit()
        workbook = color_workbook([
            [1, 'Red', None, None, None, 'Bea', 'Person'],
            [2, 'Green', None, None, None, 'Zulu', 'Person'],
            [3, 'Green', None, None, None, 'Alex', 'Person'],
            [4, 'Green', None, None, None, 'Unmatched', 'Person'],
        ])
        self.client.post(self.url + '/colors/upload', data={'colors': (io.BytesIO(workbook), 'colors.xlsx')})
        self.client.post(self.url + '/upload', data={'tickets': (io.BytesIO(
            b'Ticket Code,Pre-Event Check-in Date Time\nT-MAIN,date\nT-LOCAL,\nT-INTL,date\nT-NOREG,date\n'
        ), 'tickets.csv')})

    def test_download_groups_by_color_sorts_names_and_excludes_all_unmatched(self):
        self.prepare()
        self.assertIn(b'Export Excel', self.client.get(self.url).data)
        response = self.client.get(self.url + '/colors/export')
        self.assertEqual(200, response.status_code)
        self.assertIn('attachment', response.headers['Content-Disposition'])
        self.assertIn('.xlsx', response.headers['Content-Disposition'])
        self.assertIn('no-store', response.headers['Cache-Control'])
        with io.BytesIO(response.data) as stream:
            workbook = load_workbook(stream)
            sheet = workbook.active
            rows = list(sheet.iter_rows(values_only=True))
            self.assertEqual(('Team Color', 'Name', 'Attendance', 'Ticket Code'), rows[0])
            self.assertEqual([
                ('Green', 'Alex Person', 'Not checked in', 't-local'),
                ('Green', 'Zulu Person', 'Checked in', 't-main'),
                ('Red', 'Bea Person', 'Checked in', 't-intl'),
            ], rows[1:])
            self.assertEqual('B2', sheet.freeze_panes)
            self.assertEqual('A1:D4', sheet.auto_filter.ref)
            workbook.close()

    def test_export_requires_current_event_data_and_existing_view_permission(self):
        self.assertEqual(409, self.client.get(self.url + '/colors/export').status_code)
        self.prepare()
        self.assertEqual(409, self.client.get(
            f'/events/{self.fixture.event_b}/pre-event/colors/export').status_code)
        self.assertEqual(404, self.client.get('/events/999999/pre-event/colors/export').status_code)
        with patch('app.pre_event.can_view_imports', return_value=False):
            self.assertEqual(403, self.client.get(self.url + '/colors/export').status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.get(self.url + '/colors/export').status_code)

    def test_imported_text_stays_literal_and_empty_export_is_valid(self):
        output = participant_colors_workbook([
            dict(name='=1+1\x01', color='Green', status='checked_in', ticket_code='00123'),
            dict(name='Excluded', color='Green', status='unmatched', ticket_code=''),
        ])
        workbook = load_workbook(output)
        self.assertEqual('=1+1', workbook.active['B2'].value)
        self.assertEqual('s', workbook.active['B2'].data_type)
        self.assertEqual('00123', workbook.active['D2'].value)
        self.assertEqual(2, workbook.active.max_row)
        workbook.close()
        workbook = load_workbook(participant_colors_workbook([]))
        self.assertEqual(1, workbook.active.max_row)
        workbook.close()


if __name__ == '__main__':
    unittest.main()
