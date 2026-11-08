import csv
import io
import unittest

from app.volunteer_registration import RegistrationImportError, parse_exports, reconcile
from app.volunteer_storage import save_snapshot, load_snapshot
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
    def test_buyers_link_by_reference_and_reject_uncertain_payment(self):
        tickets, _ = exports()
        tickets[0]["Buyer Reference Number"] = "B1"
        buyers = [{"Event Name": "Event A (Volunteers)", "Slug": "volunteers-a",
                   "Buyer Reference Number": "B1", "Buyer Name": "Ana Alba",
                   "Email Address": "ana@example.test", "Mobile Number": "09171234567",
                   "Payment Status": "Payment Validated"}]
        imported = parse(tickets, buyers)
        self.assertEqual("buyers", imported["source_type"])
        self.assertEqual("T1", imported["records"][0]["Ticket Code"])
        self.assertEqual("Registered", reconcile(roster(), imported)["results"][2]["status"])
        buyers[0]["Payment Status"] = "For Payment Validation"
        self.assertEqual("Needs review", parse(tickets, buyers)["records"][0]["status"])
        tickets[0].update({"Ticket Status": "Pre-Assigned", "Payment Status": "For Payment Validation"})
        self.assertEqual("Pending validation", parse(tickets, buyers)["records"][0]["status"])
        tickets.append(dict(tickets[0], **{"Ticket Code": "T2"}))
        self.assertTrue(all(r["status"] == "Needs review" for r in parse(tickets, buyers)["records"]))
        with self.assertRaises(RegistrationImportError):
            parse(tickets, buyers + buyers)
        buyers[0]["Buyer Reference Number"] = "Missing"
        with self.assertRaises(RegistrationImportError):
            parse(tickets, buyers)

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
            self.assertIsNone(load_snapshot(self.fixture.event_b, registrations=True))
            original = load_snapshot(self.event)
            self.assertEqual(4, len(original['fields']))
            imported = load_snapshot(self.event, registrations=True)
            self.assertEqual('Event A (Volunteers)', imported['event_name'])
            # A replaced workbook is reconciled afresh, without stale source row matches.
            original['rows'] = original['rows'][1:]
            save_snapshot(self.event, original)
        response = self.client.get(self.url)
        self.assertIn(b'0 Registered', response.data)
        self.assertIn(b'1 imported registrants not found', response.data)

    def test_missing_files_auth_and_csrf(self):
        response = self.client.post(self.url + '/registrations', follow_redirects=True)
        self.assertIn(b'Select Generated Tickets', response.data)
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.post(self.url + '/registrations').status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + '/registrations').status_code)

    def test_dashboard_registered_volunteers_matches_verification_not_logistics_toggle(self):
        url = f'/events/{self.event}/dashboard'
        self.assertEqual(0, self.client.get(url).get_json()['overview']['registered_volunteers'])
        tickets, registrants = exports()
        self.upload(tickets, registrants)
        for query in ('', '?include_volunteers=0&include_transport_volunteers=0'):
            overview = self.client.get(url + query).get_json()['overview']
            self.assertEqual(1, overview['registered_volunteers'])
        page = self.client.get(f'/events/{self.event}').data
        self.assertIn(b'Registered Volunteers', page)
        self.assertNotIn(b'Unique Volunteers', page)
        other = self.client.get(f'/events/{self.fixture.event_b}/dashboard').get_json()
        self.assertEqual(0, other['overview']['registered_volunteers'])
        tickets[0].update({'Ticket Status': 'Pre-Assigned', 'Payment Status': 'For Payment Validation'})
        registrants[0]['Ticket Status'] = 'Pre-Assigned'
        self.upload(tickets, registrants)
        self.assertEqual(0, self.client.get(url).get_json()['overview']['registered_volunteers'])
        tickets, registrants = exports()
        registrants[0]['Email Address'] = 'wrong@example.test'
        registrants[0]['Mobile Number'] = ''
        self.upload(tickets, registrants)
        self.assertEqual(0, self.client.get(url).get_json()['overview']['registered_volunteers'])

    def test_dashboard_shirt_toggle_uses_only_registered_roster_sizes(self):
        tickets, registrants = exports()
        registrants[0]['Shirt Size'] = 'XXL'
        original = roster()
        original['fields'].append(dict(name='Shirt Size', types='Text'))
        for row in original['rows']:
            row['cells'].append('S')
        with self.app.app_context():
            save_snapshot(self.event, original)
        self.upload(tickets, registrants)
        url = f'/events/{self.event}/dashboard'
        baseline = self.client.get(url + '?include_volunteers=0').get_json()['shirt_sizes']
        combined = self.client.get(url).get_json()['shirt_sizes']
        self.assertTrue(combined['include_volunteers'])
        self.assertEqual(1, combined['registered_volunteers'])
        self.assertEqual(baseline['total'] + 1, combined['total'])
        before = {item['key']: item['count'] for item in baseline['items']}
        after = {item['key']: item['count'] for item in combined['items']}
        self.assertEqual(before['2xl'], after['2xl'])
        self.assertEqual(before['s'] + 1, after['s'])
        self.assertAlmostEqual(100, sum(item['percentage'] for item in combined['items']))
        page = self.client.get(f'/events/{self.event}')
        self.assertIn(b'role="switch" checked', page.data)
        self.assertNotIn(b'name="include_volunteers" value="1" role="switch" checked', self.client.get(
            f'/events/{self.event}?include_volunteers=0').data)
        self.assertEqual(combined, self.client.get(
            url + '?include_volunteers=0&include_volunteers=1').get_json()['shirt_sizes'])
        other = self.client.get(f'/events/{self.fixture.event_b}/dashboard').get_json()['shirt_sizes']
        self.assertEqual(0, other['registered_volunteers'])
        tickets[0].update({'Ticket Status': 'Pre-Assigned', 'Payment Status': 'For Payment Validation'})
        registrants[0]['Ticket Status'] = 'Pre-Assigned'
        self.upload(tickets, registrants)
        pending = self.client.get(url).get_json()['shirt_sizes']
        self.assertEqual(baseline['total'], pending['total'])
        self.assertEqual(0, pending['registered_volunteers'])

    def test_dashboard_missing_roster_size_and_plural_field_fallback(self):
        imported = parse(*exports())
        with self.app.app_context():
            save_snapshot(self.event, imported, registrations=True)
        url = f'/events/{self.event}/dashboard'
        baseline = self.client.get(url + '?include_volunteers=0').get_json()['shirt_sizes']
        combined = self.client.get(url).get_json()['shirt_sizes']
        self.assertEqual(baseline['total'], combined['total'])
        self.assertEqual(baseline['unreported'] + 1, combined['unreported'])
        original = roster()
        original['fields'].extend([dict(name='Shirt Size'), dict(name='Shirt Sizes')])
        for row in original['rows']:
            row['cells'].extend(['', 'XXL'])
        with self.app.app_context():
            save_snapshot(self.event, original)
        combined = self.client.get(url).get_json()['shirt_sizes']
        self.assertEqual(baseline['total'] + 1, combined['total'])
        before = {item['key']: item['count'] for item in baseline['items']}
        after = {item['key']: item['count'] for item in combined['items']}
        self.assertEqual(before['2xl'] + 1, after['2xl'])
        self.assertNotIn(b'Upload the volunteer registration CSVs again',
                         self.client.get(f'/events/{self.event}').data)

    def test_transportation_uses_registration_trips_and_independent_toggle(self):
        tickets, registrants = exports()
        registrants[0].update({'Transportation From Ccf To Mmrc': 'Bus to MMRC',
                              'Transportation From MMRC': 'Carpool'})
        original = roster()
        original['fields'].append(dict(name='Transportation From Ccf To Mmrc'))
        for row in original['rows']:
            row['cells'].append('Public Transportation')
        with self.app.app_context():
            save_snapshot(self.event, original)
        self.upload(tickets, registrants)
        url = f'/events/{self.event}/dashboard'
        baseline = self.client.get(url + '?include_transport_volunteers=0').get_json()
        combined = self.client.get(url).get_json()
        self.assertEqual(baseline['shirt_sizes'], combined['shirt_sizes'])
        self.assertEqual(1, combined['transportation']['registered_volunteers'])
        self.assertEqual(baseline['transportation']['registrants'] + 1,
                         combined['transportation']['registrants'])
        for before, after, expected in zip(baseline['transportation']['directions'],
                                          combined['transportation']['directions'], ['bus', 'carpool']):
            self.assertEqual(before['total'] + 1, after['total'])
            for old, new in zip(before['items'], after['items']):
                self.assertEqual(old['count'] + (new['key'] == expected), new['count'])
            self.assertAlmostEqual(100, sum(item['percentage'] for item in after['items']))
        self.assertEqual(combined['transportation'], self.client.get(
            url + '?include_volunteers=0').get_json()['transportation'])
        tickets[0].update({'Ticket Status': 'Pre-Assigned', 'Payment Status': 'For Payment Validation'})
        registrants[0]['Ticket Status'] = 'Pre-Assigned'
        self.upload(tickets, registrants)
        pending = self.client.get(url).get_json()['transportation']
        self.assertEqual(0, pending['registered_volunteers'])
        self.assertEqual(baseline['transportation']['directions'], pending['directions'])

    def test_transportation_legacy_missing_and_conflicting_registration_answers(self):
        tickets, registrants = exports()
        imported = parse(tickets, registrants)
        del imported['records'][0]['transportation']
        with self.app.app_context():
            save_snapshot(self.event, imported, registrations=True)
        url = f'/events/{self.event}/dashboard'
        baseline = self.client.get(url + '?include_transport_volunteers=0').get_json()['transportation']
        legacy = self.client.get(url).get_json()['transportation']
        self.assertTrue(legacy['volunteer_transportation_needs_reimport'])
        for before, after in zip(baseline['directions'], legacy['directions']):
            self.assertEqual(before['unreported'] + 1, after['unreported'])
        registrants[0].update({'Transportation From Ccf To Mmrc': 'Bus',
                              'Transportation To MMRC': 'Carpool'})
        self.upload(tickets, registrants)
        current = self.client.get(url).get_json()['transportation']
        self.assertFalse(current['volunteer_transportation_needs_reimport'])
        self.assertEqual(baseline['directions'][0]['conflicts'] + 1, current['directions'][0]['conflicts'])
        other = self.client.get(f'/events/{self.fixture.event_b}/dashboard').get_json()['transportation']
        self.assertEqual(0, other['registered_volunteers'])
