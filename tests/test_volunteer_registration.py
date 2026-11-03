import csv
import io
import json
import unittest

from app.volunteer_registration import RegistrationImportError, parse_exports, reconcile
from app.volunteers import save_snapshot, snapshot_path
from tests import test_phase1 as fixtures


def csv_bytes(rows):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def exports():
    ticket = dict(zip(["Event Name", "Slug", "Ticket Code", "Ticket Name", "Ticket Status", "Payment Status"],
                      ["Event A (Volunteers)", "volunteers-a", "T1", "Volunteer's Ticket", "Assigned", "Payment Validated"]))
    registrant = dict(zip(["Event Name", "Event Slug", "Registration Code", "Ticket Code", "Ticket Status",
                          "First Name", "Last Name", "Email Address", "Mobile Number"],
                         ["Event A (Volunteers)", "volunteers-a", "R1", "T1", "Assigned",
                          "Ana", "Alba", "ana@example.test", "+639171234567"]))
    return [ticket], [registrant]


def parse(tickets, registrants):
    return parse_exports(csv_bytes(tickets), "tickets.csv", csv_bytes(registrants), "registrants.csv", "Event A")


def roster():
    return dict(filename="roster.xlsx", uploaded_at="2026-11-03T00:00:00", sheet="Volunteers Database",
                fields=[dict(name=name, types="Text") for name in
                        ["First name", "Last name", "Email Address", "Contact Number"]],
                rows=[dict(number=2, cells=["Ana", "Alba", "ana@example.test", "09171234567"]),
                      dict(number=3, cells=["Ben", "Bello", "ben@example.test", "09179999999"])])


class RegistrationMatchingTests(unittest.TestCase):
    def test_verified_pending_and_unassigned_tickets(self):
        tickets, registrants = exports()
        tickets.append(dict(tickets[0], **{"Ticket Code": "Unused", "Ticket Status": "Available", "Payment Status": ""}))
        imported = parse(tickets, registrants)
        self.assertEqual(1, imported['unlinked_tickets'])
        result = reconcile(roster(), imported)
        self.assertEqual('Registered', result['results'][2]['status'])
        self.assertEqual('Not found', result['results'][3]['status'])
        tickets[0].update({"Ticket Status": "Pre-Assigned", "Payment Status": "For Payment Validation"})
        registrants[0]["Ticket Status"] = "Pre-Assigned"
        self.assertEqual('Pending validation', reconcile(roster(), parse(tickets, registrants))['results'][2]['status'])
        registrants[0]["Ticket Status"] = "Assigned"
        self.assertEqual('Needs review', reconcile(roster(), parse(tickets, registrants))['results'][2]['status'])

    def test_contact_fallback_name_only_conflicts_and_unmatched(self):
        tickets, registrants = exports()
        registrants[0]["Email Address"] = "different@example.test"
        self.assertEqual('Registered', reconcile(roster(), parse(tickets, registrants))['results'][2]['status'])
        registrants[0]["Mobile Number"] = ""
        self.assertEqual('Needs review', reconcile(roster(), parse(tickets, registrants))['results'][2]['status'])
        registrants[0]["Email Address"] = "ben@example.test"
        result = reconcile(roster(), parse(tickets, registrants))
        self.assertEqual(2, result['counts']['Needs review'])
        registrants[0].update({"First Name": "Missing", "Last Name": "Person", "Email Address": "missing@example.test"})
        result = reconcile(roster(), parse(tickets, registrants))
        self.assertEqual(1, len(result['unmatched']))
        self.assertEqual(2, result['counts']['Not found'])

    def test_duplicate_identity_never_confirms(self):
        tickets, registrants = exports()
        tickets.append(dict(tickets[0], **{"Ticket Code": "T2"}))
        registrants.append(dict(registrants[0], **{"Ticket Code": "T2", "Registration Code": "R2"}))
        result = reconcile(roster(), parse(tickets, registrants))
        self.assertEqual('Needs review', result['results'][2]['status'])
        original = roster()
        original['rows'].append(dict(number=4, cells=original['rows'][0]['cells'][:]))
        result = reconcile(original, parse(tickets[:1], registrants[:1]))
        self.assertEqual(2, result['counts']['Needs review'])

    def test_reject_wrong_event_duplicate_codes_and_missing_ticket(self):
        for field, value in [('Event Name', 'Wrong event'), ('Slug', 'Wrong slug'),
                             ('Ticket Code', ''), ('Ticket Name', 'Participant Ticket')]:
            tickets, registrants = exports()
            tickets[0][field] = value
            with self.subTest(field=field), self.assertRaises(RegistrationImportError):
                parse(tickets, registrants)
        tickets, registrants = exports()
        with self.assertRaises(RegistrationImportError):
            parse(tickets + tickets, registrants)
        registrants[0]['Ticket Code'] = 'Absent'
        with self.assertRaises(RegistrationImportError):
            parse(tickets, registrants)
        with self.assertRaises(RegistrationImportError):
            parse_exports(b'bad csv', 'tickets.csv', b'bad csv', 'registrants.csv', 'Event A')


class RegistrationUploadTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.app.test_client()
        self.event = self.fixture.event_a
        self.url = f'/events/{self.event}/volunteers'
        with self.app.app_context():
            save_snapshot(self.event, roster())

    def upload(self, tickets, registrants):
        return self.client.post(self.url + '/registrations', data={
            'tickets': (io.BytesIO(csv_bytes(tickets)), 'tickets.csv'),
            'registrants': (io.BytesIO(csv_bytes(registrants)), 'registrants.csv')}, follow_redirects=True)

    def test_import_filter_sort_evidence_and_atomic_replacement(self):
        tickets, registrants = exports()
        response = self.upload(tickets, registrants)
        self.assertEqual(200, response.status_code)
        self.assertIn(b'1 Registered', response.data)
        self.assertIn(b'Name + email', response.data)
        self.assertIn(b'Registration: R1', response.data)
        self.assertIn(b'Payment Validated', response.data)
        response = self.client.get(self.url, query_string={'registration_status': 'Registered'})
        self.assertIn(b'1 matching rows', response.data)
        self.assertIn(b'ana@example.test', response.data)
        self.assertNotIn(b'ben@example.test', response.data)
        self.assertEqual(200, self.client.get(self.url, query_string={'sort': 4}).status_code)
        tickets[0]['Event Name'] = 'Wrong Event'
        self.assertIn(b'1 Registered', self.upload(tickets, registrants).data)
        with self.app.app_context():
            self.assertFalse(snapshot_path(self.fixture.event_b, registrations=True).exists())
            original = json.loads(snapshot_path(self.event).read_text())
            self.assertEqual(4, len(original['fields']))
            imported = json.loads(snapshot_path(self.event, registrations=True).read_text())
            self.assertEqual('Event A (Volunteers)', imported['event_name'])
            # A replaced workbook is reconciled afresh, without stale source row matches.
            original['rows'] = original['rows'][1:]
            save_snapshot(self.event, original)
        response = self.client.get(self.url)
        self.assertIn(b'0 Registered', response.data)
        self.assertIn(b'1 imported registrants not found', response.data)

    def test_missing_files_auth_and_csrf(self):
        response = self.client.post(self.url + '/registrations', follow_redirects=True)
        self.assertIn(b'Select both', response.data)
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.post(self.url + '/registrations').status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + '/registrations').status_code)
