import csv
import io
import json
import unittest
from flask import g

from app.bus_embarkation_import import (
    BusEmbarkationError, HEADERS, import_bus_embarkations, parse_bus_csv,
)
from app.db import get_db
from app.models import hash_password
from tests import test_phase1 as fixtures


def export(*rows):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=HEADERS)
    writer.writeheader()
    for changes in rows:
        row = dict.fromkeys(HEADERS, "")
        row.update({"Id": "880", "Event Slug": "event-1", "Event Name": "Event One",
                    "Embarkation Date": "2025-12-05", "Bus Name": "Bus 1",
                    "Registration Code": "R-1", "Ticket Code": "T-MAIN",
                    "Ticket Status": "Assigned", "First Name": "Test", "Last Name": "Registrant",
                    "Check-in Datetime": "December 05, 2025 5:01 AM"})
        row.update(changes)
        writer.writerow(row)
    return output.getvalue().encode("utf-8-sig")


class BusEmbarkationImportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.event = self.fixture.event_a
        self.batch = self.fixture._process(self.event)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.db = get_db()
        self.user = self.db.execute(
            "INSERT INTO users (username, password_hash, role, status, approved_at) "
            "VALUES ('bus-operator', 'unused', 'user', 'approved', CURRENT_TIMESTAMP)"
        ).lastrowid
        self.db.commit()

    def run_import(self, *rows):
        return import_bus_embarkations(self.db, self.event, export(*rows), "bus.csv", self.user)

    def test_import_repeat_update_and_persist_across_registration_imports(self):
        _, report = self.run_import({})
        self.assertEqual(1, report["counts"]["imported"])
        self.db.commit()
        saved = self.db.execute("SELECT * FROM bus_embarkations").fetchone()
        self.assertEqual("2025-12-04 21:01:00", saved["checked_in_at"])
        self.assertEqual("Bus 1", saved["bus_name"])
        self.assertEqual(1, self.run_import({})[1]["counts"]["unchanged"])
        self.assertEqual(1, self.run_import({"Bus Name": "Bus 2", "Check-in Datetime": ""})[1]["counts"]["updated"])
        self.db.commit()
        self.assertEqual(1, self.db.execute("SELECT COUNT(*) n FROM bus_embarkations").fetchone()["n"])
        self.assertIsNone(self.db.execute("SELECT checked_in_at FROM bus_embarkations").fetchone()["checked_in_at"])
        self.fixture._process(self.event)
        self.assertEqual(saved["attestation_participant_id"], self.db.execute(
            "SELECT attestation_participant_id FROM bus_embarkations"
        ).fetchone()["attestation_participant_id"])

    def test_invalid_ambiguous_unmatched_and_duplicate_rows_are_reported(self):
        _, report = self.run_import(
            {"Id": "1", "Registration Code": "R-1", "Ticket Code": "T-LOCAL"},
            {"Id": "2", "Registration Code": "unknown", "Ticket Code": "unknown"},
            {"Id": "3", "Embarkation Date": "bad"},
            {"Id": "4", "Check-in Datetime": "bad"},
            {"Id": "5"}, {"Id": "5"},
        )
        self.assertEqual(6, report["counts"]["skipped"])
        self.assertIn("Ambiguous", report["rows"][0]["reason"])
        self.assertEqual(0, self.db.execute("SELECT COUNT(*) n FROM bus_embarkations").fetchone()["n"])

    def test_wrong_event_and_no_active_batch_rejected_without_upload_history(self):
        with self.assertRaises(BusEmbarkationError):
            self.run_import({"Event Slug": "another-event"})
        with self.assertRaises(BusEmbarkationError):
            import_bus_embarkations(self.db, self.fixture.event_b, export({}), "bus.csv", self.user)
        self.assertEqual(0, self.db.execute("SELECT COUNT(*) n FROM bus_embarkation_imports").fetchone()["n"])

    def test_parser_rejects_bad_headers_encoding_shape_and_size(self):
        for content in (b"", b"Id,Bus Name\n1,Bus 1", b"\xff", b"x" * (5 * 1024 * 1024 + 1),
                        export({}) + b"extra,column\n"):
            with self.subTest(content=content[:30]), self.assertRaises(BusEmbarkationError):
                parse_bus_csv(content)

    def test_caller_rollback_removes_records_and_report(self):
        self.run_import({})
        self.db.rollback()
        self.assertEqual(0, self.db.execute("SELECT COUNT(*) n FROM bus_embarkations").fetchone()["n"])
        self.assertEqual(0, self.db.execute("SELECT COUNT(*) n FROM bus_embarkation_imports").fetchone()["n"])

    def test_upload_page_report_history_and_permission(self):
        self.app.config["AUTHENTICATION_DISABLED"] = False
        self.db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password("BusPassword123!"), self.user))
        self.db.commit()
        client = self.app.test_client()
        client.post("/login", data={"username": "bus-operator", "password": "BusPassword123!"})
        url = f"/events/{self.event}/imports"
        g.pop("_login_user", None)
        self.assertIn(b"Import Bus Embarkation", client.get(url).data)
        response = client.post(url + "/bus-embarkation", data={"bus_file": (io.BytesIO(export({})), "bus.csv")})
        self.assertEqual(302, response.status_code)
        self.assertIn("bus_import=", response.location)
        page = client.get(response.location)
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Bus embarkation import results", page.data)
        self.assertIn(b"Bus 1", page.data)
        self.assertIn(b"Recent bus embarkation uploads", page.data)
        self.db.execute("UPDATE users SET role = 'registration' WHERE id = ?", (self.user,))
        self.db.commit()
        self.db.session.expire_all()
        g.pop("_login_user", None)
        self.assertEqual(403, client.post(url + "/bus-embarkation").status_code)
        report = json.loads(self.db.execute("SELECT report_json FROM bus_embarkation_imports").fetchone()["report_json"])
        self.assertEqual(1, report["counts"]["imported"])
