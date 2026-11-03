import io
import unittest
from flask import template_rendered
from datetime import datetime
from unittest.mock import patch

from openpyxl import Workbook

from app.volunteers import VolunteerWorkbookError, examine_workbook
from app.volunteer_storage import load_snapshot
from tests import test_phase1 as fixtures


def workbook_bytes(sheet="Volunteers Database", count=2):
    workbook = Workbook()
    source = workbook.active
    source.title = sheet
    source.append(["Complete Name", "Contact Number", "Timestamp", "Column 49", "Shirt Sizes", "Shirt Size"])
    for index in range(count):
        source.append([f"Volunteer {index}", "09123456789" if index == 0 else 9123456789,
                       datetime(2026, 9, 1), None, "M", "L"])
    source.append([None] * 6)
    other = workbook.create_sheet("Other sheet")
    other.append(["OTHER_SHEET_SECRET"])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class WorkbookTests(unittest.TestCase):
    def test_analysis_preserves_values_and_ignores_other_sheets(self):
        report = examine_workbook(workbook_bytes(), "volunteers.xlsx")
        self.assertEqual(2, len(report["rows"]))
        self.assertEqual(6, len(report["fields"]))
        self.assertEqual("09123456789", report["rows"][0]["cells"][1])
        self.assertEqual("9123456789", report["rows"][1]["cells"][1])
        self.assertEqual("Text, Number", report["fields"][1]["types"])
        self.assertEqual(2, report["fields"][3]["missing"])
        self.assertEqual(2, report["rows"][0]["number"])
        self.assertNotIn("OTHER_SHEET_SECRET", str(report))
        self.assertIn("2 rows differ", " ".join(report["notes"]))

    def test_invalid_empty_and_missing_sheet(self):
        for content, name in [(b"invalid", "bad.xlsx"), (workbook_bytes(), "bad.xls"),
                              (workbook_bytes("Wrong sheet"), "wrong.xlsx"),
                              (workbook_bytes(count=0), "empty.xlsx")]:
            with self.subTest(name=name), self.assertRaises(VolunteerWorkbookError):
                examine_workbook(content, name)


class VolunteerPageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.app.test_client()
        self.url = f"/events/{self.fixture.event_a}/volunteers"

    def upload(self, content=None):
        return self.client.post(self.url + "/upload", data={
            "workbook": (io.BytesIO(content if content is not None else workbook_bytes(count=26)), "roster.xlsx")
        }, follow_redirects=True)

    def test_upload_search_pagination_isolation_and_rejected_replacement(self):
        self.assertIn(b"Upload your volunteer list", self.client.get(self.url).data)
        response = self.upload()
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn(b"26 matching rows", response.data)
        self.assertNotIn(b"Volunteer 25</td>", response.data)
        self.assertIn(b"Volunteer 25</td>", self.client.get(self.url + "?page=2").data)
        self.assertIn(b"1 matching rows", self.client.get(self.url + "?q=Volunteer+25").data)
        self.assertIn(b"Upload your volunteer list", self.client.get(f"/events/{self.fixture.event_b}/volunteers").data)
        self.assertIn(b"26 matching rows", self.upload(b"bad workbook").data)
        self.assertEqual(404, self.client.get("/events/999999/volunteers").status_code)
        with self.app.app_context():
            self.assertIsNotNone(load_snapshot(self.fixture.event_a))

    def test_auth_csrf_access_and_html_escaping(self):
        self.app.config.update(AUTHENTICATION_DISABLED=False)
        self.assertEqual(302, self.client.get(self.url).status_code)
        self.app.config.update(AUTHENTICATION_DISABLED=True, WTF_CSRF_ENABLED=True)
        self.assertEqual(400, self.client.post(self.url + "/upload").status_code)
        with patch("app.volunteers.can_view_imports", return_value=False):
            self.assertEqual(403, self.client.get(self.url).status_code)
        self.app.config.update(WTF_CSRF_ENABLED=False)
        workbook = Workbook()
        workbook.active.title = "Volunteers Database"
        workbook.active.append(["Name"])
        workbook.active.append(['<script>alert("x")</script>'])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        response = self.upload(output.getvalue())
        self.assertIn(b"&lt;script&gt;", response.data)
        self.assertNotIn(b'<script>alert("x")', response.data)

    def test_combined_filters_search_and_pagination(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Volunteers Database"
        sheet.append(["Complete Name", "Cluster", "Committee", "Role\n(Core, FTV, PTV)", "Shirt Size"])
        for index in range(26):
            sheet.append([f"Match {index}", "Admin Cluster", "Systems", "CORE", "M"])
        sheet.append(["Different role", "Admin Cluster", "Systems", "FTV", "M"])
        sheet.append(["Different committee", "Admin Cluster", "Finance", "CORE", "M"])
        sheet.append(["Different size", "Admin Cluster", "Systems", "CORE", "L"])
        sheet.append(["Different cluster", "Programs Cluster", "Systems", "CORE", "M"])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        self.upload(output.getvalue())
        params = dict(cluster="Admin Cluster", committee="Systems", role="CORE", shirt_size="M")
        response = self.client.get(self.url, query_string=params)
        self.assertEqual(200, response.status_code)
        self.assertIn(b"26 matching rows", response.data)
        self.assertIn(b'role=CORE', response.data)
        self.assertIn(b'committee=Systems', response.data)
        self.assertIn(b'shirt_size=M', response.data)
        self.assertIn(b'cluster=Admin+Cluster', response.data)
        self.assertIn(b'value="CORE" selected', response.data)
        second = self.client.get(self.url, query_string=dict(params, page=2))
        self.assertIn(b'Match 25</td>', second.data)
        self.assertNotIn(b'Match 0</td>', second.data)
        searched = self.client.get(self.url, query_string=dict(params, q="Match 25"))
        self.assertIn(b'1 matching rows', searched.data)
        empty = self.client.get(self.url, query_string=dict(params, q="Different"))
        self.assertIn(b'No volunteer rows match your search.', empty.data)
        invalid = self.client.get(self.url, query_string=dict(params, role="Unknown"))
        self.assertIn(b'0 matching rows', invalid.data)
        self.assertIn(b'30 matching rows', self.client.get(self.url).data)

    def test_sorting_names_numbers_and_blank_values_before_pagination(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Volunteers Database"
        sheet.append(["Complete Name", "First name", "Last name", "Cluster", "Members"])
        sheet.append(["Zed Zulu", "Zed", "Zulu", "Admin", 10])
        sheet.append(["Ben Alba", "Ben", "Alba", "Admin", 2])
        sheet.append(["Ana Alba", "Ana", "Alba", "Admin", 1])
        sheet.append(["Unknown", "Unknown", None, "Admin", None])
        for index in range(24):
            sheet.append([f"Other {index}", f"Other {index:02}", "Middle", "Other", 5])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        self.upload(output.getvalue())

        def context(params=None):
            captured = []
            def receive(sender, template, context, **extra):
                captured.append(context)
            with template_rendered.connected_to(receive, self.app):
                response = self.client.get(self.url, query_string=params or {})
            self.assertEqual(200, response.status_code)
            return response, captured[-1]

        response, result = context()
        self.assertEqual(["Ana", "Ben"], [r['cells'][1] for r in result['rows'][:2]])
        self.assertEqual([2, 1], result['columns']['primary'][:2])
        self.assertNotIn(0, result['columns']['secondary'])
        self.assertNotIn(b'>Row</th>', response.data)
        self.assertNotIn(b'Sort Complete Name', response.data)
        self.assertIn(b'aria-sort="ascending"', response.data)
        _, last = context(dict(page=2))
        self.assertEqual(['Zulu', ''], [r['cells'][2] for r in last['rows'][-2:]])
        response, result = context(dict(sort=2, direction='desc', cluster='Admin'))
        self.assertEqual(['Zulu', 'Alba', 'Alba', ''], [r['cells'][2] for r in result['rows']])
        self.assertIn(b'cluster=Admin', response.data)
        self.assertIn(b'name="sort" value="2"', response.data)
        _, result = context(dict(sort=4, cluster='Admin'))
        self.assertEqual(['1', '2', '10', ''], [r['cells'][4] for r in result['rows']])
        _, result = context(dict(sort=-1, direction='invalid'))
        self.assertEqual(2, result['sort'])
        self.assertEqual('asc', result['direction'])
