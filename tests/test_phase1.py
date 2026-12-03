import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, event as sqlalchemy_event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import create_app
from app.aggregation import (
    active_batch,
    curated_registrant_detail,
    curation_quality,
    data_quality,
    dashboard_satellite_metrics,
    event_dashboard_metrics,
    event_summaries,
    overview_metrics,
    overview_registrants,
    participant_profile_metrics,
    registration_axis_ticks,
    registration_progress,
    satellite_curation_detail,
    satellite_metrics,
    satellite_registrants,
)
from app.satellite_analytics import HUB_CHART_COLORS, canonical_satellite_metrics
from app.classifier import classify_affiliation
from app.curation import (
    normalize_birth_month,
    normalize_birth_year,
    normalize_last_name,
    normalize_satellite_name,
    rebuild_batch_curation,
)
from app.db import DatabaseConfigurationError, get_db, get_engine
from app.import_history import import_history
from app.importer import process_batch, store_validation, validate_batch, validate_file
from app.normalization import (
    calculate_age_at_event,
    get_age_bucket,
    normalize_gender,
    normalize_life_stage,
    normalize_registration_type,
)
from app.models import Base
from app.registrant_satellite_assignments import set_manual_satellite_assignment
from app.satellite_datasets import satellite_dataset_options
from app.satellite_target_categories import (
    ensure_event_satellite_target_categories,
    satellite_target_groups,
)
from scripts.migrate_sqlite_to_mysql import MigrationError, migrate


ROOT = Path(__file__).resolve().parents[1]


def enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    dbapi_connection.execute("PRAGMA foreign_keys = ON")


def create_test_schema(app, reset=False):
    with app.app_context():
        engine = get_engine()
        if engine.dialect.name == "sqlite":
            sqlalchemy_event.listen(engine, "connect", enable_sqlite_foreign_keys)
        if reset:
            Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
TICKET_FIELDS = [
    "Id", "Slug", "Event Name", "Ticket Code", "Control Number", "Ticket Status",
    "Payment Status", "Buyer Reference Number", "Check-in Date Time",
]
BUYER_FIELDS = [
    "Id", "Slug", "Event Name", "Buyer Reference Number", "Payment Status",
    "Buyer Name", "Payment Method", "Quantity", "Gross Amount", "Amount Paid",
    "Created At", "Validated At", "Validated By", "Failed At", "Failed By",
]
REGISTRANT_FIELDS = [
    "ID", "Event Name", "Event Slug", "Registration Code", "Ticket Code", "Ticket Status",
    "Ticket Name", "First Name", "Last Name", "Email Address", "Mobile Number", "Are You Attending Ccf",
    "Gender", "Life Stage", "Date of Birth", "Birth Month", "Birth Year",
    "Are You From A Local Or International Satellite", "Which Local Satellite",
    "Which International Satellite", "Upload Your Accomplished Attestation Form Here",
    "Occupation", "Home Area", "Are You Part Of A Discipleship Group",
    "Are You Leading A Discipleship Group",
]
REGISTRANT_B1G_FIELDS = [
    "ID", "Event Name", "Event Slug", "Registration Code", "Ticket Code", "Ticket Status",
    "First Name", "Last Name", "Email Address", "Mobile Number", "Gender", "Birth Month",
    "Birth Year", "B1g Satellite Hub", "B1g Satellite", "Specify B1g Satellite",
]
REGISTRANT_REGIONAL_B1G_FIELDS = [
    "ID", "Event Name", "Event Slug", "Registration Code", "Ticket Code", "Ticket Status",
    "First Name", "Last Name", "Email Address", "Mobile Number", "Gender", "Birth Month",
    "Birth Year", "Bg Satellite Hub", "B1g Fridays Attendee",
    "Luzon North Central Hub", "Luzon Central Hub", "Luzon North East Hub",
    "Luzon North West Hub", "Luzon South Hub", "Mindanao South Hub",
    "Mindanao North Hub", "Visayas Hub", "Specify Icp Hub",
]
REGISTRANT_EXPANDED_REGIONAL_B1G_FIELDS = [
    *(
        "Icp Hub" if field == "Specify Icp Hub" else field
        for field in REGISTRANT_REGIONAL_B1G_FIELDS
    ),
    "Metro East Hub", "Metro West Hub", "Metro South Hub", "Main Hub",
]


def write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class HeaderDesignContractTests(unittest.TestCase):
    def test_authenticated_pages_use_shared_application_and_panel_headers(self):
        template_names = (
            "admin_table.html",
            "data_quality.html",
            "error.html",
            "event_new.html",
            "events.html",
            "imports.html",
            "overview.html",
            "registrations.html",
            "satellite_registrants.html",
            "satellites.html",
            "users.html",
        )
        for template_name in template_names:
            template = (ROOT / "app" / "templates" / template_name).read_text()
            with self.subTest(template=template_name):
                self.assertIn("block application_header_page", template)
                self.assertIn("block page_header", template)
                self.assertTrue(
                    "admin-table-heading" in template
                    or "render_panel_header" in template
                )
                self.assertNotIn("render_page_header(", template)

        styles = (ROOT / "app" / "static" / "app.css").read_text()
        for selector in (
            ".application-header-page",
            ".admin-table-panel",
            ".admin-table-heading",
            ".admin-breadcrumb",
        ):
            self.assertIn(selector, styles)


class ClassifierTests(unittest.TestCase):
    def test_approved_precedence_and_categories(self):
        cases = [
            ({"Are You Attending Ccf": "Yes", "Are You From A Local Or International Satellite": "Local Satellite", "Which Local Satellite": "CCF Main"}, "CCF Main", "CCF Main"),
            ({"Are You Attending Ccf": "Yes", "Are You From A Local Or International Satellite": "Local Satellite", "Which Local Satellite": "Eastwood"}, "Local Satellite", "Eastwood"),
            ({"Are You Attending Ccf": "Yes", "Are You From A Local Or International Satellite": "International Satellite", "Which International Satellite": "Singapore"}, "International Satellite", "Singapore"),
            ({"Are You Attending Ccf": "No"}, "Non-CCF", None),
            ({"Are You Attending Ccf": ""}, "Unknown", None),
        ]
        for row, category, satellite in cases:
            with self.subTest(category=category):
                result = classify_affiliation(row)
                self.assertEqual(category, result.affiliation)
                self.assertEqual(satellite, result.satellite_name)

    def test_non_ccf_precedence_flags_satellite_contradiction(self):
        result = classify_affiliation({
            "Are You Attending Ccf": "No",
            "Are You From A Local Or International Satellite": "Local Satellite",
            "Which Local Satellite": "CCF Main",
        })
        self.assertEqual("Non-CCF", result.affiliation)
        self.assertTrue(result.contradictory)

    def test_b1g_affiliation_schema_uses_approved_precedence(self):
        cases = [
            ({"B1g Satellite Hub": "CCF Center", "B1g Satellite": "B1G Main"}, "CCF Main", "B1G Main"),
            ({"B1g Satellite Hub": "Metro East", "B1g Satellite": "B1G Antipolo"}, "Local Satellite", "B1G Antipolo"),
            ({"B1g Satellite Hub": "Others", "B1g Satellite": "Others", "Specify B1g Satellite": "B1G Naga"}, "Local Satellite", "B1G Naga"),
            ({"B1g Satellite Hub": "ICP", "B1g Satellite": "Others", "Specify B1g Satellite": "B1G Singapore"}, "International Satellite", "B1G Singapore"),
            ({"B1g Satellite Hub": "", "B1g Satellite": ""}, "Unknown", None),
        ]
        for row, category, satellite in cases:
            with self.subTest(category=category, satellite=satellite):
                result = classify_affiliation(row)
                self.assertEqual(category, result.affiliation)
                self.assertEqual(satellite, result.satellite_name)


class DashboardNormalizationTests(unittest.TestCase):
    def test_registration_axis_has_zero_and_readable_whole_number_steps(self):
        self.assertEqual([0, 5, 10, 15, 20, 25, 30],
                         [tick["value"] for tick in registration_axis_ticks(30)[1]])
        self.assertEqual([0, 1], [tick["value"] for tick in registration_axis_ticks(1)[1]])
        self.assertEqual([0, 5, 10, 15, 20],
                         [tick["value"] for tick in registration_axis_ticks(17)[1]])

    def test_registration_progress_contract(self):
        configured = registration_progress(525, 700)
        self.assertEqual(75, configured["progress_percentage"])
        self.assertEqual(175, configured["remaining_slots"])
        self.assertTrue(configured["target_configured"])
        zero = registration_progress(0, 700)
        self.assertEqual(0, zero["progress_percentage"])
        self.assertEqual(700, zero["remaining_slots"])
        for target in (None, 0):
            result = registration_progress(525, target)
            self.assertIsNone(result["progress_percentage"])
            self.assertIsNone(result["remaining_slots"])
            self.assertFalse(result["target_configured"])
        exceeded = registration_progress(8, 5)
        self.assertEqual(160, exceeded["progress_percentage"])
        self.assertEqual(0, exceeded["remaining_slots"])
        self.assertTrue(exceeded["target_exceeded"])

    def test_gender_normalization_contract(self):
        for value in ("Male", " male ", "MALE", "m"):
            self.assertEqual("male", normalize_gender(value))
        for value in ("Female", " female ", "FEMALE", "f"):
            self.assertEqual("female", normalize_gender(value))
        for value in (None, "", "  ", "unexpected", "Prefer not to say"):
            self.assertEqual("unknown", normalize_gender(value))

    def test_life_stage_normalization_contract(self):
        for value in ("Single", " single ", "SINGLE"):
            self.assertEqual("single", normalize_life_stage(value))
        for value in ("Single Parent", "single-parent", " solo  parent "):
            self.assertEqual("single-parent", normalize_life_stage(value))
        self.assertEqual("married", normalize_life_stage(" MARRIED "))
        for value in (None, "", "Separated", "Widow/Widower"):
            self.assertEqual("unknown", normalize_life_stage(value))

    def test_registration_type_uses_explicit_volunteer_labels(self):
        self.assertEqual("volunteer", normalize_registration_type("Event Volunteer", "Event"))
        self.assertEqual("volunteer", normalize_registration_type("Main", "Event (Volunteers)"))
        self.assertEqual("participant", normalize_registration_type("Main", "Event (Participants)"))
        self.assertEqual("participant", normalize_registration_type("", "Event"))

    def test_age_at_event_honors_birthday_and_bucket_boundaries(self):
        self.assertEqual(25, calculate_age_at_event("2000-09-13", "2026-09-12"))
        self.assertEqual(26, calculate_age_at_event("2000-09-12", "2026-09-12"))
        self.assertEqual(25, calculate_age_at_event(None, "2026-09-12", "October", "2000"))
        for age, bucket in (
            (19, "Below 20"), (20, "20–25"), (25, "20–25"),
            (26, "26–30"), (30, "26–30"), (31, "31–35"),
            (35, "31–35"), (36, "36–40"), (40, "36–40"),
            (41, "41+"),
        ):
            self.assertEqual(bucket, get_age_bucket(age))
        for age in (None, -1, 121, "invalid"):
            self.assertEqual("Unknown", get_age_bucket(age))
        self.assertIsNone(calculate_age_at_event(None, None, "January", "2000"))
        self.assertIsNone(calculate_age_at_event("not-a-date", "2026-09-12"))
        self.assertIsNone(calculate_age_at_event(None, "2026-09-12", "Month 13", "2000"))


class CurationNormalizationTests(unittest.TestCase):
    def test_identity_fields_normalize_conservatively(self):
        for value in ("  DE LA CRUZ ", "De La Cruz", "de   la cruz"):
            self.assertEqual("de la cruz", normalize_last_name(value))
        for value in ("January", "JAN", "Jan", "1", "01"):
            self.assertEqual("01", normalize_birth_month(value))
        self.assertEqual("12", normalize_birth_month("December"))
        for value in (None, "", "13", "not a month"):
            self.assertIsNone(normalize_birth_month(value))
        self.assertEqual("1995", normalize_birth_year(" 1995 "))
        for value in (None, "95", "unknown", "1899"):
            self.assertIsNone(normalize_birth_year(value))

    def test_satellite_aliases_normalize_without_merging_b1g_names(self):
        aliases = ("CCF Eastwood", "Eastwood", "CCF EASTWOOD", "CCF EastWood")
        self.assertEqual(
            {"ccf eastwood"},
            {normalize_satellite_name(value, "Local Satellite")["key"] for value in aliases},
        )
        self.assertEqual(
            "b1g eastwood",
            normalize_satellite_name("B1G Eastwood", "Local Satellite")["key"],
        )
        self.assertIsNone(normalize_satellite_name("", "Local Satellite"))

class EventIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = str(root / "test.sqlite3")
        self.staging_dir = str(root / "staging")
        mysql_test_url = os.environ.get("MYSQL_TEST_DATABASE_URL")
        if mysql_test_url and "test" not in (make_url(mysql_test_url).database or "").casefold():
            self.fail("MYSQL_TEST_DATABASE_URL must name a dedicated database containing 'test'.")
        self.database_url = mysql_test_url or "sqlite+pysqlite:///{}".format(self.database)
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test",
            "DATABASE_URL": self.database_url,
            "STAGING_DIR": self.staging_dir,
            "AUTHENTICATION_DISABLED": True,
            "WTF_CSRF_ENABLED": False,
        })
        create_test_schema(self.app, reset=bool(mysql_test_url))
        self.paths = {
            "tickets": root / "anything-a.csv",
            "buyers": root / "anything-b.csv",
            "registrants": root / "anything-c.csv",
        }
        self._write_fixture()
        with self.app.app_context():
            self.event_a = get_db().execute("INSERT INTO events (name) VALUES ('Event A')").lastrowid
            self.event_b = get_db().execute("INSERT INTO events (name) VALUES ('Event B')").lastrowid
            get_db().commit()

    def tearDown(self):
        self.temp.cleanup()

    def _write_fixture(self, registrant_limit=None, volunteer_identifier=None):
        buyer = lambda identifier, reference, method="Debit or Credit Card": {
            "Id": identifier, "Slug": "event-1", "Event Name": "Event One",
            "Buyer Reference Number": reference, "Payment Status": "Payment Validated",
            "Payment Method": method, "Quantity": "1", "Gross Amount": "100", "Amount Paid": "100",
        }
        ticket = lambda identifier, code, buyer_ref, checked="": {
            "Id": identifier, "Slug": "event-1", "Event Name": "Event One", "Ticket Code": code,
            "Control Number": identifier, "Ticket Status": "Assigned", "Payment Status": "Payment Validated",
            "Buyer Reference Number": buyer_ref, "Check-in Date Time": checked,
        }
        registrant = lambda identifier, code, attending, scope="", local="", international="", gender="", life_stage="Single", birth_date="", birth_month="", birth_year="", attestation="", occupation="", home_area="", dgroup_member="", dgroup_leader="": {
            "ID": identifier, "Event Name": "Event One", "Event Slug": "event-1",
            "Registration Code": "R-{}".format(identifier), "Ticket Code": code, "Ticket Status": "Assigned",
            "Ticket Name": "Event Volunteer" if identifier == volunteer_identifier else "Event Participant",
            "First Name": "Test", "Last Name": "Registrant", "Email Address": "test{}@example.com".format(identifier),
            "Mobile Number": "0900", "Are You Attending Ccf": attending,
            "Gender": gender, "Life Stage": life_stage, "Date of Birth": birth_date,
            "Birth Month": birth_month, "Birth Year": birth_year,
            "Are You From A Local Or International Satellite": scope,
            "Which Local Satellite": local, "Which International Satellite": international,
            "Upload Your Accomplished Attestation Form Here": attestation,
            "Occupation": occupation, "Home Area": home_area,
            "Are You Part Of A Discipleship Group": dgroup_member,
            "Are You Leading A Discipleship Group": dgroup_leader,
        }
        write_csv(self.paths["buyers"], BUYER_FIELDS, [buyer("1", "B-1"), buyer("2", "B-ORPHAN")])
        write_csv(self.paths["tickets"], TICKET_FIELDS, [
            ticket("1", "T-MAIN", "B-1", "2025-09-05 08:00:00"),
            ticket("2", "T-LOCAL", "B-1", "2025-09-05 08:01:00"),
            ticket("3", "T-INTL", "B-1", "2025-09-05 08:02:00"),
            ticket("4", "T-NON", "B-1", "2025-09-05 08:03:00"),
            ticket("5", "T-UNKNOWN", "B-1"),
            ticket("6", "T-NOREG", "B-1"),
        ])
        rows = [
            registrant("1", "T-MAIN", "Yes", "Local Satellite", "CCF Main", gender="Male", birth_month="January", birth_year="2000", attestation="https://files.example.com/attestation-1.pdf", occupation="IT/Technology Related", home_area="Quezon City", dgroup_member="Yes", dgroup_leader="Yes"),
            registrant("2", "T-LOCAL", "Yes", "Local Satellite", "Eastwood", gender="Female", birth_month="October", birth_year="1990", occupation="Accounting/Finance Related", home_area="Pasig", dgroup_member="Yes", dgroup_leader="No"),
            registrant("3", "T-INTL", "Yes", "International Satellite", international="Singapore", gender="Prefer not to say", birth_month="June", birth_year="1980", occupation="IT / Technology Related", home_area="Manila", dgroup_member="No", dgroup_leader="No"),
            registrant("4", "T-NON", "No", "Local Satellite", "CCF Main", gender="Nonbinary", birth_month="May", birth_year="1970", occupation="Others", home_area="Others"),
            registrant("5", "T-UNKNOWN", "", attestation="javascript:alert(1)"),
        ]
        write_csv(self.paths["registrants"], REGISTRANT_FIELDS, rows[:registrant_limit])

    def _process(self, event_id):
        staged = {key: (str(path), path.name) for key, path in self.paths.items()}
        validation = validate_batch(staged)
        self.assertTrue(validation.valid)
        with self.app.app_context():
            batch_id = store_validation(get_db(), validation, event_id)
            process_batch(get_db(), batch_id)
        return batch_id

    def _satellite_id(self, event_id, normalized_name):
        with self.app.app_context():
            batch = active_batch(get_db(), event_id)
            row = get_db().execute(
                """
                SELECT id FROM satellites
                WHERE event_id = ? AND batch_id = ? AND normalized_name = ?
                """,
                (event_id, batch["id"], normalized_name),
            ).fetchone()
            self.assertIsNotNone(row, normalized_name)
            return row["id"]

    def _add_satellite_ranking_fixture(self, batch_id):
        """Add aggregate-only rows that exercise ranking pagination and sorting."""
        rows = []
        sequence = 100

        def add(name, count, checked):
            nonlocal sequence
            for index in range(count):
                sequence += 1
                rows.append((
                    batch_id,
                    "extra-{}".format(sequence),
                    "event-1",
                    "R-EXTRA-{}".format(sequence),
                    "T-EXTRA-{}".format(sequence),
                    "Assigned",
                    "Local Satellite",
                    name,
                    1,
                    1 if index < checked else 0,
                ))

        add("Alpha Hub", 3, 3)
        add("Beta Hub", 2, 0)
        for number in range(1, 13):
            add("Site {:02d}".format(number), 1, number % 2)

        with self.app.app_context():
            get_db().executemany(
                """
                INSERT INTO registrants (
                    batch_id, source_id, event_slug, registration_code,
                    ticket_code, ticket_status, affiliation, satellite_name,
                    ticket_matched, checked_in
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            rebuild_batch_curation(get_db(), batch_id)
            get_db().commit()

    def _add_quality_fixture(self, batch_id):
        rows = []
        entities = ("registrants", "tickets", "buyers", "batch")
        for number in range(1, 13):
            rows.append((
                batch_id,
                "error" if number % 2 == 0 else "warning",
                "custom_{:02d}".format(number),
                entities[(number - 1) % len(entities)],
                1000 + number,
                "DQ-{:02d}".format(number),
                "Synthetic issue message {:02d}.".format(number),
            ))
        for number in range(7):
            rows.append((
                batch_id,
                "error",
                "custom_samples",
                "buyers",
                2000 + number,
                "SAMPLE-{:02d}".format(number),
                "Repeated sample group.",
            ))
        with self.app.app_context():
            get_db().executemany(
                """
                INSERT INTO validation_issues (
                    batch_id, severity, category, entity_type,
                    source_row, source_identifier, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            get_db().commit()

    def test_event_creation_and_multiple_events(self):
        client = self.app.test_client()
        response = client.post("/events", data={"name": "Welcome Retreat 2026"})
        self.assertEqual(302, response.status_code)
        with self.app.app_context():
            names = [row["name"] for row in get_db().execute("SELECT name FROM events ORDER BY id")]
        self.assertEqual(["Event A", "Event B", "Welcome Retreat 2026"], names)
        self.assertIn("/events/", response.headers["Location"])

    def test_all_three_uploads_remain_required(self):
        client = self.app.test_client()
        response = client.post("/events/{}/imports/validate".format(self.event_a), data={})
        self.assertEqual(302, response.status_code)
        with self.app.app_context():
            count = get_db().execute("SELECT COUNT(*) FROM import_batches").fetchone()[0]
        self.assertEqual(0, count)

    def test_event_dashboards_are_isolated(self):
        batch_a = self._process(self.event_a)
        self._write_fixture(registrant_limit=2)
        batch_b = self._process(self.event_b)
        with self.app.app_context():
            self.assertEqual(batch_a, active_batch(get_db(), self.event_a)["id"])
            self.assertEqual(batch_b, active_batch(get_db(), self.event_b)["id"])
            self.assertEqual(5, overview_metrics(get_db(), batch_a)["total_registrants"])
            self.assertEqual(2, overview_metrics(get_db(), batch_b)["total_registrants"])
            summaries = {item["event"]["id"]: item for item in event_summaries(get_db())}
            self.assertEqual(5, summaries[self.event_a]["metrics"]["total_registrants"])
            self.assertEqual(2, summaries[self.event_b]["metrics"]["total_registrants"])

    def test_weekly_registration_trend_uses_source_dates_and_fills_empty_weeks(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            rows = db.execute(
                "SELECT id, source_data_json FROM registrants WHERE batch_id = ? ORDER BY id",
                (batch_id,),
            ).fetchall()
            dates = ("August 08, 2025 8:08 AM", "2025-08-09T09:00:00", "August 25, 2025 1:00 PM")
            for row, created_at in zip(rows, dates):
                source = json.loads(row["source_data_json"])
                source["Created At"] = created_at
                db.execute(
                    "UPDATE registrants SET source_data_json = ? WHERE id = ?",
                    (json.dumps(source), row["id"]),
                )
            db.commit()
            trend = event_dashboard_metrics(db, self.event_a)["registration_trend"]
            self.assertEqual(["2025-08-04", "2025-08-11", "2025-08-18", "2025-08-25"],
                             [point["start"] for point in trend["series"]["weekly"]["points"]])
            self.assertEqual([2, 0, 0, 1], [point["count"] for point in trend["series"]["weekly"]["points"]])
            self.assertEqual([1, 1, 0], [point["count"] for point in trend["series"]["daily"]["points"][:3]])
            self.assertEqual([3], [point["count"] for point in trend["series"]["monthly"]["points"]])
            self.assertEqual(2, trend["undated_total"])
            self.assertEqual(0, trend["series"]["daily"]["ticks"][0]["value"])
            self.assertEqual(200, trend["series"]["daily"]["ticks"][0]["y"])
            self.assertEqual(56, trend["series"]["daily"]["points"][0]["x"])
            self.assertEqual(982, trend["series"]["daily"]["points"][-1]["x"])

        page = self.app.test_client().get("/events/{}".format(self.event_a))
        self.assertIn(b"Registrations per day", page.data)
        self.assertIn(b'data-trend-period="daily" aria-pressed="true"', page.data)
        self.assertIn(b'data-trend-period="daily"', page.data)
        self.assertIn(b'data-trend-period="monthly"', page.data)
        self.assertIn(b'data-date="2025-08-25" data-count="1"', page.data)
        self.assertIn(b'data-trend-grid', page.data)
        self.assertIn(b'data-trend-line', page.data)

    def test_target_reconciliation_includes_participants_without_assignments(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.execute(
                "DELETE FROM curated_registrant_satellites WHERE batch_id = ?",
                (batch_id,),
            )
            db.commit()
            dashboard = event_dashboard_metrics(db, self.event_a)
            coverage = dashboard["satellite_target_reconciliation"]
            self.assertGreater(dashboard["overview"]["participants"], 0)
            self.assertEqual(dashboard["overview"]["participants"], coverage["unassigned_participants"])
            self.assertEqual(0, coverage["group_actual_total"])
            self.assertEqual(0, coverage["additional_group_counts"])
            self.assertEqual(coverage["unique_participants"], coverage["unassigned_participants"])
        page = self.app.test_client().get("/events/{}".format(self.event_a))
        self.assertNotIn(b"participants without a reporting group", page.data)

    def test_satellite_search_finds_registrant_without_any_satellite(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            person_id = db.execute(
                """SELECT source.curated_registrant_id FROM curated_registrant_sources source
                JOIN registrants raw ON raw.id = source.registrant_id
                WHERE source.batch_id = ? AND raw.registration_code = 'R-2'""",
                (batch_id,),
            ).fetchone()[0]
            db.execute("DELETE FROM curated_registrant_satellites WHERE curated_registrant_id = ?", (person_id,))
            db.execute(
                """UPDATE registrants SET first_name = 'Vergel Jairus', last_name = 'Emas',
                b1g_satellite_hub_raw = 'ICP', satellite_name = NULL
                WHERE batch_id = ? AND registration_code = 'R-2'""", (batch_id,),
            )
            db.commit()
            for query in ('Vergel', 'Vergel Jairus Emas', 'R-2', 'ICP'):
                metrics = canonical_satellite_metrics(db, batch_id, query=query)
                self.assertEqual(1, metrics['unassigned_registrant_count'])
                self.assertGreaterEqual(metrics['needs_mapping'], 1)
                self.assertEqual(['ICP'], metrics['unassigned_registrants'][0]['submitted_hubs'])
            self.assertEqual(0, canonical_satellite_metrics(db, batch_id, query='Vergel', link_status='linked')['needs_mapping'])
            self.assertEqual(0, canonical_satellite_metrics(db, batch_id, query='Nobody matches')['unassigned_registrant_count'])
        client = self.app.test_client()
        for status in ('all', 'needs_mapping'):
            page = client.get('/events/{}/satellites'.format(self.event_a), query_string={'q': 'Vergel', 'link_status': status})
            self.assertEqual(200, page.status_code)
            self.assertIn(b'Vergel Jairus', page.data)
            self.assertIn(b'Emas', page.data)
            self.assertIn(b'ICP', page.data)
            self.assertIn(b'Unassigned', page.data)
        other = client.get('/events/{}/satellites'.format(self.event_b), query_string={'q': 'Vergel'})
        self.assertNotIn(b'Vergel Jairus Emas', other.data)

        # A manual assignment must work even with no imported association.
        with self.app.app_context():
            db = get_db()
            group_id = db.execute(
                "INSERT INTO hub_groups (code, name, sort_order) "
                "VALUES ('within_metro_manila', 'Within Metro Manila', 1)"
            ).lastrowid
            hub_id = db.execute(
                "INSERT INTO satellite_hubs (hub_group_id, name, normalized_name, is_main) "
                "VALUES (?, 'Override Hub', 'override hub', 1)", (group_id,),
            ).lastrowid
            directory_id = db.execute(
                "INSERT INTO satellite_directory (hub_id, name, normalized_name) "
                "VALUES (?, 'Override Satellite', 'override satellite')", (hub_id,),
            ).lastrowid
            participant_id = db.execute(
                "SELECT owner.attestation_participant_id "
                "FROM attestation_participant_registrants owner "
                "JOIN registrants raw ON raw.id = owner.registrant_id "
                "WHERE owner.event_id = ? AND owner.batch_id = ? "
                "AND raw.registration_code = 'R-2'", (self.event_a, batch_id),
            ).fetchone()[0]
            set_manual_satellite_assignment(db, self.event_a, participant_id, directory_id)
            db.commit()
            metrics = canonical_satellite_metrics(db, batch_id, query='Vergel')
            self.assertEqual(0, metrics['needs_mapping'])
            self.assertEqual(0, metrics['unassigned_registrant_count'])
            self.assertEqual(1, metrics['linked_registrants'])
            self.assertEqual('Override Satellite', metrics['ranking'][0]['name'])
            self.assertEqual('Override Hub', metrics['ranking'][0]['hub_name'])
            self.assertEqual(1, metrics['ranking'][0]['registrants'])
            self.assertEqual([], canonical_satellite_metrics(
                db, batch_id, query='Vergel', link_status='needs_mapping'
            )['ranking'])
            dashboard = event_dashboard_metrics(db, self.event_a)
            satellite = next(item for item in dashboard['satellites']['rows']
                             if item['name'] == 'Override Satellite')
            self.assertEqual(1, satellite['participants'])
            self.assertEqual('Override Hub', satellite['hub_name'])
            main = next(item for item in dashboard['satellite_target_groups']
                        if item['key'] == 'main')
            self.assertEqual(1, main['actual_participants'])

    def test_mysql_schema_constraints_and_logical_orphans(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()

            def rejected(statement, params):
                with self.assertRaises(DBAPIError):
                    db.execute(statement, params)
                db.rollback()

            rejected(
                "INSERT INTO import_batches (event_id, status) VALUES (?, 'active')",
                (self.event_a,),
            )
            rejected(
                "INSERT INTO import_files (batch_id, export_type, filename, staged_path, status) "
                "VALUES (?, 'tickets', 'duplicate.csv', '/private/duplicate.csv', 'valid')",
                (batch_id,),
            )
            rejected(
                "INSERT INTO buyers (batch_id, buyer_reference) VALUES (?, 'B-1')",
                (batch_id,),
            )
            rejected(
                "INSERT INTO tickets (batch_id, ticket_code) VALUES (?, 'T-MAIN')",
                (batch_id,),
            )
            rejected(
                "INSERT INTO registrants "
                "(batch_id, registration_code, ticket_code, affiliation, registration_type) "
                "VALUES (?, 'R-1', 'UNUSED', 'Unknown', 'participant')",
                (batch_id,),
            )
            rejected(
                "INSERT INTO registrants "
                "(batch_id, registration_code, ticket_code, affiliation, registration_type) "
                "VALUES (?, 'UNUSED', 'T-MAIN', 'Unknown', 'participant')",
                (batch_id,),
            )

            # Cross-file references intentionally remain logical so validation
            # can retain and report inconsistent source records.
            db.execute(
                "INSERT INTO tickets (batch_id, ticket_code, buyer_reference) "
                "VALUES (?, 'T-LOGICAL-ORPHAN', 'NO-SUCH-BUYER')",
                (batch_id,),
            )
            db.execute(
                "INSERT INTO registrants "
                "(batch_id, registration_code, ticket_code, affiliation, registration_type) "
                "VALUES (?, 'R-LOGICAL-ORPHAN', 'NO-SUCH-TICKET', 'Unknown', 'participant')",
                (batch_id,),
            )
            db.commit()

    def test_phase1_dashboard_counts_progress_profiles_and_api_are_scoped(self):
        self._write_fixture(volunteer_identifier="4")
        self._process(self.event_a)
        self._write_fixture(registrant_limit=2)
        self._process(self.event_b)
        client = self.app.test_client()
        saved = client.post(
            "/events/{}/settings".format(self.event_a),
            data={"event_date": "2025-09-05", "participant_target": "8"},
        )
        self.assertEqual(302, saved.status_code)

        with self.app.app_context():
            dashboard = event_dashboard_metrics(get_db(), self.event_a)
            self.assertEqual(4, dashboard["overview"]["participants"])
            self.assertEqual(1, dashboard["overview"]["volunteers"])
            self.assertEqual(5, dashboard["overview"]["total_registrations"])
            self.assertEqual(5, dashboard["operational_status"]["payment"]["validated"])
            self.assertEqual(0, dashboard["operational_status"]["payment"]["for_validation"])
            self.assertEqual(5, dashboard["operational_status"]["attestation"]["pending"])
            self.assertEqual(50, dashboard["overview"]["progress_percentage"])
            self.assertEqual(4, dashboard["overview"]["remaining_slots"])
            self.assertTrue(all(dashboard["reconciliation"].values()))
            profile = dashboard["participant_profile"]
            self.assertEqual(4, sum(item["count"] for item in profile["gender"]["items"]))
            self.assertEqual(4, sum(item["count"] for item in profile["life_stage"]["items"]))
            self.assertEqual(4, sum(item["count"] for item in profile["age"]["items"]))
            isolated = event_dashboard_metrics(get_db(), self.event_b)
            self.assertEqual(2, isolated["overview"]["participants"])
            self.assertEqual(0, isolated["overview"]["volunteers"])
            self.assertIsNone(isolated["overview"]["participant_target"])

        payload = client.get("/events/{}/dashboard".format(self.event_a)).get_json()
        self.assertEqual(4, payload["overview"]["participants"])
        self.assertEqual(1, payload["overview"]["volunteers"])
        self.assertTrue(all(payload["reconciliation"].values()))
        self.assertNotIn("@example.com", str(payload))
        page = client.get("/events/{}".format(self.event_a))
        self.assertIn(b"50.0%", page.data)
        self.assertIn(b"Remaining Slots", page.data)
        self.assertIn(b"Life Stage", page.data)
        self.assertNotIn(b"Participant target not configured", page.data)
        self.assertIn(b"B1G Admin Internal System", page.data)
        self.assertIn(b'class="application-header"', page.data)
        self.assertIn(b'data-dashboard-config-open', page.data)
        self.assertIn(b'data-dashboard-config-dialog', page.data)
        self.assertIn(b'id="event-settings-form"', page.data)
        self.assertEqual(1, page.data.count(b"Save Configuration</button>"))
        self.assertIn(b"Payment and Attestation Status", page.data)
        self.assertIn(b"For Payment Validation", page.data)
        self.assertIn(b"Attestation Forms", page.data)

    def test_dashboard_operational_status_counts_active_payment_and_attestation_states(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            mappings = db.execute(
                """
                SELECT attestation_participant_id, registrant_id
                FROM attestation_participant_registrants
                WHERE event_id = ? AND batch_id = ?
                ORDER BY registrant_id LIMIT 2
                """,
                (self.event_a, batch_id),
            ).fetchall()
            self.assertEqual(2, len(mappings))
            for mapping, status in zip(mappings, ("verified", "invalid")):
                db.execute(
                    """
                    INSERT INTO attestation_verifications (
                        event_id, attestation_participant_id, registrant_id, status
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        self.event_a,
                        mapping["attestation_participant_id"],
                        mapping["registrant_id"],
                        status,
                    ),
                )
            ticket_code = db.execute(
                "SELECT ticket_code FROM registrants WHERE batch_id = ? ORDER BY id LIMIT 1",
                (batch_id,),
            ).fetchone()["ticket_code"]
            db.execute(
                """
                UPDATE tickets SET payment_status = 'For Payment Validation'
                WHERE batch_id = ? AND ticket_code = ?
                """,
                (batch_id, ticket_code),
            )
            db.commit()
            status = event_dashboard_metrics(db, self.event_a)["operational_status"]

        self.assertEqual(
            {"validated": 4, "for_validation": 1, "total": 5},
            status["payment"],
        )
        self.assertEqual(
            {"pending": 3, "verified": 1, "invalid": 1, "to_verify": 0, "total": 5},
            status["attestation"],
        )
        self.assertEqual(5, status["total_registrations"])

    def test_satellite_dataset_crud_validation_and_event_scoping(self):
        batch_a = self._process(self.event_a)
        self._write_fixture(registrant_limit=3)
        self._process(self.event_b)
        eastwood_a = self._satellite_id(self.event_a, "ccf eastwood")
        singapore_a = self._satellite_id(self.event_a, "ccf singapore")
        eastwood_b = self._satellite_id(self.event_b, "ccf eastwood")
        client = self.app.test_client()

        created = client.post(
            "/events/{}/satellite-datasets".format(self.event_a),
            data={
                "name": "  GGMA  ",
                "participant_target": "250",
                "satellite_ids": [str(eastwood_a), str(singapore_a)],
            },
        )
        self.assertEqual(302, created.status_code)
        with self.app.app_context():
            dataset = get_db().execute(
                "SELECT * FROM satellite_datasets WHERE event_id = ?",
                (self.event_a,),
            ).fetchone()
            self.assertEqual("GGMA", dataset["name"])
            self.assertEqual(250, dataset["participant_target"])
            dataset_id = dataset["id"]
            self.assertEqual(
                2,
                get_db().execute(
                    "SELECT COUNT(*) FROM satellite_dataset_satellites "
                    "WHERE satellite_dataset_id = ?",
                    (dataset_id,),
                ).fetchone()[0],
            )

        duplicate = client.post(
            "/events/{}/satellite-datasets".format(self.event_a),
            data={"name": "ggma", "participant_target": "10", "satellite_ids": str(eastwood_a)},
        )
        self.assertEqual(302, duplicate.status_code)
        empty_selection = client.post(
            "/events/{}/satellite-datasets".format(self.event_a),
            data={"name": "Empty", "participant_target": "10"},
        )
        self.assertEqual(302, empty_selection.status_code)
        for invalid_target in ("", "-1", "1.5", "invalid", "1000000001"):
            response = client.post(
                "/events/{}/satellite-datasets".format(self.event_a),
                data={
                    "name": "Invalid {}".format(invalid_target or "blank"),
                    "participant_target": invalid_target,
                    "satellite_ids": str(eastwood_a),
                },
            )
            self.assertEqual(302, response.status_code)

        same_name_other_event = client.post(
            "/events/{}/satellite-datasets".format(self.event_b),
            data={"name": "GGMA", "participant_target": "50", "satellite_ids": str(eastwood_b)},
        )
        self.assertEqual(302, same_name_other_event.status_code)
        with self.app.app_context():
            event_a_metric = event_dashboard_metrics(get_db(), self.event_a)[
                "satellite_datasets"
            ][0]
            self.assertEqual(2, event_a_metric["actual_participants"])
        cross_event_satellite = client.post(
            "/events/{}/satellite-datasets".format(self.event_a),
            data={"name": "Cross Event", "participant_target": "50", "satellite_ids": str(eastwood_b)},
        )
        self.assertEqual(302, cross_event_satellite.status_code)

        edited = client.post(
            "/events/{}/satellite-datasets/{}".format(self.event_a, dataset_id),
            data={"name": "East Cluster", "participant_target": "5", "satellite_ids": str(eastwood_a)},
        )
        self.assertEqual(302, edited.status_code)
        self.assertEqual(
            404,
            client.post(
                "/events/{}/satellite-datasets/{}".format(self.event_b, dataset_id),
                data={"name": "Hijacked", "participant_target": "1", "satellite_ids": str(eastwood_b)},
            ).status_code,
        )
        self.assertEqual(
            404,
            client.post(
                "/events/{}/satellite-datasets/{}/delete".format(self.event_b, dataset_id),
                data={"confirm_delete": "yes"},
            ).status_code,
        )

        not_confirmed = client.post(
            "/events/{}/satellite-datasets/{}/delete".format(self.event_a, dataset_id),
            data={},
        )
        self.assertEqual(302, not_confirmed.status_code)
        deleted = client.post(
            "/events/{}/satellite-datasets/{}/delete".format(self.event_a, dataset_id),
            data={"confirm_delete": "yes"},
        )
        self.assertEqual(302, deleted.status_code)
        with self.app.app_context():
            db = get_db()
            self.assertIsNone(
                db.execute("SELECT id FROM satellite_datasets WHERE id = ?", (dataset_id,)).fetchone()
            )
            self.assertEqual(
                0,
                db.execute(
                    "SELECT COUNT(*) FROM satellite_dataset_satellites WHERE satellite_dataset_id = ?",
                    (dataset_id,),
                ).fetchone()[0],
            )
            self.assertGreater(
                db.execute("SELECT COUNT(*) FROM satellites WHERE batch_id = ?", (batch_a,)).fetchone()[0],
                0,
            )
            names = [
                row["name"]
                for row in db.execute("SELECT name FROM satellite_datasets ORDER BY event_id, id")
            ]
            self.assertEqual(["GGMA"], names)

    def test_satellite_dataset_aggregation_deduplicates_people_and_excludes_volunteers(self):
        batch_id = self._process(self.event_a)
        eastwood = self._satellite_id(self.event_a, "ccf eastwood")
        singapore = self._satellite_id(self.event_a, "ccf singapore")
        client = self.app.test_client()
        for name, target, satellites in (
            ("Combined", 1, (eastwood, singapore)),
            ("East Only", 5, (eastwood,)),
            ("Singapore Only", 0, (singapore,)),
        ):
            self.assertEqual(
                302,
                client.post(
                    "/events/{}/satellite-datasets".format(self.event_a),
                    data={
                        "name": name,
                        "participant_target": str(target),
                        "satellite_ids": [str(value) for value in satellites],
                    },
                ).status_code,
            )

        with self.app.app_context():
            db = get_db()
            # This source row has the same complete curation identity as the
            # Eastwood participant but a Singapore relationship. It must add a
            # second satellite association, not a second person.
            db.execute(
                """
                INSERT INTO registrants (
                    batch_id, registration_code, ticket_code, last_name,
                    gender_raw, life_stage_raw, birth_month_raw, birth_year_raw,
                    affiliation, satellite_name, registration_type,
                    ticket_matched, checked_in
                ) VALUES (?, 'R-DUP-EAST', 'T-DUP-EAST', 'Registrant',
                          'Female', 'Single', 'October', '1990',
                          'International Satellite', 'Singapore', 'participant', 1, 0)
                """,
                (batch_id,),
            )
            db.execute(
                """
                INSERT INTO registrants (
                    batch_id, registration_code, ticket_code, last_name,
                    gender_raw, life_stage_raw, birth_month_raw, birth_year_raw,
                    affiliation, satellite_name, registration_type,
                    ticket_matched, checked_in
                ) VALUES (?, 'R-VOL-EAST', 'T-VOL-EAST', 'Volunteer',
                          'Male', 'Single', 'March', '1985',
                          'Local Satellite', 'Eastwood', 'volunteer', 1, 0)
                """,
                (batch_id,),
            )
            rebuild_batch_curation(db, batch_id)
            db.commit()
            dashboard = event_dashboard_metrics(db, self.event_a)

        datasets = {item["name"]: item for item in dashboard["satellite_datasets"]}
        combined = datasets["Combined"]
        self.assertEqual(2, combined["actual_participants"])
        self.assertEqual(200, combined["progress_percentage"])
        self.assertEqual(0, combined["remaining_slots"])
        self.assertTrue(combined["target_exceeded"])
        self.assertEqual(1, datasets["East Only"]["actual_participants"])
        self.assertEqual(20, datasets["East Only"]["progress_percentage"])
        self.assertEqual(4, datasets["East Only"]["remaining_slots"])
        self.assertEqual(2, datasets["Singapore Only"]["actual_participants"])
        self.assertFalse(datasets["Singapore Only"]["target_configured"])
        self.assertIsNone(datasets["Singapore Only"]["progress_percentage"])
        self.assertIsNone(datasets["Singapore Only"]["remaining_slots"])

        payload = client.get("/events/{}/dashboard".format(self.event_a)).get_json()
        self.assertEqual(3, len(payload["satellite_datasets"]))
        self.assertNotIn("@example.com", str(payload))
        self.assertNotIn("Mobile Number", str(payload))
        page = client.get("/events/{}".format(self.event_a))
        self.assertIn(b"Target vs Actual Participants", page.data)
        self.assertNotIn(b"Grouped bar chart comparing participant Target", page.data)
        self.assertNotIn(b"Actuals use distinct curated participants", page.data)
        self.assertIn(b"Manage Satellite Targets", page.data)
        self.assertNotIn(b"satellite-target-modal", page.data)
        self.assertNotIn(b"satellite-dataset-modal", page.data)

    def test_dashboard_facebook_membership_counts_unique_active_participants(self):
        with self.app.app_context():
            empty = event_dashboard_metrics(get_db(), self.event_a)["participant_profile"]["facebook"]
            self.assertEqual(0, empty["total"])
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            identities = db.execute(
                """SELECT DISTINCT person.id, person.registration_type, owner.attestation_participant_id
                   FROM curated_registrants person
                   JOIN curated_registrant_sources source ON source.curated_registrant_id = person.id
                   JOIN attestation_participant_registrants owner
                     ON owner.registrant_id = source.registrant_id AND owner.batch_id = source.batch_id
                   WHERE person.batch_id = ? ORDER BY person.id""", (batch_id,),
            ).fetchall()
            first = next(row for row in identities if row["registration_type"] == "participant")
            selected = {first["attestation_participant_id"]}
            selected.update(row["attestation_participant_id"] for row in identities
                            if row["registration_type"] == "volunteer")
            for participant_id in selected:
                db.execute(
                    "INSERT INTO registrant_facebook_group_memberships "
                    "(event_id, attestation_participant_id, joined) VALUES (?, ?, 1)",
                    (self.event_a, participant_id),
                )
            db.commit()
            dashboard = event_dashboard_metrics(db, self.event_a)
            facebook = dashboard["participant_profile"]["facebook"]
            self.assertEqual(dashboard["overview"]["participants"], facebook["total"])
            self.assertEqual([1, 0, facebook["total"] - 1], [item["count"] for item in facebook["items"]])
            self.assertAlmostEqual(100, sum(item["percentage"] for item in facebook["items"]))
            second = next(row for row in identities if row["registration_type"] == "participant"
                          and row["id"] != first["id"])
            db.execute(
                "INSERT INTO registrant_facebook_group_memberships "
                "(event_id, attestation_participant_id, joined, reached_out) VALUES (?, ?, 0, 1)",
                (self.event_a, second["attestation_participant_id"]),
            )
            # Joined takes precedence, including where imported duplicates map
            # to several membership tags. Follow-up attempts never multiply people.
            db.execute("UPDATE registrant_facebook_group_memberships SET reached_out = 1 WHERE joined = 1")
            for _ in range(2):
                db.execute(
                    "INSERT INTO registrant_facebook_group_outreach (event_id, attestation_participant_id) VALUES (?, ?)",
                    (self.event_a, second["attestation_participant_id"]),
                )
            db.commit()
            facebook = event_dashboard_metrics(db, self.event_a)["participant_profile"]["facebook"]
            self.assertEqual([1, 1, facebook["total"] - 2], [item["count"] for item in facebook["items"]])
            self.assertAlmostEqual(100, sum(item["percentage"] for item in facebook["items"]))
        page = self.app.test_client().get(f"/events/{self.event_a}")
        self.assertEqual(200, page.status_code)
        self.assertIn(b"FB Page Membership", page.data)
        self.assertIn(b"phase1-facebook", page.data)
        self.assertIn(b"Reached Out", page.data)
        self.assertIn(b"--phase1-facebook-reached_out", page.data)
        self._process(self.event_a)
        self._process(self.event_b)
        with self.app.app_context():
            db = get_db()
            self.assertEqual(1, event_dashboard_metrics(db, self.event_a)["participant_profile"]["facebook"]["items"][0]["count"])
            self.assertEqual(1, event_dashboard_metrics(db, self.event_a)["participant_profile"]["facebook"]["items"][1]["count"])
            self.assertEqual(0, event_dashboard_metrics(db, self.event_b)["participant_profile"]["facebook"]["items"][0]["count"])
            db.execute("UPDATE registrant_facebook_group_memberships SET joined = 0 WHERE event_id = ?", (self.event_a,))
            db.commit()
            self.assertEqual(0, event_dashboard_metrics(db, self.event_a)["participant_profile"]["facebook"]["items"][0]["count"])
            self.assertEqual(2, event_dashboard_metrics(db, self.event_a)["participant_profile"]["facebook"]["items"][1]["count"])

    def test_dashboard_dgroup_leadership_years_and_shirt_size_sections(self):
        self._process(self.event_a)
        answers = {
            "R-1": {
                "Dgroup Status": "DGroup Leader",
                "How Many Are You Leading": "2",
                "Years Leading A Dgroup": "< 1 year",
                "Shirt Size": "M (W: 19inch L: 26inch)",
                "Transportation To MMRC": "Carpool",
                "Transportation From MMRC": "Carpool",
            },
            "R-2": {
                "Dgroup Status": "D12 Leader",
                "How Many Are You Leading": "3",
                "Years Leading A Dgroup": "3-5 years",
                "Shirt Size": "XL (W: 21inch L: 28inch)",
                "Transportation From Ccf To Mmrc": "Bus to MMRC",
                "Transportation From Mmrc To Ccf": "Bus to CCF",
            },
            "R-3": {
                "Dgroup Status": "D12 Leader",
                "How Many Are You Leading": "12",
                "Years Leading A Dgroup": "3-5 years",
                "Shirt Size": "S (W: 18inch L: 25inch)",
                "Transportation From Ccf To Mmrc": "Public Transportation",
                "Transportation From Mmrc To Ccf": "Public Transportation",
            },
            "R-4": {
                "How Many Are You Leading": "1",
                "Dgroup Status": "Timothy / Dgroup member",
                "Are You Leading A Discipleship Group": "Yes",
                "Years Leading A Dgroup": "1-2 years",
                "Shirt Size": "M (W: 19inch L: 26inch)",
                "Transportation From Ccf To Mmrc": "Bus to MMRC",
                "Transportation From Mmrc To Ccf": "Carpool",
            },
        }
        with self.app.app_context():
            db = get_db()
            rows = db.execute(
                """
                SELECT id, registration_code, source_data_json
                FROM registrants WHERE batch_id = (
                    SELECT id FROM import_batches
                    WHERE event_id = ? AND status = 'active'
                )
                """,
                (self.event_a,),
            ).fetchall()
            for row in rows:
                if row["registration_code"] not in answers:
                    continue
                source = json.loads(row["source_data_json"])
                source.update(answers[row["registration_code"]])
                db.execute(
                    "UPDATE registrants SET source_data_json = ? WHERE id = ?",
                    (json.dumps(source), row["id"]),
                )
            db.commit()
            dashboard = event_dashboard_metrics(db, self.event_a)

        leadership = {
            item["key"]: item["count"] for item in dashboard["leadership"]["items"]
        }
        years = {
            item["key"]: item["count"] for item in dashboard["years_leading"]["items"]
        }
        shirts = {
            item["key"]: item["count"] for item in dashboard["shirt_sizes"]["items"]
        }
        self.assertEqual({"dgroup_leader": 1, "d12_leader": 2}, leadership)
        self.assertEqual(
            {2: 1, 3: 1, 12: 1},
            {item["key"]: item["count"] for item in dashboard["leadership_downlines"]["items"]},
        )
        self.assertEqual(3, dashboard["leadership_downlines"]["total"])
        self.assertEqual(1, years["under_1"])
        self.assertEqual(0, years["1_2"])
        self.assertEqual(2, years["3_5"])
        self.assertEqual(3, dashboard["years_leading"]["total"])
        self.assertEqual(0, dashboard["years_leading"]["unreported"])
        self.assertEqual(4, dashboard["dgroup_profile"]["total"])
        self.assertEqual(1, dashboard["dgroup_profile"]["items"][2]["count"])
        self.assertEqual(25, dashboard["dgroup_profile"]["items"][2]["percentage"])
        self.assertEqual(2, shirts["m"])
        self.assertEqual(1, shirts["s"])
        self.assertEqual(1, shirts["xl"])
        self.assertEqual(4, dashboard["shirt_sizes"]["total"])
        self.assertEqual(1, dashboard["shirt_sizes"]["unreported"])
        transportation = {
            direction["key"]: {
                item["key"]: item["count"] for item in direction["items"]
            }
            for direction in dashboard["transportation"]["directions"]
        }
        self.assertEqual(
            {"carpool": 1, "bus": 2, "public_transportation": 1},
            transportation["to_mmrc"],
        )
        self.assertEqual(
            {"carpool": 2, "bus": 1, "public_transportation": 1},
            transportation["from_mmrc"],
        )

        page = self.app.test_client().get("/events/{}".format(self.event_a))
        self.assertIn(b"Dgroup Profile", page.data)
        self.assertIn(b"Timothy / Dgroup member", page.data)
        self.assertIn(b"3 reported leaders", page.data)
        self.assertIn(b"Dleaders by Downline Count", page.data)
        self.assertIn(b"dashboard-downlines-bars", page.data)
        self.assertIn(b"12 downlines: 1 Dleaders", page.data)
        self.assertIn(b"Years Leading", page.data)
        self.assertIn(b"T-shirt Size Distribution", page.data)
        self.assertIn(b"D12 Leaders", page.data)
        self.assertIn(b"Transportation Plan", page.data)
        self.assertIn(b"CCF to MMRC", page.data)
        self.assertIn(b"MMRC to CCF", page.data)
        self.assertIn(b"Bus to MMRC", page.data)
        self.assertIn(b"Bus to CCF", page.data)

    def test_fixed_satellite_targets_use_effective_distinct_participants(self):
        batch_id = self._process(self.event_a)
        client = self.app.test_client()
        with self.app.app_context():
            db = get_db()
            ensure_event_satellite_target_categories(db, self.event_a)
            within_group = db.execute(
                """
                INSERT INTO hub_groups (code, name, sort_order)
                VALUES ('within_metro_manila', 'Within Metro Manila Hubs', 1)
                """
            ).lastrowid
            outside_group = db.execute(
                """
                INSERT INTO hub_groups (code, name, sort_order)
                VALUES ('outside_metro_manila', 'Outside Metro Manila Hubs', 2)
                """
            ).lastrowid
            main_hub = db.execute(
                """
                INSERT INTO satellite_hubs (
                    hub_group_id, name, normalized_name, is_main
                ) VALUES (?, 'Main Hub', 'main hub', 1)
                """,
                (within_group,),
            ).lastrowid
            outside_hub = db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (?, 'International', 'international')
                """,
                (outside_group,),
            ).lastrowid
            directories = {
                row["normalized_name"]: row["id"]
                for row in db.execute(
                    """
                    SELECT id, normalized_name FROM satellite_directory
                    WHERE normalized_name IN (
                        'ccf main', 'ccf eastwood', 'ccf singapore'
                    )
                    """
                ).fetchall()
            }
            db.execute(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                (main_hub, directories["ccf main"]),
            )
            db.executemany(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                [
                    (outside_hub, directories["ccf eastwood"]),
                    (outside_hub, directories["ccf singapore"]),
                ],
            )
            # The duplicate has the same complete identity as R-2 but another
            # Satellite association. It remains one person within the category.
            db.execute(
                """
                INSERT INTO registrants (
                    batch_id, registration_code, ticket_code, last_name,
                    gender_raw, life_stage_raw, birth_month_raw, birth_year_raw,
                    affiliation, satellite_name, registration_type,
                    ticket_matched, checked_in
                ) VALUES (?, 'R-DUP-EAST', 'T-DUP-EAST', 'Registrant',
                          'Female', 'Single', 'October', '1990',
                          'International Satellite', 'Singapore', 'participant', 1, 0)
                """,
                (batch_id,),
            )
            db.execute(
                """
                INSERT INTO registrants (
                    batch_id, registration_code, ticket_code, last_name,
                    gender_raw, life_stage_raw, birth_month_raw, birth_year_raw,
                    affiliation, satellite_name, registration_type,
                    ticket_matched, checked_in
                ) VALUES (?, 'R-VOL-EAST', 'T-VOL-EAST', 'Volunteer',
                          'Male', 'Single', 'March', '1985',
                          'Local Satellite', 'Eastwood', 'volunteer', 1, 0)
                """,
                (batch_id,),
            )
            rebuild_batch_curation(db, batch_id)
            eastwood_satellite = db.execute(
                """
                SELECT id FROM satellites
                WHERE batch_id = ? AND normalized_name = 'ccf eastwood'
                """,
                (batch_id,),
            ).fetchone()[0]
            eastwood_person = db.execute(
                """
                SELECT curated_registrant_id
                FROM curated_registrant_satellites
                WHERE satellite_id = ? LIMIT 1
                """,
                (eastwood_satellite,),
            ).fetchone()[0]
            unresolved = db.execute(
                """
                INSERT INTO satellites (
                    event_id, batch_id, name, normalized_name, affiliation,
                    source_record_count
                ) VALUES (?, ?, 'Unmapped Evidence', 'unmapped evidence',
                          'Local Satellite', 50)
                """,
                (self.event_a, batch_id),
            ).lastrowid
            db.execute(
                """
                INSERT INTO curated_registrant_satellites (
                    event_id, batch_id, curated_registrant_id, satellite_id
                ) VALUES (?, ?, ?, ?)
                """,
                (self.event_a, batch_id, eastwood_person, unresolved),
            )
            db.commit()

        with self.app.app_context():
            target_groups = satellite_target_groups(get_db(), self.event_a)["groups"]
            get_db().commit()
        saved = client.post(
            "/events/{}/satellite-target-categories/targets".format(self.event_a),
            data={
                "target_group_{}".format(group["id"]): str(value)
                for group, value in zip(target_groups, (1, 0, 5))
            },
        )
        self.assertEqual(302, saved.status_code)

        payload = client.get("/events/{}/dashboard".format(self.event_a)).get_json()
        categories = {
            item["key"]: item for item in payload["satellite_target_categories"]
        }
        outside = categories["outside_metro_manila"]
        self.assertEqual(2, outside["actual_participants"])
        self.assertEqual(200, outside["progress_percentage"])
        self.assertTrue(outside["target_exceeded"])
        self.assertEqual(1, outside["exceeded_amount"])
        self.assertEqual(1, categories["main"]["actual_participants"])
        self.assertFalse(categories["within_metro_manila"]["target_configured"])
        self.assertIsNone(categories["within_metro_manila"]["progress_percentage"])
        reporting_categories = {
            item["key"]: item for item in payload["satellites"]["categories"]
        }
        self.assertEqual(2, reporting_categories["outside_metro_manila"]["participants"])
        self.assertEqual(0, reporting_categories["within_metro_manila"]["participants"])
        self.assertEqual(1, reporting_categories["main"]["participants"])
        self.assertEqual(
            ["CCF Singapore", "CCF Eastwood", "CCF Main"],
            [item["name"] for item in payload["satellites"]["rows"]],
        )
        self.assertEqual(
            [2, 1, 1],
            [item["participants"] for item in payload["satellites"]["rows"]],
        )

        searched_payload = client.get(
            "/events/{}/dashboard?satellite_q=singapore".format(self.event_a)
        ).get_json()
        self.assertEqual(
            ["CCF Singapore"],
            [item["name"] for item in searched_payload["satellites"]["rows"]],
        )

        with self.app.app_context():
            before_satellites = canonical_satellite_metrics(get_db(), batch_id)
        distribution = before_satellites["target_category_distribution"]
        distribution_categories = {
            item["key"]: item for item in distribution["categories"]
        }
        self.assertEqual(5, distribution["association_count"])
        self.assertEqual(4, distribution_categories["outside_metro_manila"]["associations"])
        self.assertEqual(2, distribution_categories["outside_metro_manila"]["actual_participants"])
        self.assertEqual(1, distribution_categories["main"]["associations"])
        self.assertAlmostEqual(
            100,
            sum(item["percentage"] for item in distribution["categories"]),
        )
        self.assertEqual(1, before_satellites["needs_mapping_satellite_records"])
        self.assertEqual(3, before_satellites["needs_mapping"])
        self.assertEqual(1, before_satellites["needs_mapping_associations"])

        # Moving a canonical Satellite reclassifies both Dashboard Actuals and
        # the Satellites distribution without a second category update.
        with self.app.app_context():
            db = get_db()
            db.execute(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                (main_hub, directories["ccf eastwood"]),
            )
            db.commit()
            hierarchy_dashboard = event_dashboard_metrics(db, self.event_a)
            hierarchy_satellites = canonical_satellite_metrics(db, batch_id)
            db.execute(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                (outside_hub, directories["ccf eastwood"]),
            )
            db.commit()
        hierarchy_categories = {
            item["key"]: item
            for item in hierarchy_dashboard["satellite_target_categories"]
        }
        hierarchy_distribution = {
            item["key"]: item
            for item in hierarchy_satellites["target_category_distribution"][
                "categories"
            ]
        }
        self.assertGreater(
            hierarchy_categories["main"]["actual_participants"],
            categories["main"]["actual_participants"],
        )
        self.assertLess(
            hierarchy_distribution["outside_metro_manila"]["associations"],
            distribution_categories["outside_metro_manila"]["associations"],
        )
        self.assertGreater(
            hierarchy_distribution["main"]["associations"],
            distribution_categories["main"]["associations"],
        )

        with self.app.app_context():
            db = get_db()
            participant_id = db.execute(
                """
                SELECT owner.attestation_participant_id
                FROM attestation_participant_registrants owner
                JOIN registrants source
                  ON source.id = owner.registrant_id
                 AND source.batch_id = owner.batch_id
                WHERE owner.event_id = ? AND owner.batch_id = ?
                  AND source.registration_code = 'R-2'
                """,
                (self.event_a, batch_id),
            ).fetchone()[0]
            set_manual_satellite_assignment(
                db,
                self.event_a,
                participant_id,
                directories["ccf main"],
            )
            db.commit()
            moved = event_dashboard_metrics(db, self.event_a)
            moved_satellites = canonical_satellite_metrics(db, batch_id)

        moved_categories = {
            item["key"]: item for item in moved["satellite_target_categories"]
        }
        self.assertEqual(1, moved_categories["outside_metro_manila"]["actual_participants"])
        self.assertEqual(2, moved_categories["main"]["actual_participants"])
        self.assertEqual(40, moved_categories["main"]["progress_percentage"])
        moved_distribution = {
            item["key"]: item
            for item in moved_satellites["target_category_distribution"]["categories"]
        }
        self.assertEqual(
            6,
            moved_satellites["target_category_distribution"]["association_count"],
        )
        self.assertEqual(2, moved_distribution["outside_metro_manila"]["associations"])
        self.assertEqual(4, moved_distribution["main"]["associations"])
        self.assertEqual(0, moved_satellites["needs_mapping_satellite_records"])
        self.assertEqual(2, moved_satellites["needs_mapping"])

        page = client.get("/events/{}".format(self.event_a))
        self.assertNotIn(b'name="target_group_', page.data)
        target_settings_page = client.get(
            "/satellites/settings?event_id={}&view=targets".format(self.event_a)
        )
        self.assertEqual(3, target_settings_page.data.count(b'name="target_group_'))
        self.assertNotIn(b"satellite-dataset-modal", page.data)

        satellite_page = client.get("/events/{}/satellites".format(self.event_a))
        self.assertIn(b"Registration Distribution by Analytics Group", satellite_page.data)
        self.assertIn(b"Based on effective Satellite associations", satellite_page.data)
        self.assertIn(b"Shares use additive effective associations", satellite_page.data)
        self.assertIn(b"conic-gradient", satellite_page.data)
        self.assertNotIn(b"No categorized associations yet", satellite_page.data)

        # A replacement batch reuses hierarchy-derived categories, targets,
        # and the manual override, while inactive associations stop contributing.
        replacement_batch = self._process(self.event_a)
        with self.app.app_context():
            replacement_dashboard = event_dashboard_metrics(get_db(), self.event_a)
            replacement_satellites = canonical_satellite_metrics(
                get_db(), replacement_batch
            )
        replacement_categories = {
            item["key"]: item
            for item in replacement_dashboard["satellite_target_categories"]
        }
        self.assertEqual(1, replacement_categories["outside_metro_manila"]["actual_participants"])
        self.assertEqual(2, replacement_categories["main"]["actual_participants"])
        self.assertEqual(1, replacement_categories["outside_metro_manila"]["participant_target"])
        self.assertEqual(5, replacement_categories["main"]["participant_target"])
        replacement_distribution = {
            item["key"]: item
            for item in replacement_satellites["target_category_distribution"]["categories"]
        }
        self.assertEqual(3, replacement_satellites["target_category_distribution"]["association_count"])
        self.assertEqual(1, replacement_distribution["outside_metro_manila"]["associations"])
        self.assertEqual(2, replacement_distribution["main"]["associations"])

        other_batch = self._process(self.event_b)
        with self.app.app_context():
            other_distribution = canonical_satellite_metrics(
                get_db(), other_batch
            )["target_category_distribution"]
        self.assertEqual(3, other_distribution["association_count"])
        self.assertEqual(
            3,
            sum(item["associations"] for item in other_distribution["categories"]),
        )

        reactivated = client.post(
            "/events/{}/imports/{}/activate".format(self.event_a, batch_id)
        )
        self.assertEqual(302, reactivated.status_code)
        with self.app.app_context():
            historical_dashboard = event_dashboard_metrics(get_db(), self.event_a)
            historical_satellites = canonical_satellite_metrics(get_db(), batch_id)
        historical_categories = {
            item["key"]: item
            for item in historical_dashboard["satellite_target_categories"]
        }
        self.assertEqual(1, historical_categories["outside_metro_manila"]["actual_participants"])
        self.assertEqual(2, historical_categories["main"]["actual_participants"])
        self.assertEqual(
            6,
            historical_satellites["target_category_distribution"]["association_count"],
        )

        # One participant now has associations in two base categories. A
        # combined group must calculate the distinct union, not add the two
        # separate group actuals.
        with self.app.app_context():
            db = get_db()
            db.execute(
                "DELETE FROM event_registrant_satellites WHERE event_id = ?",
                (self.event_a,),
            )
            main_satellite = db.execute(
                """
                SELECT id FROM satellites
                WHERE batch_id = ? AND normalized_name = 'ccf main'
                """,
                (batch_id,),
            ).fetchone()[0]
            insert = "INSERT IGNORE" if db.is_mysql else "INSERT OR IGNORE"
            db.execute(
                f"""
                {insert} INTO curated_registrant_satellites (
                    event_id, batch_id, curated_registrant_id, satellite_id
                ) VALUES (?, ?, ?, ?)
                """,
                (self.event_a, batch_id, eastwood_person, main_satellite),
            )
            db.commit()
            separate_dashboard = event_dashboard_metrics(db, self.event_a)
            separate = separate_dashboard["satellite_target_groups"]
            coverage = separate_dashboard["satellite_target_reconciliation"]
            self.assertGreater(coverage["additional_group_counts"], 0)
            self.assertEqual(sum(g["actual_participants"] for g in separate), coverage["group_actual_total"])
            self.assertEqual(
                separate_dashboard["overview"]["participants"],
                coverage["group_actual_total"] + coverage["unassigned_participants"]
                - coverage["additional_group_counts"],
            )
        separate_by_key = {item["key"]: item for item in separate}
        separate_sum = (
            separate_by_key["outside_metro_manila"]["actual_participants"]
            + separate_by_key["main"]["actual_participants"]
        )

        combined = client.post(
            "/events/{}/satellite-target-groups/grouping".format(self.event_a),
            data={"grouping_preset": "outside_main"},
        )
        self.assertEqual(302, combined.status_code)
        combined_payload = client.get(
            "/events/{}/dashboard".format(self.event_a)
        ).get_json()
        self.assertEqual(2, len(combined_payload["satellite_target_groups"]))
        outside_main = next(
            item
            for item in combined_payload["satellite_target_groups"]
            if set(item["category_keys"]) == {"outside_metro_manila", "main"}
        )
        self.assertEqual(3, outside_main["actual_participants"])
        self.assertLess(outside_main["actual_participants"], separate_sum)

        two_group_page = client.get("/events/{}/satellites".format(self.event_a))
        self.assertIn(b'class="satellite-target-category-donut"', two_group_page.data)
        self.assertIn(b"Outside Metro Manila + Main", two_group_page.data)

        client.post(
            "/events/{}/satellite-target-groups/grouping".format(self.event_a),
            data={"grouping_preset": "all"},
        )
        one_group_dashboard = client.get("/events/{}".format(self.event_a))
        self.assertNotIn(b'name="target_group_', one_group_dashboard.data)
        one_group_settings = client.get(
            "/satellites/settings?event_id={}&view=targets".format(self.event_a)
        )
        self.assertEqual(1, one_group_settings.data.count(b'name="target_group_'))
        one_group_page = client.get("/events/{}/satellites".format(self.event_a))
        self.assertNotIn(
            b'class="satellite-target-category-donut"', one_group_page.data
        )
        self.assertIn(b"satellite-target-category-summary", one_group_page.data)
        self.assertIn(b"All Satellite Categories", one_group_page.data)

        settings_page = client.get(
            "/satellites/settings?event_id={}&view=targets".format(self.event_a)
        )
        self.assertIn(b"Dashboard Analytics Grouping", settings_page.data)
        self.assertEqual(5, settings_page.data.count(b'name="grouping_preset"'))
        self.assertLess(
            settings_page.data.index(b"Satellite Reporting Categories"),
            settings_page.data.index(b"Dashboard Analytics Grouping"),
        )

    def test_satellite_dataset_survives_active_batch_replacement_and_recalculates(self):
        first_batch = self._process(self.event_a)
        eastwood = self._satellite_id(self.event_a, "ccf eastwood")
        client = self.app.test_client()
        client.post(
            "/events/{}/satellite-datasets".format(self.event_a),
            data={"name": "East", "participant_target": "5", "satellite_ids": str(eastwood)},
        )
        with self.app.app_context():
            before = event_dashboard_metrics(get_db(), self.event_a)["satellite_datasets"][0]
            self.assertEqual(1, before["actual_participants"])
            dataset_id = before["id"]

        # The next import contains two distinct Eastwood participants.
        self._write_fixture(registrant_limit=3)
        with open(self.paths["registrants"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[2]["Are You From A Local Or International Satellite"] = "Local Satellite"
        rows[2]["Which Local Satellite"] = "Eastwood"
        rows[2]["Which International Satellite"] = ""
        write_csv(self.paths["registrants"], REGISTRANT_FIELDS, rows)
        second_batch = self._process(self.event_a)

        with self.app.app_context():
            db = get_db()
            after = event_dashboard_metrics(db, self.event_a)["satellite_datasets"][0]
            self.assertEqual(dataset_id, after["id"])
            self.assertEqual("East", after["name"])
            self.assertEqual(5, after["participant_target"])
            self.assertEqual(2, after["actual_participants"])
            mapping = db.execute(
                "SELECT satellite_batch_id FROM satellite_dataset_satellites "
                "WHERE satellite_dataset_id = ?",
                (dataset_id,),
            ).fetchone()
            self.assertEqual(second_batch, mapping["satellite_batch_id"])
            self.assertEqual(
                "inactive",
                db.execute("SELECT status FROM import_batches WHERE id = ?", (first_batch,)).fetchone()[0],
            )

        # Activating another Event remains isolated from Event A's target.
        self._write_fixture(registrant_limit=2)
        self._process(self.event_b)
        with self.app.app_context():
            isolated = event_dashboard_metrics(get_db(), self.event_a)["satellite_datasets"][0]
            self.assertEqual(2, isolated["actual_participants"])
            self.assertEqual(dataset_id, isolated["id"])

    def test_curation_is_traceable_incomplete_safe_idempotent_and_batch_scoped(self):
        with open(self.paths["registrants"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        duplicate_variants = (
            ("  DE LA CRUZ ", "January", "Male", "Eastwood", "Event Participant"),
            ("De La Cruz", "JAN", " male ", "CCF EASTWOOD", "Event Volunteer"),
            ("de   la cruz", "01", "MALE", "CCF Main", "Event Participant"),
        )
        for row, (last_name, month, gender, satellite, ticket_name) in zip(rows[:3], duplicate_variants):
            row["Last Name"] = last_name
            row["Birth Month"] = month
            row["Birth Year"] = "1995"
            row["Gender"] = gender
            row["Ticket Name"] = ticket_name
            row["Are You Attending Ccf"] = "Yes"
            row["Are You From A Local Or International Satellite"] = "Local Satellite"
            row["Which Local Satellite"] = satellite
            row["Which International Satellite"] = ""
        for row in rows[3:]:
            row["Last Name"] = "Santos"
            row["Birth Month"] = ""
            row["Birth Year"] = ""
            row["Gender"] = "Female"
            row["Ticket Name"] = "Event Participant"
        write_csv(self.paths["registrants"], REGISTRANT_FIELDS, rows)

        batch_a = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            summary = curation_quality(db, batch_a)["summary"]
            self.assertEqual(5, summary["raw_registrants"])
            self.assertEqual(3, summary["curated_registrants"])
            self.assertEqual(2, summary["duplicate_records_merged"])
            self.assertEqual(1, summary["duplicate_groups"])
            self.assertEqual(2, summary["incomplete_identity_records"])
            self.assertEqual(1, summary["registration_type_conflicts"])
            self.assertEqual(1, summary["multiple_satellite_registrants"])

            duplicate = db.execute(
                """
                SELECT * FROM curated_registrants
                WHERE batch_id = ? AND source_registrant_count = 3
                """,
                (batch_a,),
            ).fetchone()
            self.assertEqual("de la cruz|01|1995|male", duplicate["dedupe_key"])
            self.assertEqual("participant", duplicate["registration_type"])
            self.assertTrue(duplicate["registration_type_conflict"])
            self.assertTrue(duplicate["checked_in"])
            self.assertEqual(
                3,
                db.execute(
                    "SELECT COUNT(*) FROM curated_registrant_sources WHERE curated_registrant_id = ?",
                    (duplicate["id"],),
                ).fetchone()[0],
            )
            self.assertEqual(
                2,
                db.execute(
                    "SELECT COUNT(*) FROM curated_registrant_satellites WHERE curated_registrant_id = ?",
                    (duplicate["id"],),
                ).fetchone()[0],
            )
            incomplete_keys = [
                row["dedupe_key"]
                for row in db.execute(
                    "SELECT dedupe_key FROM curated_registrants WHERE batch_id = ? AND dedupe_complete = 0",
                    (batch_a,),
                )
            ]
            self.assertEqual(2, len(incomplete_keys))
            self.assertEqual(2, len(set(incomplete_keys)))

            before = {
                table: db.execute("SELECT COUNT(*) FROM {} WHERE batch_id = ?".format(table), (batch_a,)).fetchone()[0]
                for table in (
                    "curated_registrants", "curated_registrant_sources",
                    "satellites", "curated_registrant_satellites",
                    "satellite_source_variations",
                )
            }
            rebuild_batch_curation(db, batch_a)
            after = {
                table: db.execute("SELECT COUNT(*) FROM {} WHERE batch_id = ?".format(table), (batch_a,)).fetchone()[0]
                for table in before
            }
            self.assertEqual(before, after)
            db.commit()

            dashboard = event_dashboard_metrics(db, self.event_a)
            self.assertEqual(3, dashboard["overview"]["participants"])
            self.assertEqual(5, dashboard["overview"]["raw_registrations"])
            self.assertEqual(2, dashboard["overview"]["duplicate_records_merged"])

        batch_b = self._process(self.event_b)
        with self.app.app_context():
            db = get_db()
            self.assertEqual(3, curation_quality(db, batch_b)["summary"]["curated_registrants"])
            self.assertEqual(3, event_dashboard_metrics(db, self.event_a)["overview"]["participants"])
            self.assertEqual(3, event_dashboard_metrics(db, self.event_b)["overview"]["participants"])
            self.assertEqual(
                2,
                db.execute(
                    "SELECT COUNT(*) FROM curated_registrants WHERE dedupe_key = 'de la cruz|01|1995|male'"
                ).fetchone()[0],
            )

    def test_curation_drilldowns_are_active_batch_scoped_and_auditable(self):
        batch_a = self._process(self.event_a)
        self._process(self.event_b)
        with self.app.app_context():
            db = get_db()
            curated_id = db.execute(
                "SELECT id FROM curated_registrants WHERE batch_id = ? ORDER BY id LIMIT 1",
                (batch_a,),
            ).fetchone()[0]
            satellite_id = db.execute(
                "SELECT id FROM satellites WHERE batch_id = ? AND name = 'CCF Eastwood'",
                (batch_a,),
            ).fetchone()[0]
            detail = curated_registrant_detail(db, batch_a, curated_id)
            self.assertTrue(detail["source_registrations"])
            self.assertNotIn("email", detail["source_registrations"][0])
            variation = satellite_curation_detail(db, batch_a, satellite_id)
            self.assertEqual("CCF Eastwood", variation["satellite"]["name"])
            self.assertEqual("Eastwood", variation["source_variations"][0]["source_value"])

        client = self.app.test_client()
        self.assertEqual(
            200,
            client.get("/events/{}/data-quality/curation/registrants/{}".format(self.event_a, curated_id)).status_code,
        )
        self.assertEqual(
            404,
            client.get("/events/{}/data-quality/curation/registrants/{}".format(self.event_b, curated_id)).status_code,
        )
        page = client.get("/events/{}/data-quality".format(self.event_a))
        self.assertIn(b"Registrant Curation", page.data)
        self.assertIn(b"Raw Registrations", page.data)
        self.assertIn(b"Unique Registrants", page.data)
        self.assertIn(b"Satellite Curation", page.data)
        self.assertIn(b"curation_quality.js", page.data)

    def test_curation_scope_guards_and_batch_delete_cascade(self):
        batch_a = self._process(self.event_a)
        batch_b = self._process(self.event_b)
        with self.app.app_context():
            db = get_db()
            curated_a = db.execute(
                "SELECT id FROM curated_registrants WHERE batch_id = ? LIMIT 1",
                (batch_a,),
            ).fetchone()[0]
            satellite_b = db.execute(
                "SELECT id FROM satellites WHERE batch_id = ? LIMIT 1",
                (batch_b,),
            ).fetchone()[0]
            with self.assertRaises(DBAPIError):
                db.execute(
                    """
                    INSERT INTO curated_registrant_satellites (
                        event_id, batch_id, curated_registrant_id, satellite_id
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (self.event_a, batch_a, curated_a, satellite_b),
                )
            db.rollback()

            db.execute("DELETE FROM import_batches WHERE id = ?", (batch_b,))
            db.commit()
            for table in (
                "registrants", "curated_registrants", "curated_registrant_sources",
                "satellites", "satellite_source_variations",
                "curated_registrant_satellites",
            ):
                self.assertEqual(
                    0,
                    db.execute(
                        "SELECT COUNT(*) FROM {} WHERE batch_id = ?".format(table),
                        (batch_b,),
                    ).fetchone()[0],
                )
            self.assertGreater(
                db.execute(
                    "SELECT COUNT(*) FROM curated_registrants WHERE batch_id = ?",
                    (batch_a,),
                ).fetchone()[0],
                0,
            )

    def test_event_settings_validation_update_zero_and_event_isolation(self):
        client = self.app.test_client()
        first = client.post(
            "/events/{}/settings".format(self.event_a),
            data={
                "event_name": "Renamed Event A",
                "event_date": "2026-09-12",
                "participant_target": "700",
            },
        )
        self.assertEqual(302, first.status_code)
        update = client.post(
            "/events/{}/settings".format(self.event_a),
            data={"event_date": "2026-09-13", "participant_target": "0"},
        )
        self.assertEqual(302, update.status_code)
        with self.app.app_context():
            event_a = get_db().execute("SELECT * FROM events WHERE id = ?", (self.event_a,)).fetchone()
            event_b = get_db().execute("SELECT * FROM events WHERE id = ?", (self.event_b,)).fetchone()
            self.assertEqual("Renamed Event A", event_a["name"])
            self.assertEqual("Event B", event_b["name"])
            self.assertEqual("2026-09-13", event_a["event_date"])
            self.assertEqual(0, event_a["participant_target"])
            self.assertIsNone(event_b["event_date"])
            self.assertIsNone(event_b["participant_target"])
            self.assertFalse(event_dashboard_metrics(get_db(), self.event_a)["overview"]["target_configured"])

        page = client.get("/events/{}".format(self.event_a))
        self.assertIn(b'name="event_name"', page.data)
        self.assertIn(b'value="Renamed Event A"', page.data)

        for invalid_name in ("", "x" * 161):
            response = client.post(
                "/events/{}/settings".format(self.event_a),
                data={
                    "event_name": invalid_name,
                    "event_date": "2026-09-13",
                    "participant_target": "0",
                },
            )
            self.assertEqual(302, response.status_code)
            self.assertIn("configure=1#event-settings", response.headers["Location"])
        with self.app.app_context():
            event_name = get_db().execute(
                "SELECT name FROM events WHERE id = ?", (self.event_a,)
            ).fetchone()["name"]
            self.assertEqual("Renamed Event A", event_name)

        for invalid_target in ("-1", "1.5", "abc"):
            response = client.post(
                "/events/{}/settings".format(self.event_a),
                data={"event_date": "2026-09-13", "participant_target": invalid_target},
            )
            self.assertEqual(302, response.status_code)
        response = client.post(
            "/events/{}/settings".format(self.event_a),
            data={"event_date": "2026-02-30", "participant_target": "10"},
        )
        self.assertEqual(302, response.status_code)
        with self.app.app_context():
            event_a = get_db().execute("SELECT * FROM events WHERE id = ?", (self.event_a,)).fetchone()
            self.assertEqual("2026-09-13", event_a["event_date"])
            self.assertEqual(0, event_a["participant_target"])
            with self.assertRaises(DBAPIError):
                get_db().execute(
                    "UPDATE events SET participant_target = -1 WHERE id = ?", (self.event_a,)
                )

    def test_target_exceeded_never_returns_negative_remaining_slots(self):
        self._process(self.event_a)
        self.app.test_client().post(
            "/events/{}/settings".format(self.event_a),
            data={"event_date": "2025-09-05", "participant_target": "2"},
        )
        with self.app.app_context():
            overview = event_dashboard_metrics(get_db(), self.event_a)["overview"]
            self.assertEqual(250, overview["progress_percentage"])
            self.assertEqual(0, overview["remaining_slots"])
            self.assertTrue(overview["target_exceeded"])

    def test_new_event_a_batch_inactivates_only_event_a(self):
        first_a = self._process(self.event_a)
        active_b = self._process(self.event_b)
        self._write_fixture(registrant_limit=2)
        second_a = self._process(self.event_a)
        with self.app.app_context():
            statuses = {
                row["id"]: row["status"]
                for row in get_db().execute("SELECT id, status FROM import_batches")
            }
            self.assertEqual("inactive", statuses[first_a])
            self.assertEqual("active", statuses[second_a])
            self.assertEqual("active", statuses[active_b])
            self.assertEqual(active_b, active_batch(get_db(), self.event_b)["id"])

    def test_inactive_processed_batches_can_be_switched_active_again(self):
        first_batch = self._process(self.event_a)
        self._write_fixture(registrant_limit=2)
        second_batch = self._process(self.event_a)

        with self.app.app_context():
            self.assertEqual(
                2,
                event_dashboard_metrics(get_db(), self.event_a)["overview"]["participants"],
            )
        client = self.app.test_client()
        switched = client.post(
            "/events/{}/imports/{}/activate".format(self.event_a, first_batch)
        )
        self.assertEqual(302, switched.status_code)

        with self.app.app_context():
            statuses = {
                row["id"]: row["status"]
                for row in get_db().execute(
                    "SELECT id, status FROM import_batches WHERE event_id = ?",
                    (self.event_a,),
                )
            }
            self.assertEqual("active", statuses[first_batch])
            self.assertEqual("inactive", statuses[second_batch])
            self.assertEqual(first_batch, active_batch(get_db(), self.event_a)["id"])
            self.assertEqual(
                5,
                event_dashboard_metrics(get_db(), self.event_a)["overview"]["participants"],
            )

        self.assertEqual(
            404,
            client.post(
                "/events/{}/imports/{}/activate".format(self.event_b, first_batch)
            ).status_code,
        )
        page = client.get("/events/{}/imports".format(self.event_a))
        self.assertIn(b'<span class="batch-status inactive">inactive</span>', page.data)
        self.assertNotIn(b">Activate</button>", page.data)
        self.assertNotIn(b"superseded", page.data.lower())

    def test_failed_event_a_processing_keeps_both_previous_active_batches(self):
        active_a = self._process(self.event_a)
        active_b = self._process(self.event_b)
        staged = {key: (str(path), path.name) for key, path in self.paths.items()}
        validation = validate_batch(staged)
        with self.app.app_context():
            failed_batch = store_validation(get_db(), validation, self.event_a)
        self.paths["registrants"].unlink()
        with self.app.app_context():
            with self.assertRaises(FileNotFoundError):
                process_batch(get_db(), failed_batch)
            failed = get_db().execute(
                "SELECT status FROM import_batches WHERE id = ?", (failed_batch,)
            ).fetchone()
            self.assertEqual("failed", failed["status"])
            self.assertEqual(active_a, active_batch(get_db(), self.event_a)["id"])
            self.assertEqual(active_b, active_batch(get_db(), self.event_b)["id"])

    def test_existing_metrics_satellites_quality_and_privacy(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            metrics = overview_metrics(get_db(), batch_id)
            self.assertEqual(5, metrics["total_registrants"])
            self.assertEqual(4, metrics["checked_in"])
            self.assertEqual(80, metrics["attendance_rate"])
            self.assertEqual(1, metrics["ccf_main"])
            self.assertEqual(2, metrics["satellites"])
            self.assertEqual(1, metrics["non_ccf"])
            self.assertEqual(1, metrics["unknown"])
            checked = overview_metrics(get_db(), batch_id, "checked-in")
            self.assertEqual(4, checked["basis_total"])
            profile = participant_profile_metrics(get_db(), batch_id, "2025-09-05")
            self.assertEqual(5, profile["gender"]["total"])
            self.assertEqual(5, sum(item["count"] for item in profile["gender"]["items"]))
            self.assertEqual(5, sum(item["count"] for item in profile["age"]["items"]))
            self.assertEqual(1, profile["age"]["unknown"])
            satellites = satellite_metrics(get_db(), batch_id)
            self.assertEqual(["CCF Eastwood", "CCF Singapore"], [row["name"] for row in satellites["ranking"]])
            quality = {item["category"]: item["count"] for item in data_quality(get_db(), batch_id)["cards"]}
            self.assertEqual(1, quality["unknown_affiliation"])
            self.assertEqual(1, quality["contradictory_affiliation"])
            self.assertEqual(1, quality["ticket_without_registrant"])
            self.assertEqual(1, quality["buyer_without_ticket"])

        client = self.app.test_client()
        overview_page = client.get("/events/{}".format(self.event_a))
        self.assertEqual(200, overview_page.status_code)
        self.assertIn(b"Event Overview", overview_page.data)
        self.assertIn(b"Participant Profile", overview_page.data)
        self.assertIn(b"Life Stage", overview_page.data)
        self.assertIn(b"Age Distribution", overview_page.data)
        self.assertIn(b"Total Participants", overview_page.data)
        self.assertIn(b"100.0%", overview_page.data)
        self.assertNotIn(b"Checked-In Attendees", overview_page.data)
        self.assertNotIn(b"Attendance Rate", overview_page.data)
        self.assertNotIn(b"Checked In</a>", overview_page.data)
        quality_page = client.get("/events/{}/data-quality".format(self.event_a))
        self.assertEqual(200, quality_page.status_code)
        self.assertNotIn(b"test1@example.com", quality_page.data)
        self.assertNotIn(b"Test Registrant", quality_page.data)

    def test_overview_registrant_drilldown_is_scoped_and_privacy_limited(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            registrants = overview_registrants(get_db(), batch_id)
            self.assertEqual(5, len(registrants))
            self.assertEqual(
                {"CCF Main", "Local Satellite", "International Satellite", "Non-CCF", "Unknown"},
                {row["origin"] for row in registrants},
            )
            self.assertEqual("Unknown", registrants[0]["age_group"])
            self.assertNotIn("email", registrants[0])
            self.assertNotIn("mobile", registrants[0])

        client = self.app.test_client()
        overview_page = client.get("/events/{}".format(self.event_a))
        self.assertIn(b"Participant Profile", overview_page.data)

        response = client.get(
            "/events/{}/overview/registrants".format(self.event_a),
            headers={"Accept": "application/json"},
        )
        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertEqual(5, len(payload["registrants"]))
        self.assertEqual("Test Registrant", payload["registrants"][0]["name"])
        self.assertNotIn(b"@example.com", response.data)
        self.assertNotIn(b"0900", response.data)

        empty = client.get("/events/{}/overview/registrants".format(self.event_b))
        self.assertEqual([], empty.get_json()["registrants"])
        self.assertEqual(404, client.get("/events/999999/overview/registrants").status_code)

    def test_satellite_settings_foundation_preserves_and_displays_directory(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            hub_id = db.execute(
                """
                INSERT INTO satellite_hubs (
                    hub_group_id, name, normalized_name
                ) VALUES (1, 'East Metro', 'east metro')
                """
            ).lastrowid
            db.execute(
                """
                UPDATE satellite_directory SET hub_id = ?
                WHERE normalized_name = 'ccf eastwood'
                """,
                (hub_id,),
            )
            db.commit()
            self.assertEqual(
                3, db.execute("SELECT COUNT(*) FROM satellite_directory").fetchone()[0]
            )
            self.assertEqual(
                0,
                db.execute(
                    "SELECT COUNT(*) FROM satellites WHERE batch_id = ? "
                    "AND directory_id IS NULL",
                    (batch_id,),
                ).fetchone()[0],
            )

        client = self.app.test_client()
        satellites_page = client.get("/events/{}/satellites".format(self.event_a))
        self.assertEqual(200, satellites_page.status_code)
        self.assertIn(b"Settings", satellites_page.data)
        self.assertIn(b"/satellites/settings?event_id=", satellites_page.data)

        settings = client.get(
            "/satellites/settings", query_string={"event_id": self.event_a}
        )
        self.assertEqual(200, settings.status_code)
        self.assertIn(b"Within Metro Manila Hubs", settings.data)
        self.assertIn(b"Outside Metro Manila Hubs", settings.data)
        self.assertIn(b"East Metro", settings.data)
        self.assertIn(b"CCF Eastwood", settings.data)
        self.assertIn(b"<dt>Satellites</dt>", settings.data)
        self.assertNotIn(b"<dt>Hub Groups</dt>", settings.data)
        self.assertNotIn(b"Preserved Current Data", settings.data)
        self.assertNotIn(b"Awaiting Hub Assignment", settings.data)

    def test_canonical_satellite_analytics_use_hierarchy_and_additive_associations(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            east_hub = db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (1, 'Metro East', 'metro east')
                """
            ).lastrowid
            international_hub = db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (2, 'International', 'international')
                """
            ).lastrowid
            eastwood = db.execute(
                "SELECT id FROM satellite_directory WHERE normalized_name = 'ccf eastwood'"
            ).fetchone()[0]
            singapore = db.execute(
                "SELECT id FROM satellite_directory WHERE normalized_name = 'ccf singapore'"
            ).fetchone()[0]
            db.execute(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                (east_hub, eastwood),
            )
            db.execute(
                "UPDATE satellite_directory SET hub_id = ? WHERE id = ?",
                (international_hub, singapore),
            )

            imported = {
                row["normalized_name"]: row
                for row in db.execute(
                    "SELECT id, normalized_name FROM satellites WHERE batch_id = ?",
                    (batch_id,),
                ).fetchall()
            }
            eastwood_person = db.execute(
                """
                SELECT curated_registrant_id FROM curated_registrant_satellites
                WHERE satellite_id = ?
                """,
                (imported["ccf eastwood"]["id"],),
            ).fetchone()[0]
            # One person belongs to two Satellites. The Hub distribution must
            # count two additive associations while the KPI remains distinct.
            db.execute(
                """
                INSERT INTO curated_registrant_satellites (
                    event_id, batch_id, curated_registrant_id, satellite_id
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    self.event_a,
                    batch_id,
                    eastwood_person,
                    imported["ccf singapore"]["id"],
                ),
            )
            unresolved = db.execute(
                """
                INSERT INTO satellites (
                    event_id, batch_id, name, normalized_name, affiliation,
                    source_record_count
                ) VALUES (?, ?, 'Mystery Satellite', 'mystery satellite',
                          'Local Satellite', 999)
                """,
                (self.event_a, batch_id),
            ).lastrowid
            db.execute(
                """
                INSERT INTO curated_registrant_satellites (
                    event_id, batch_id, curated_registrant_id, satellite_id
                ) VALUES (?, ?, ?, ?)
                """,
                (self.event_a, batch_id, eastwood_person, unresolved),
            )
            db.commit()

            metrics = canonical_satellite_metrics(db, batch_id)
            self.assertEqual(metrics, satellite_metrics(db, batch_id)["canonical"])
            within = canonical_satellite_metrics(db, batch_id, group_id=1)
            searched = canonical_satellite_metrics(db, batch_id, query="R-2")
            needs_mapping = canonical_satellite_metrics(
                db, batch_id, link_status="needs_mapping"
            )

        self.assertEqual(self.event_a, metrics["event_id"])
        self.assertEqual(2, metrics["linked_registrants"])
        self.assertEqual(2, metrics["hubs_represented"])
        self.assertEqual(2, metrics["satellites_represented"])
        self.assertEqual(3, metrics["association_count"])
        # The fixture's canonical CCF Main entry also has no Hub, alongside the
        # deliberately unlinked imported evidence added above.
        self.assertEqual(2, metrics["needs_mapping_satellite_records"])
        self.assertEqual(2, metrics["unassigned_registrant_count"])
        self.assertEqual(4, metrics["needs_mapping"])
        self.assertEqual(4, metrics["needs_mapping_registrants"])
        self.assertEqual(2, metrics["needs_mapping_associations"])
        self.assertEqual(
            ["Within Metro Manila Hubs", "Outside Metro Manila Hubs"],
            [group["name"] for group in metrics["hub_groups"]],
        )
        self.assertEqual(3, sum(hub["associations"] for hub in metrics["hubs"]))
        self.assertAlmostEqual(
            100,
            sum(hub["percentage"] for hub in metrics["hub_distribution"]),
        )
        self.assertEqual("CCF Singapore", metrics["ranking"][0]["name"])
        self.assertEqual(2, metrics["ranking"][0]["registrants"])
        mystery = next(
            item
            for item in metrics["needs_mapping_records"]
            if item["source_name"] == "Mystery Satellite"
        )
        self.assertEqual("satellite_not_configured", mystery["reason"])
        self.assertEqual("Satellite Not Configured", mystery["status"])
        self.assertEqual(999, mystery["source_record_count"])
        self.assertNotEqual(
            mystery["source_record_count"],
            mystery["registrants"],
        )
        self.assertEqual(["CCF Eastwood"], [item["name"] for item in within["ranking"]])
        self.assertEqual(1, within["association_count"])
        self.assertEqual(
            {"CCF Eastwood", "CCF Singapore"},
            {item["name"] for item in searched["ranking"]},
        )
        self.assertEqual(0, needs_mapping["association_count"])
        self.assertEqual(4, needs_mapping["needs_mapping"])

        page = self.app.test_client().get("/events/{}/satellites".format(self.event_a))
        self.assertEqual(200, page.status_code)
        for marker in (
            b"Satellite Overview",
            b"Linked Registrants",
            b"Hubs Represented",
            b"Satellites Represented",
            b"Needs Mapping",
            b"Review Needs Mapping",
            b"Satellite Not Configured",
            b"Source Rows",
            b"Satellites by Registrants",
            b"Associations by Hub",
            b"Satellite Ranking",
            b"Satellite Directory Distribution",
            b'name="roster_satellite"',
            b'name="roster_q"',
            b"data-satellite-hierarchy",
            b"View registrants",
            b"Within Metro Manila",
            b"Outside Metro Manila",
            b"data-satellite-filters",
            b"satellites.js",
        ):
            self.assertIn(marker, page.data)
        self.assertNotIn(b"Unique Checked In", page.data)
        self.assertNotIn(b"Attendance Rate", page.data)
        self.assertNotIn(b"Local Satellites", page.data)

        filtered_page = self.app.test_client().get(
            "/events/{}/satellites".format(self.event_a),
            query_string={"group": 1, "hub": east_hub, "q": "R-2"},
        )
        self.assertEqual(200, filtered_page.status_code)
        self.assertIn(b"Active filters", filtered_page.data)
        self.assertIn(b"Metro East", filtered_page.data)
        self.assertIn(b"CCF Eastwood", filtered_page.data)

        roster = self.app.test_client().get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={"satellite": eastwood, "q": "R-2"},
        )
        self.assertEqual(200, roster.status_code)
        self.assertIn(b"Metro East", roster.data)
        self.assertIn(b"Within Metro Manila Hubs", roster.data)
        self.assertIn(b"R-2", roster.data)
        self.assertIn(b"Linked", roster.data)
        self.assertNotIn(b"Check-In", roster.data)
        self.assertNotIn(b"test2@example.com", roster.data)
        self.assertNotIn(b"0900", roster.data)

        preserved = self.app.test_client().get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={
                "satellite": eastwood,
                "return_to": "/events/{}/satellites?group=1#satellite-ranking-table".format(
                    self.event_a
                ),
            },
        )
        self.assertIn(b"?group=1#satellite-ranking-table", preserved.data)
        unsafe_return = self.app.test_client().get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={
                "satellite": eastwood,
                "return_to": "https://attacker.example/steal",
            },
        )
        self.assertNotIn(b"attacker.example", unsafe_return.data)
        self.assertIn(b"#satellite-ranking-table", unsafe_return.data)

        empty_event = self.app.test_client().get(
            "/events/{}/satellites".format(self.event_b)
        )
        self.assertEqual(200, empty_event.status_code)
        self.assertIn(b"No active dataset for this event", empty_event.data)
        self.assertNotIn(b"data-satellite-filters", empty_event.data)
        self.assertNotIn(b"conic-gradient", empty_event.data)

        other_batch = self._process(self.event_b)
        with self.app.app_context():
            other_metrics = canonical_satellite_metrics(get_db(), other_batch)
        self.assertEqual(self.event_b, other_metrics["event_id"])
        self.assertNotIn(
            "Mystery Satellite",
            [item["source_name"] for item in other_metrics["needs_mapping_records"]],
        )

    def test_canonical_ranking_and_roster_are_server_paginated(self):
        batch_id = self._process(self.event_a)
        rows = []
        for number in range(30):
            rows.append(
                (
                    batch_id,
                    "page-source-{}".format(number),
                    "R-PAGE-{:03d}".format(number),
                    "T-PAGE-{:03d}".format(number),
                    "Paged",
                    "Registrant {:03d}".format(number),
                    "Eastwood",
                )
            )
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO registrants (
                    batch_id, source_id, registration_code, ticket_code,
                    first_name, last_name, affiliation, satellite_name,
                    registration_type, ticket_matched, checked_in
                ) VALUES (?, ?, ?, ?, ?, ?, 'Local Satellite', ?, 'participant', 1, 0)
                """,
                rows,
            )
            rebuild_batch_curation(db, batch_id)
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            hub_id = db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (1, 'Metro East', 'metro east')
                """
            ).lastrowid
            db.execute(
                "UPDATE satellite_directory SET hub_id = ?",
                (hub_id,),
            )
            eastwood = db.execute(
                "SELECT id FROM satellite_directory WHERE normalized_name = 'ccf eastwood'"
            ).fetchone()[0]
            db.commit()

            roster = satellite_registrants(
                db, batch_id, eastwood, page=2, per_page=25
            )
            searched = satellite_registrants(
                db, batch_id, eastwood, query="R-PAGE-029"
            )
            ranking = canonical_satellite_metrics(
                db,
                batch_id,
                sort="satellite",
                direction="asc",
                page=1,
                per_page=10,
            )

        self.assertEqual(31, roster["registrants"])
        self.assertEqual(31, roster["pagination"]["total"])
        self.assertEqual(2, roster["pagination"]["page"])
        self.assertEqual(6, len(roster["participants"]))
        self.assertEqual(1, searched["pagination"]["total"])
        self.assertEqual("R-PAGE-029", searched["participants"][0]["registration_id"])
        self.assertGreaterEqual(ranking["ranking_pagination"]["total"], 3)
        self.assertEqual("satellite", ranking["sort"])

        page = self.app.test_client().get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={"satellite": eastwood, "page": 2, "per_page": 25},
        )
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Showing 26\xe2\x80\x9331 of 31 registrants", page.data)
        self.assertNotIn(b"@example.com", page.data)

    def test_satellite_settings_bulk_delete_is_atomic_and_hub_scoped(self):
        with self.app.app_context():
            db = get_db()
            group_id = db.execute(
                "INSERT INTO hub_groups (code, name, sort_order) "
                "VALUES ('within_metro_manila', 'Metro Manila', 1)"
            ).lastrowid
            hub_ids = [db.execute(
                "INSERT INTO satellite_hubs (hub_group_id, name, normalized_name) "
                "VALUES (?, ?, ?)", (group_id, name, name.lower())
            ).lastrowid for name in ("East", "West")]
            satellite_ids = [db.execute(
                "INSERT INTO satellite_directory (hub_id, name, normalized_name) "
                "VALUES (?, ?, ?)", (hub_ids[owner], name, name.lower())
            ).lastrowid for owner, name in ((0, "First"), (0, "Second"), (1, "Other"))]
            participant_id = db.execute(
                "INSERT INTO attestation_participants (event_id) VALUES (?)",
                (self.event_b,),
            ).lastrowid
            db.execute(
                "INSERT INTO event_registrant_satellites "
                "(event_id, attestation_participant_id, directory_id, assignment_source) "
                "VALUES (?, ?, ?, 'manual')",
                (self.event_b, participant_id, satellite_ids[1]),
            )
            db.commit()
        client = self.app.test_client()
        url = "/satellites/settings/hubs/{}/satellites/delete".format(hub_ids[0])
        page = client.get("/satellites/settings", query_string={"event_id": self.event_a})
        self.assertIn(b"data-satellite-select-all", page.data)
        self.assertIn(b"data-bulk-delete-satellites", page.data)
        for selection, message in (
            ([], b"Select at least one"),
            (["invalid"], b"Select a valid Satellite"),
            ([satellite_ids[0], satellite_ids[2]], b"selected Satellites have changed"),
            ([satellite_ids[0], 99999999], b"selected Satellites have changed"),
            (satellite_ids[:2], b"has assigned registrants"),
        ):
            response = client.post(url, data={
                "event_id": self.event_a, "satellite_ids": selection,
            }, follow_redirects=True)
            self.assertEqual(200, response.status_code)
            self.assertIn(message, response.data)
            with self.app.app_context():
                self.assertEqual(3, get_db().execute(
                    "SELECT COUNT(*) total FROM satellite_directory"
                ).fetchone()["total"])
        with self.app.app_context():
            db = get_db()
            db.execute("DELETE FROM event_registrant_satellites")
            db.commit()
        response = client.post(url, data={
            "event_id": self.event_a,
            "satellite_ids": [satellite_ids[0], satellite_ids[0], satellite_ids[1]],
        }, follow_redirects=True)
        self.assertIn(b"Deleted 2 Satellites", response.data)
        with self.app.app_context():
            rows = get_db().execute("SELECT id FROM satellite_directory").fetchall()
            self.assertEqual([satellite_ids[2]], [row["id"] for row in rows])
        with patch("app.auth.can_manage_satellite_settings", return_value=False):
            self.assertEqual(403, client.post(url, data={
                "satellite_ids": [satellite_ids[2]],
            }).status_code)

    def test_satellite_settings_individual_hub_and_satellite_management(self):
        self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            db.commit()

        client = self.app.test_client()
        context = {"event_id": self.event_a}
        created = client.post(
            "/satellites/settings/hubs",
            data={**context, "hub_group_id": 1, "name": " East Metro "},
            follow_redirects=True,
        )
        self.assertIn(b"East Metro", created.data)
        self.assertIn(b"created", created.data)
        client.post(
            "/satellites/settings/hubs",
            data={**context, "hub_group_id": 2, "name": "CALABARZON"},
        )
        duplicate = client.post(
            "/satellites/settings/hubs",
            data={**context, "hub_group_id": 1, "name": "east metro"},
            follow_redirects=True,
        )
        self.assertIn(b"already exists", duplicate.data)
        blank = client.post(
            "/satellites/settings/hubs",
            data={**context, "hub_group_id": 1, "name": "   "},
            follow_redirects=True,
        )
        self.assertIn(b"Hub Name is required", blank.data)

        with self.app.app_context():
            db = get_db()
            east_hub = db.execute(
                "SELECT id FROM satellite_hubs WHERE normalized_name = 'east metro'"
            ).fetchone()[0]
            calabarzon_hub = db.execute(
                "SELECT id FROM satellite_hubs WHERE normalized_name = 'calabarzon'"
            ).fetchone()[0]

        added = client.post(
            "/satellites/settings/satellites",
            data={**context, "hub_id": east_hub, "name": "B1G Antipolo"},
            follow_redirects=True,
        )
        self.assertIn(b"B1G Antipolo", added.data)
        self.assertIn(b"created", added.data)
        duplicate = client.post(
            "/satellites/settings/satellites",
            data={**context, "hub_id": east_hub, "name": " b1g antipolo "},
            follow_redirects=True,
        )
        self.assertIn(b"already exists", duplicate.data)
        invalid_hub = client.post(
            "/satellites/settings/satellites",
            data={**context, "hub_id": 999999, "name": "B1G Missing Hub"},
            follow_redirects=True,
        )
        self.assertIn(b"Select a valid Hub", invalid_hub.data)

        # The documented uniqueness boundary is one Hub, so the same display
        # name can exist under a different Hub.
        client.post(
            "/satellites/settings/satellites",
            data={**context, "hub_id": calabarzon_hub, "name": "B1G Antipolo"},
        )
        with self.app.app_context():
            db = get_db()
            entries = db.execute(
                """
                SELECT id, hub_id FROM satellite_directory
                WHERE normalized_name = 'b1g antipolo' ORDER BY id
                """
            ).fetchall()
            self.assertEqual(2, len(entries))
            moved_satellite_id = entries[1]["id"]

        moved = client.post(
            "/satellites/settings/satellites/{}".format(moved_satellite_id),
            data={**context, "hub_id": east_hub, "name": "B1G Cainta"},
            follow_redirects=True,
        )
        self.assertIn(b"B1G Cainta", moved.data)
        self.assertIn(b"updated", moved.data)

        moved_hub = client.post(
            "/satellites/settings/hubs/{}".format(east_hub),
            data={
                **context,
                "hub_group_id": 2,
                "name": "Metro East",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Metro East", moved_hub.data)
        self.assertIn(b"updated", moved_hub.data)
        self.assertIn(b"B1G Antipolo", moved_hub.data)
        self.assertIn(b"B1G Cainta", moved_hub.data)
        with self.app.app_context():
            db = get_db()
            hub = db.execute(
                "SELECT hub_group_id, name FROM satellite_hubs WHERE id = ?",
                (east_hub,),
            ).fetchone()
            self.assertEqual(2, hub["hub_group_id"])
            self.assertEqual("Metro East", hub["name"])
            self.assertEqual(
                2,
                db.execute(
                    "SELECT COUNT(*) FROM satellite_directory WHERE hub_id = ?",
                    (east_hub,),
                ).fetchone()[0],
            )

    def test_satellite_settings_directory_csv_export_and_import_round_trip(self):
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            hub_id = db.execute(
                """
                INSERT INTO satellite_hubs
                    (hub_group_id, name, normalized_name)
                VALUES (1, 'Metro East', 'metro east')
                """
            ).lastrowid
            db.execute(
                """
                INSERT INTO satellite_directory (hub_id, name, normalized_name)
                VALUES (?, 'B1G Eastwood', 'b1g eastwood')
                """,
                (hub_id,),
            )
            db.execute(
                """
                INSERT INTO satellite_hubs
                    (hub_group_id, name, normalized_name)
                VALUES (2, 'Empty Hub', 'empty hub')
                """
            )
            db.commit()

        client = self.app.test_client()
        page = client.get("/satellites/settings")
        self.assertIn(b"Export CSV", page.data)
        self.assertIn(b"Import CSV", page.data)
        self.assertIn(b'data-directory-import-dialog', page.data)
        for settings_view in ("directory", "registrants", "targets"):
            with self.subTest(settings_view=settings_view):
                event_page = client.get(
                    "/satellites/settings",
                    query_string={"event_id": self.event_a, "view": settings_view},
                )
                self.assertIn(b"Export CSV", event_page.data)
                self.assertIn(b"Import CSV", event_page.data)

        exported = client.get("/satellites/settings/directory/export.csv")
        self.assertEqual(200, exported.status_code)
        self.assertEqual("text/csv; charset=utf-8", exported.content_type)
        self.assertIn(
            "attachment; filename=satellite-directory-",
            exported.headers["Content-Disposition"],
        )
        csv_rows = list(
            csv.DictReader(io.StringIO(exported.data.decode("utf-8-sig")))
        )
        self.assertEqual(
            ["Hub Group Code", "Hub Group", "Hub", "Satellite"],
            list(csv_rows[0]),
        )
        self.assertIn(
            {
                "Hub Group Code": "within_metro_manila",
                "Hub Group": "Within Metro Manila Hubs",
                "Hub": "Metro East",
                "Satellite": "B1G Eastwood",
            },
            csv_rows,
        )
        self.assertTrue(
            any(row["Hub"] == "Empty Hub" and not row["Satellite"] for row in csv_rows)
        )

        imported_csv = (
            "Hub Group,Hub,Satellite\n"
            "Within Metro Manila Hubs,Metro East,B1G Eastwood\n"
            "Outside Metro Manila Hubs,North Luzon,B1G Baguio\n"
            "Outside Metro Manila Hubs,North Luzon,B1G La Trinidad\n"
            "Outside Metro Manila Hubs,Hub Without Satellite,\n"
        ).encode()
        imported = client.post(
            "/satellites/settings/directory/import",
            data={
                "event_id": str(self.event_a),
                "directory_file": (io.BytesIO(imported_csv), "directory.csv"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(200, imported.status_code)
        self.assertIn(b"created 2 Hubs and 2 Satellites", imported.data)
        self.assertIn(b"Skipped 1 existing Hub and 1 existing Satellite", imported.data)
        with self.app.app_context():
            db = get_db()
            self.assertEqual(
                4, db.execute("SELECT COUNT(*) FROM satellite_hubs").fetchone()[0]
            )
            self.assertEqual(
                3,
                db.execute("SELECT COUNT(*) FROM satellite_directory").fetchone()[0],
            )

        repeated = client.post(
            "/satellites/settings/directory/import",
            data={"directory_file": (io.BytesIO(imported_csv), "directory.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"created 0 Hubs and 0 Satellites", repeated.data)

    def test_satellite_settings_directory_csv_import_is_atomic_on_invalid_row(self):
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            db.commit()

        response = self.app.test_client().post(
            "/satellites/settings/directory/import",
            data={
                "directory_file": (
                    io.BytesIO(
                        b"Hub Group Code,Hub,Satellite\n"
                        b"within_metro_manila,Valid Hub,Valid Satellite\n"
                        b"unknown_group,Invalid Hub,Invalid Satellite\n"
                    ),
                    "directory.csv",
                )
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"Row 3 has an unknown Hub Group", response.data)
        with self.app.app_context():
            self.assertEqual(
                0,
                get_db().execute("SELECT COUNT(*) FROM satellite_hubs").fetchone()[0],
            )

    def test_satellite_settings_bulk_review_and_confirm_creates_individual_rows(self):
        self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (2, 'CALABARZON', 'calabarzon')
                """
            )
            db.commit()

        client = self.app.test_client()
        context = {"event_id": self.event_a}
        hub_values = "CALABARZON\nBicol, Visayas\tMindanao\nbicol"
        review = client.post(
            "/satellites/settings/bulk/hubs/review",
            data={**context, "hub_group_id": 2, "values": hub_values},
        )
        self.assertEqual(200, review.status_code)
        self.assertIn(b'data-bulk-review-kind="hub"', review.data)
        self.assertIn(b"Edit Paste", review.data)
        self.assertIn(b'data-bulk-hub-url="/satellites/settings/bulk/hubs/review"', review.data)
        self.assertIn(b">5</strong> Detected", review.data)
        self.assertIn(b">3</strong> New", review.data)
        self.assertIn(b">2</strong> Existing", review.data)
        self.assertIn(b"Already exists", review.data)
        with self.app.app_context():
            self.assertEqual(
                1,
                get_db().execute(
                    "SELECT COUNT(*) FROM satellite_hubs WHERE hub_group_id = 2"
                ).fetchone()[0],
            )

        confirmed = client.post(
            "/satellites/settings/bulk/hubs/confirm",
            data={
                **context,
                "hub_group_id": 2,
                "values": [
                    "CALABARZON", "Bicol", "Visayas", "Mindanao", "bicol"
                ],
            },
            follow_redirects=True,
        )
        self.assertEqual(200, confirmed.status_code)
        self.assertIn(b"Created 3 Hubs", confirmed.data)
        self.assertIn(b"Skipped 2 duplicates", confirmed.data)
        with self.app.app_context():
            db = get_db()
            hubs = db.execute(
                """
                SELECT id, name FROM satellite_hubs
                WHERE hub_group_id = 2 ORDER BY normalized_name
                """
            ).fetchall()
            self.assertEqual(
                ["Bicol", "CALABARZON", "Mindanao", "Visayas"],
                [row["name"] for row in hubs],
            )
            bicol_hub = next(row["id"] for row in hubs if row["name"] == "Bicol")
            db.execute(
                """
                INSERT INTO satellite_directory (hub_id, name, normalized_name)
                VALUES (?, 'B1G Naga', 'b1g naga')
                """,
                (bicol_hub,),
            )
            db.commit()

        satellite_values = (
            "B1G Naga\nB1G Legazpi, B1G Sorsogon\tB1G Masbate\nb1g legazpi"
        )
        satellite_review = client.post(
            "/satellites/settings/bulk/satellites/review",
            data={**context, "hub_id": bicol_hub, "values": satellite_values},
        )
        self.assertEqual(200, satellite_review.status_code)
        self.assertIn(b'data-bulk-review-kind="satellite"', satellite_review.data)
        self.assertIn(b">5</strong> Detected", satellite_review.data)
        self.assertIn(b">3</strong> New", satellite_review.data)
        self.assertIn(b">2</strong> Existing", satellite_review.data)
        with self.app.app_context():
            self.assertEqual(
                1,
                get_db().execute(
                    "SELECT COUNT(*) FROM satellite_directory WHERE hub_id = ?",
                    (bicol_hub,),
                ).fetchone()[0],
            )

        satellite_confirmed = client.post(
            "/satellites/settings/bulk/satellites/confirm",
            data={
                **context,
                "hub_id": bicol_hub,
                "values": [
                    "B1G Naga",
                    "B1G Legazpi",
                    "B1G Sorsogon",
                    "B1G Masbate",
                    "b1g legazpi",
                ],
            },
            follow_redirects=True,
        )
        self.assertEqual(200, satellite_confirmed.status_code)
        self.assertIn(b"Created 3 Satellites", satellite_confirmed.data)
        self.assertIn(b"Skipped 2 duplicates", satellite_confirmed.data)
        with self.app.app_context():
            names = [
                row["name"]
                for row in get_db().execute(
                    """
                    SELECT name FROM satellite_directory
                    WHERE hub_id = ? ORDER BY normalized_name
                    """,
                    (bicol_hub,),
                )
            ]
            self.assertEqual(
                ["B1G Legazpi", "B1G Masbate", "B1G Naga", "B1G Sorsogon"],
                names,
            )
            self.assertFalse(any("," in name or "\t" in name or "\n" in name for name in names))

        empty = client.post(
            "/satellites/settings/bulk/hubs/review",
            data={**context, "hub_group_id": 2, "values": " \n\t "},
            follow_redirects=True,
        )
        self.assertIn(b"Paste at least one Hub Name", empty.data)

    def test_satellite_settings_phase4_controls_and_canonical_names_integrate(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            db.executemany(
                """
                INSERT INTO hub_groups (id, code, name, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (1, "within_metro_manila", "Within Metro Manila Hubs", 1),
                    (2, "outside_metro_manila", "Outside Metro Manila Hubs", 2),
                ],
            )
            hub_id = db.execute(
                """
                INSERT INTO satellite_hubs (hub_group_id, name, normalized_name)
                VALUES (1, 'East Metro', 'east metro')
                """
            ).lastrowid
            directory_id = db.execute(
                """
                SELECT id FROM satellite_directory
                WHERE normalized_name = 'ccf eastwood'
                """
            ).fetchone()[0]
            db.commit()

        client = self.app.test_client()
        updated = client.post(
            "/satellites/settings/satellites/{}".format(directory_id),
            data={
                "event_id": self.event_a,
                "hub_id": hub_id,
                "name": "B1G Eastwood Central",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, updated.status_code)
        self.assertIn(b"B1G Eastwood Central", updated.data)
        for marker in (
            b"data-settings-search",
            b"data-settings-group-filter",
            b'data-group-code="within_metro_manila"',
            b"data-hub-group",
            b"satellite-hub-table",
            b"data-open-satellite-explorer",
            b"data-satellite-explorer",
            b"data-explorer-breadcrumb",
            b"Add Records",
            b"data-settings-record-modal",
            b"data-settings-record-form",
            b"data-settings-edit-drawer",
            b"data-settings-edit-open",
            b'data-kind="hub"',
            b'data-kind="satellite"',
            b"satellite_settings.js",
        ):
            self.assertIn(marker, updated.data)
        self.assertNotIn(b"data-settings-group-modal", updated.data)
        self.assertNotIn(b"View Details", updated.data)
        self.assertNotIn(b"Fixed Hub Group", updated.data)
        self.assertNotIn(b"satellite-add-editor", updated.data)

        with self.app.app_context():
            db = get_db()
            metrics = satellite_metrics(db, batch_id, query="Eastwood Central")
            self.assertEqual(1, metrics["pagination"]["total"])
            self.assertEqual("B1G Eastwood Central", metrics["ranking"][0]["name"])
            self.assertNotIn(
                "CCF Eastwood",
                [row["name"] for row in satellite_metrics(db, batch_id)["ranking"]],
            )
            registrants = satellite_registrants(
                db, batch_id, "B1G Eastwood Central", "local"
            )
            self.assertIsNotNone(registrants)
            self.assertEqual("B1G Eastwood Central", registrants["satellite_name"])
            options = satellite_dataset_options(db, self.event_a, batch_id)
            self.assertIn("B1G Eastwood Central", [row["name"] for row in options])
            curation = curation_quality(db, batch_id)
            self.assertIn(
                "B1G Eastwood Central",
                [row["name"] for row in curation["satellites"]],
            )

        script = (ROOT / "app/static/satellite_settings.js").read_text()
        self.assertIn("applyFilters", script)
        self.assertIn("showModal", script)
        self.assertIn("configureCreateForm", script)
        self.assertIn("parseBulkValues", script)
        self.assertIn("window.confirm", script)
        self.assertIn("Move ${kind", script)
        self.assertNotIn('window.confirm("Are you sure?")', script)
        self.assertIn('form.setAttribute("aria-busy", "true")', script)

    def test_satellite_search_scope_pagination_and_sorting(self):
        batch_id = self._process(self.event_a)
        self._add_satellite_ranking_fixture(batch_id)

        with self.app.app_context():
            default = satellite_metrics(get_db(), batch_id)
            self.assertEqual(19, default["registrants"])
            self.assertEqual(16, default["pagination"]["total"])
            self.assertEqual(10, len(default["ranking"]))
            self.assertEqual(["CCF Alpha Hub", "CCF Beta Hub"], [
                row["name"] for row in default["ranking"][:2]
            ])

            searched = satellite_metrics(
                get_db(), batch_id, query="SITE", page=2, per_page=10,
                sort="name", direction="asc",
            )
            self.assertEqual(12, searched["pagination"]["total"])
            self.assertEqual(2, searched["pagination"]["page"])
            self.assertEqual(2, len(searched["ranking"]))
            self.assertEqual(11, searched["ranking"][0]["rank"])

            participant_search = satellite_metrics(
                get_db(), batch_id, query="test registrant",
            )
            self.assertEqual(
                {"CCF Eastwood", "CCF Singapore"},
                {row["name"] for row in participant_search["ranking"]},
            )

            international = satellite_metrics(get_db(), batch_id, scope="international")
            self.assertEqual(1, international["pagination"]["total"])
            self.assertEqual("International", international["ranking"][0]["scope"])
            # Page filters never change the five overall summary totals.
            self.assertEqual(default["registrants"], international["registrants"])

            dashboard_first = dashboard_satellite_metrics(
                get_db(), self.event_a, batch_id
            )
            dashboard_second = dashboard_satellite_metrics(
                get_db(), self.event_a, batch_id, page=2
            )
            dashboard_search = dashboard_satellite_metrics(
                get_db(), self.event_a, batch_id, query="site", page=2
            )
            # Includes represented canonical Satellites with zero participants.
            self.assertEqual(17, dashboard_first["pagination"]["total"])
            self.assertEqual(10, dashboard_first["pagination"]["per_page"])
            self.assertEqual(10, len(dashboard_first["rows"]))
            self.assertEqual(7, len(dashboard_second["rows"]))
            self.assertEqual(12, dashboard_search["pagination"]["total"])
            self.assertEqual(2, len(dashboard_search["rows"]))

            attendance = satellite_metrics(
                get_db(), batch_id, sort="attendance_rate", direction="asc",
            )
            self.assertEqual("CCF Beta Hub", attendance["ranking"][0]["name"])
            self.assertEqual(0, attendance["ranking"][0]["attendance_rate"])

        client = self.app.test_client()
        response = client.get(
            "/events/{}/satellites?scope=local&q=site&page=2&per_page=10"
            "&sort=name&direction=asc".format(self.event_a)
        )
        self.assertEqual(200, response.status_code)
        self.assertIn(b'value="site"', response.data)
        self.assertIn(b"q=site", response.data)
        self.assertIn(b"Linked Registrants", response.data)
        self.assertIn(b"Needs Mapping", response.data)
        self.assertIn(b"Satellites by Registrants", response.data)
        self.assertIn(b"Associations by Hub", response.data)
        self.assertEqual(len(HUB_CHART_COLORS), len(set(HUB_CHART_COLORS)))
        self.assertEqual(("#2563eb", "#f97316"), HUB_CHART_COLORS[:2])
        self.assertNotIn(b"test1@example.com", response.data)

        ranking = client.get("/events/{}/satellites".format(self.event_a))
        self.assertIn(b"data-satellite-filters", ranking.data)
        self.assertIn(b"data-group-filter", ranking.data)
        self.assertIn(b"data-hub-filter", ranking.data)
        self.assertIn(b"data-satellite-filter", ranking.data)
        self.assertNotIn(b"Unique Checked In", ranking.data)
        self.assertNotIn(b"Attendance Rate", ranking.data)
        self.assertNotIn(b"Local Satellites", ranking.data)
        self.assertIn(b"Unassigned", ranking.data)
        self.assertIn(b"<td>Test</td><td>Registrant</td>", ranking.data)
        dashboard_page = client.get("/events/{}".format(self.event_a))
        self.assertNotIn(b"data-public-dashboard-nav", dashboard_page.data)
        self.assertNotIn(b"/static/public_dashboard.js", dashboard_page.data)
        self.assertLess(
            dashboard_page.data.index(b'id="participant-profile"'),
            dashboard_page.data.index(b'id="satellite-targets"'),
        )
        self.assertIn(b'id="dashboard-satellite-reporting"', dashboard_page.data)
        self.assertIn(b"Participants by Reporting Category", dashboard_page.data)
        self.assertIn(b"International Satellites are included", dashboard_page.data)
        self.assertIn(b"Satellite Participant Ranking", dashboard_page.data)
        self.assertIn(b"satellite_page=2", dashboard_page.data)
        self.assertEqual(10, dashboard_page.data.count(b"<td><strong>CCF "))
        searched_dashboard_page = client.get(
            "/events/{}?satellite_q=site&satellite_page=2".format(self.event_a)
        )
        self.assertIn(b'value="site"', searched_dashboard_page.data)
        self.assertIn(b"Showing 11", searched_dashboard_page.data)
        styles = (ROOT / "app/static/app.css").read_text()
        self.assertIn(
            ".dashboard-satellite-reporting { margin-bottom: 20px; overflow: hidden; }",
            styles,
        )
        self.assertIn(
            "padding: 22px 24px 17px; border-bottom: 1px solid var(--b1g-border);",
            styles,
        )
        participant_page = client.get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={"name": "CCF Eastwood", "scope": "local"},
        )
        self.assertEqual(200, participant_page.status_code)
        self.assertIn(b"Test Registrant", participant_page.data)
        self.assertIn(
            b"Names and registration identifiers only; contact information is not displayed",
            participant_page.data,
        )
        self.assertIn(b"Registration ID", participant_page.data)
        self.assertIn(b"R-2", participant_page.data)
        self.assertNotIn(b"Check-In Status", participant_page.data)
        self.assertNotIn(b"Attendance Rate", participant_page.data)
        self.assertNotIn(b"test2@example.com", participant_page.data)
        self.assertNotIn(b"0900", participant_page.data)

        missing_satellite = client.get(
            "/events/{}/satellites/registrants".format(self.event_a),
            query_string={"name": "Not a Satellite", "scope": "local"},
        )
        self.assertEqual(404, missing_satellite.status_code)

        empty = client.get(
            "/events/{}/satellites?q=does-not-exist".format(self.event_a)
        )
        self.assertEqual(200, empty.status_code)
        self.assertIn(b"No linked Satellites match these filters", empty.data)
        self.assertIn(b"Clear filters", empty.data)

    def test_dashboard_satellite_table_infers_icp_child_satellites(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            baseline = dashboard_satellite_metrics(db, self.event_a, batch_id)
            outside_before = next(
                item["participants"]
                for item in baseline["categories"]
                if item["key"] == "outside_metro_manila"
            )
            group = db.execute(
                "SELECT id FROM hub_groups WHERE code = 'outside_metro_manila'"
            ).fetchone()
            if group is None:
                group_id = db.execute(
                    """
                    INSERT INTO hub_groups (code, name, sort_order)
                    VALUES ('outside_metro_manila', 'Outside Metro Manila Hubs', 1)
                    """
                ).lastrowid
            else:
                group_id = group["id"]
            hub_id = db.execute(
                """
                INSERT INTO satellite_hubs (
                    hub_group_id, name, normalized_name, is_main
                ) VALUES (?, 'ICP', 'icp', 0)
                """,
                (group_id,),
            ).lastrowid
            hong_kong_id = db.execute(
                """
                INSERT INTO satellite_directory (hub_id, name, normalized_name)
                VALUES (?, 'B1G Hong Kong', 'b1g hong kong')
                """,
                (hub_id,),
            ).lastrowid
            singapore_id = db.execute(
                """
                INSERT INTO satellite_directory (hub_id, name, normalized_name)
                VALUES (?, 'B1G Singapore', 'b1g singapore')
                """,
                (hub_id,),
            ).lastrowid
            source_locations = (
                {"Specify Home Location": "Stanley Hong Kong", "Specify Work Location": "Stanley Hong Kong"},
                {"Specify Home Location": "", "Specify Work Location": "Quezon City"},
                {"Specify Home Location": "Singapore", "Specify Work Location": "Singapore"},
                {"Specify Home Location": "Singaporr", "Specify Work Location": "Singapore"},
                {"Specify Home Location": "Singapore", "Specify Work Location": "Singapore"},
            )
            for index, source_data in enumerate(source_locations, start=1):
                db.execute(
                    """
                    INSERT INTO registrants (
                        batch_id, registration_code, ticket_code, last_name,
                        gender_raw, birth_month_raw, birth_year_raw,
                        b1g_satellite_hub_raw, affiliation, registration_type,
                        ticket_matched, checked_in, source_data_json
                    ) VALUES (?, ?, ?, ?, 'Female', 'January', '1990',
                              ' ICP ', 'Unknown', 'participant', 1, 0, ?)
                    """,
                    (
                        batch_id,
                        "R-ICP-{}".format(index),
                        "T-ICP-{}".format(index),
                        "Icp{}".format(index),
                        json.dumps(source_data),
                    ),
                )
            rebuild_batch_curation(db, batch_id)
            db.commit()
            dashboard = dashboard_satellite_metrics(
                db, self.event_a, batch_id, query="ICP"
            )

        self.assertEqual(2, dashboard["pagination"]["total"])
        self.assertEqual(
            [
                (singapore_id, "B1G Singapore", 3, "ICP", False),
                (hong_kong_id, "B1G Hong Kong", 1, "ICP", False),
            ],
            [
                (
                    row["id"], row["name"], row["participants"],
                    row["hub_name"], row["hub_only"],
                )
                for row in dashboard["rows"]
            ],
        )
        self.assertEqual(
            dashboard["participant_assignments"] + 4,
            dashboard["location_responses"],
        )
        self.assertEqual(4, dashboard["inferred_location_participants"])
        icp_chart_item = next(
            item for item in dashboard["hub_chart"] if item["name"] == "ICP"
        )
        self.assertEqual(4, icp_chart_item["associations"])
        self.assertEqual(4, dashboard["hub_association_count"])
        outside_after = next(
            item["participants"]
            for item in dashboard["categories"]
            if item["key"] == "outside_metro_manila"
        )
        self.assertEqual(outside_before + 4, outside_after)

        page = self.app.test_client().get(
            "/events/{}?satellite_q=ICP".format(self.event_a)
        )
        self.assertIn(b">B1G Hong Kong</strong>", page.data)
        self.assertIn(b">B1G Singapore</strong>", page.data)
        self.assertNotIn(b">ICP</strong>", page.data)
        self.assertNotIn(b"Satellite not specified", page.data)
        self.assertIn(b"Registrant\xe2\x80\x93Satellite Associations by Hub", page.data)
        self.assertIn(b">ICP</span><strong>4</strong>", page.data)
        self.assertIn(b"dashboard-satellite-slider-viewport", page.data)
        self.assertIn(b"Swipe to change view", page.data)
        self.assertLess(
            page.data.index(b'id="dashboard-satellite-hub-slide"'),
            page.data.index(b'id="dashboard-satellite-category-slide"'),
        )
        self.assertIn(b"participant location responses", page.data)

    def test_data_quality_filters_pagination_sorting_scope_and_privacy(self):
        batch_a = self._process(self.event_a)
        self._add_quality_fixture(batch_a)
        self._process(self.event_b)

        with self.app.app_context():
            default = data_quality(get_db(), batch_a)
            self.assertGreater(default["pagination"]["total"], 10)
            self.assertEqual(10, len(default["details"]))

            errors = data_quality(get_db(), batch_a, severity="error", per_page=50)
            self.assertTrue(errors["details"])
            self.assertTrue(all(item["severity"] == "error" for item in errors["details"]))

            category = data_quality(get_db(), batch_a, category="custom_03")
            self.assertEqual(1, category["pagination"]["total"])
            self.assertEqual("custom_03", category["details"][0]["category"])

            buyers = data_quality(get_db(), batch_a, entity="buyers", per_page=50)
            self.assertTrue(all(item["entity_type"] == "buyers" for item in buyers["details"]))

            searched = data_quality(get_db(), batch_a, query="message 04")
            self.assertEqual(1, searched["pagination"]["total"])
            self.assertEqual("custom_04", searched["details"][0]["category"])

            friendly = data_quality(get_db(), batch_a, query="Unknown church affiliation")
            self.assertEqual("unknown_affiliation", friendly["details"][0]["category"])

            sorted_counts = data_quality(
                get_db(), batch_a, sort="count", direction="desc", per_page=50,
            )
            self.assertEqual("custom_samples", sorted_counts["details"][0]["category"])
            self.assertEqual(7, sorted_counts["details"][0]["count"])
            self.assertEqual(5, len(sorted_counts["details"][0]["samples"]))

            second_page = data_quality(get_db(), batch_a, page=2, per_page=10)
            self.assertEqual(2, second_page["pagination"]["page"])
            event_b_quality = data_quality(get_db(), active_batch(get_db(), self.event_b)["id"])
            self.assertNotIn("custom_samples", {
                item["category"] for item in event_b_quality["details"]
            })

        client = self.app.test_client()
        response = client.get(
            "/events/{}/data-quality?q=Synthetic&severity=error&category=all"
            "&entity=all&page=1&per_page=10&sort=category&direction=asc".format(self.event_a)
        )
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Data Quality Summary", response.data)
        self.assertIn(b"Data Quality Issues", response.data)
        self.assertIn(b'value="Synthetic"', response.data)
        self.assertIn(b"q=Synthetic", response.data)
        self.assertIn(b"#quality-issues", response.data)
        self.assertNotIn(b"test1@example.com", response.data)
        self.assertNotIn(b"Test Registrant", response.data)

        empty_filter = client.get(
            "/events/{}/data-quality?q=does-not-exist".format(self.event_a)
        )
        self.assertIn(b"No issues match the current filters", empty_filter.data)
        self.assertIn(b"Clear filters", empty_filter.data)

        with self.app.app_context():
            clean_event = get_db().execute(
                "INSERT INTO events (name) VALUES ('Clean Event')"
            ).lastrowid
            get_db().execute(
                """
                INSERT INTO import_batches (
                    event_id, event_slug, event_name, status, active_event_id, activated_at
                ) VALUES (?, 'clean-event', 'Clean Event', 'active', ?, CURRENT_TIMESTAMP)
                """,
                (clean_event, clean_event),
            )
            get_db().commit()
        clean_page = client.get("/events/{}/data-quality".format(clean_event))
        self.assertEqual(200, clean_page.status_code)
        self.assertIn(b"No data-quality issues were recorded", clean_page.data)
        self.assertIn(b">Clean<", clean_page.data)

    def test_data_quality_curation_tables_paginate_ten_rows_independently(self):
        batch_id = self._process(self.event_a)
        self._add_satellite_ranking_fixture(batch_id)

        with self.app.app_context():
            first_page = curation_quality(get_db(), batch_id)
            satellite_pagination = first_page["pagination"]["satellites"]
            self.assertGreater(satellite_pagination["total"], 10)
            self.assertEqual(10, satellite_pagination["per_page"])
            self.assertEqual(10, len(first_page["satellites"]))
            self.assertTrue(satellite_pagination["has_next"])

            second_page = curation_quality(
                get_db(), batch_id, pages={"satellites": 2}
            )
            self.assertEqual(2, second_page["pagination"]["satellites"]["page"])
            self.assertNotEqual(
                [item["id"] for item in first_page["satellites"]],
                [item["id"] for item in second_page["satellites"]],
            )
            for metadata in first_page["pagination"].values():
                self.assertEqual(10, metadata["per_page"])

        client = self.app.test_client()
        default_page = client.get(
            "/events/{}/data-quality".format(self.event_a)
        )
        self.assertEqual(200, default_page.status_code)
        self.assertEqual(
            10, default_page.data.count(b'data-curation-kind="satellite"')
        )
        self.assertIn(b"satellite_page=2", default_page.data)
        self.assertIn(b"#satellite-curation", default_page.data)

        second_page = client.get(
            "/events/{}/data-quality?satellite_page=2".format(self.event_a)
        )
        self.assertEqual(200, second_page.status_code)
        self.assertIn(b'value="2"', second_page.data)

    def test_data_quality_summary_cards_open_scoped_filterable_issue_details(self):
        batch_a = self._process(self.event_a)
        self._process(self.event_b)
        with self.app.app_context():
            detail_rows = [
                (
                    batch_a,
                    "error" if number == 14 else "warning",
                    "unknown_affiliation",
                    "tickets" if number == 14 else "registrants",
                    3000 + number,
                    "DETAIL-{:02d}".format(number),
                    "Affiliation detail issue {:02d}.".format(number),
                )
                for number in range(15)
            ]
            get_db().executemany(
                """
                INSERT INTO validation_issues (
                    batch_id, severity, category, entity_type,
                    source_row, source_identifier, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                detail_rows,
            )
            get_db().commit()

        client = self.app.test_client()
        page = client.get("/events/{}/data-quality".format(self.event_a))
        self.assertEqual(200, page.status_code)
        self.assertEqual(8, page.data.count(b"data-quality-card"))
        self.assertIn(b"data-quality-modal", page.data)
        self.assertIn(b"data_quality.js", page.data)
        self.assertIn(
            "/events/{}/data-quality/issues".format(self.event_a).encode(),
            page.data,
        )

        endpoint = "/events/{}/data-quality/issues".format(self.event_a)
        first = client.get(
            endpoint,
            query_string={"category": "unknown_affiliation", "page": 1, "per_page": 10},
        )
        self.assertEqual(200, first.status_code)
        first_payload = first.get_json()
        self.assertGreaterEqual(first_payload["pagination"]["total"], 15)
        self.assertEqual(10, len(first_payload["issues"]))
        self.assertTrue(first_payload["pagination"]["has_next"])

        second = client.get(
            endpoint,
            query_string={"category": "unknown_affiliation", "page": 2, "per_page": 10},
        ).get_json()
        self.assertGreater(len(second["issues"]), 0)

        searched = client.get(
            endpoint,
            query_string={"category": "unknown_affiliation", "q": "detail-14"},
        ).get_json()
        self.assertEqual(1, searched["pagination"]["total"])
        self.assertEqual("DETAIL-14", searched["issues"][0]["source_identifier"])

        errors = client.get(
            endpoint,
            query_string={"category": "unknown_affiliation", "severity": "error"},
        ).get_json()
        self.assertEqual(1, errors["pagination"]["total"])
        self.assertEqual("error", errors["issues"][0]["severity"])

        tickets = client.get(
            endpoint,
            query_string={"category": "unknown_affiliation", "entity": "tickets"},
        ).get_json()
        self.assertEqual(1, tickets["pagination"]["total"])
        self.assertEqual("tickets", tickets["issues"][0]["entity_type"])

        other_event = client.get(
            "/events/{}/data-quality/issues".format(self.event_b),
            query_string={"category": "unknown_affiliation", "q": "DETAIL"},
        ).get_json()
        self.assertEqual(0, other_event["pagination"]["total"])
        self.assertNotIn("DETAIL-14", str(other_event))
        self.assertNotIn("@example.com", str(first_payload))
        self.assertNotIn("Test Registrant", str(first_payload))
        self.assertEqual(404, client.get(
            endpoint, query_string={"category": "not_a_supported_card"}
        ).status_code)

    def test_event_routes_navigation_and_empty_states(self):
        client = self.app.test_client()
        self.assertEqual(302, client.get("/").status_code)
        events_page = client.get("/events")
        self.assertEqual(200, events_page.status_code)
        self.assertIn(b"Event A", events_page.data)
        for suffix in ("", "/satellites", "/data-quality", "/imports"):
            response = client.get("/events/{}{}".format(self.event_a, suffix))
            self.assertEqual(200, response.status_code)
            self.assertIn(b"Event A", response.data)
            if suffix != "/imports":
                self.assertIn(b"No active dataset for this event", response.data)
        empty_dashboard = client.get("/events/{}/dashboard".format(self.event_a)).get_json()
        self.assertEqual(0, empty_dashboard["overview"]["participants"])
        self.assertEqual(0, empty_dashboard["overview"]["volunteers"])
        self.assertEqual(0, empty_dashboard["overview"]["total_registrations"])
        self.assertTrue(all(empty_dashboard["reconciliation"].values()))
        self.assertEqual(404, client.get("/events/999999").status_code)
        self.assertEqual(404, client.get("/events/999999/dashboard").status_code)

    def test_import_history_cannot_cross_event_boundaries(self):
        batch_a = self._process(self.event_a)
        client = self.app.test_client()
        response = client.get("/events/{}/imports?batch={}".format(self.event_b, batch_a))
        self.assertEqual(404, response.status_code)

    def test_import_history_filter_search_sort_and_pagination(self):
        with self.app.app_context():
            statuses = ("validated", "invalid", "failed", "inactive", "processing", "validating")
            batch_ids = []
            for index in range(1, 15):
                status = statuses[(index - 1) % len(statuses)]
                cursor = get_db().execute(
                    """
                    INSERT INTO import_batches (
                        event_id, event_slug, event_name, status, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        self.event_a,
                        "source-event-{}".format(index),
                        "Source Event {}".format(index),
                        status,
                        "2026-08-{:02d} 10:00:00".format(index),
                    ),
                )
                batch_id = cursor.lastrowid
                batch_ids.append(batch_id)
                for export_type, total in (("tickets", 40 + index), ("buyers", 20 + index), ("registrants", 30 + index)):
                    filename = "needle-tickets.csv" if index == 7 and export_type == "tickets" else "{}-{}.csv".format(export_type, index)
                    get_db().execute(
                        """
                        INSERT INTO import_files (
                            batch_id, export_type, filename, staged_path, status,
                            total_rows, valid_rows, detected_type
                        ) VALUES (?, ?, ?, ?, 'valid', ?, ?, ?)
                        """,
                        (batch_id, export_type, filename, "/staged/{}".format(filename), total, total, export_type),
                    )
                if status == "invalid":
                    get_db().execute(
                        """
                        INSERT INTO validation_issues (
                            batch_id, severity, category, entity_type, message
                        ) VALUES (?, 'error', 'event_mismatch', 'batch', 'Event mismatch.')
                        """,
                        (batch_id,),
                    )
            get_db().execute(
                """
                INSERT INTO import_batches (event_id, event_slug, event_name, status)
                VALUES (?, 'private-event', 'Private Other Event', 'invalid')
                """,
                (self.event_b,),
            )
            get_db().commit()

            first_page = import_history(get_db(), self.event_a)
            self.assertEqual(14, first_page["pagination"]["total"])
            self.assertEqual(10, len(first_page["batches"]))
            self.assertEqual(2, first_page["pagination"]["pages"])

            second_page = import_history(get_db(), self.event_a, page=2)
            self.assertEqual(4, len(second_page["batches"]))

            invalid = import_history(get_db(), self.event_a, status="invalid")
            self.assertTrue(invalid["batches"])
            self.assertTrue(all(row["status"] == "invalid" for row in invalid["batches"]))

            searched = import_history(get_db(), self.event_a, query="NEEDLE")
            self.assertEqual(1, searched["pagination"]["total"])
            self.assertEqual(batch_ids[6], searched["batches"][0]["id"])
            self.assertEqual(0, import_history(get_db(), self.event_a, query="Private Other Event")["pagination"]["total"])

            ascending = import_history(
                get_db(), self.event_a, per_page=25, sort="batch_id", direction="asc"
            )
            self.assertEqual(sorted(batch_ids), [row["id"] for row in ascending["batches"]])

        client = self.app.test_client()
        page = client.get(
            "/events/{}/imports?q=source&page=2&per_page=10&sort=batch_id&direction=asc".format(self.event_a)
        )
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Showing 11\xe2\x80\x9314 of 14 batches", page.data)
        self.assertIn(b"q=source", page.data)
        self.assertIn(b"sort=batch_id", page.data)
        self.assertIn(b"direction=asc", page.data)
        self.assertEqual(4, page.data.count(b">View</a>"))
        self.assertNotIn(b"Private Other Event", page.data)

        filtered = client.get(
            "/events/{}/imports?q=source&status=invalid&per_page=25".format(self.event_a)
        )
        self.assertEqual(200, filtered.status_code)
        self.assertIn(b'value="source"', filtered.data)
        self.assertIn(b'value="invalid" selected', filtered.data)
        self.assertNotIn(b'<span class="batch-status failed">', filtered.data)

        empty = client.get("/events/{}/imports?q=does-not-exist".format(self.event_a))
        self.assertEqual(200, empty.status_code)
        self.assertIn(b"No import batches match the current filters", empty.data)
        self.assertIn(b"Clear filters", empty.data)

    def test_event_mismatch_blocks_processing(self):
        with open(self.paths["buyers"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[0]["Event Name"] = "Another Event"
        write_csv(self.paths["buyers"], BUYER_FIELDS, rows)
        staged = {key: (str(path), path.name) for key, path in self.paths.items()}
        validation = validate_batch(staged)
        self.assertFalse(validation.valid)
        self.assertIn("event_mismatch", {issue.category for issue in validation.issues})
        with self.app.app_context():
            batch_id = store_validation(get_db(), validation, self.event_a)
            with self.assertRaises(ValueError):
                process_batch(get_db(), batch_id)
            self.assertEqual(
                "invalid",
                get_db().execute("SELECT status FROM import_batches WHERE id = ?", (batch_id,)).fetchone()["status"],
            )

    def test_import_processing_automatically_syncs_the_new_active_batch(self):
        from app.satellite_sync import execute_event_satellite_sync

        staged = {key: (str(path), path.name) for key, path in self.paths.items()}
        with self.app.app_context():
            batch_id = store_validation(get_db(), validate_batch(staged), self.event_a)
        client = self.app.test_client()
        with patch("app.routes.execute_event_satellite_sync", wraps=execute_event_satellite_sync) as sync:
            response = client.post("/events/{}/imports/{}/process".format(self.event_a, batch_id))
        self.assertEqual(302, response.status_code)
        self.assertEqual(1, sync.call_count)
        self.assertEqual(self.event_a, sync.call_args.args[1])
        with self.app.app_context():
            self.assertEqual(batch_id, active_batch(get_db(), self.event_a)["id"])
        with client.session_transaction() as state:
            self.assertTrue(any("Satellite sync complete" in message for _, message in state["_flashes"]))

    def test_import_sync_failure_preserves_activated_import_and_reports_retry(self):
        staged = {key: (str(path), path.name) for key, path in self.paths.items()}
        with self.app.app_context():
            batch_id = store_validation(get_db(), validate_batch(staged), self.event_a)
        client = self.app.test_client()
        with patch("app.routes.execute_event_satellite_sync", side_effect=RuntimeError("sync unavailable")):
            response = client.post("/events/{}/imports/{}/process".format(self.event_a, batch_id))
        self.assertEqual(302, response.status_code)
        with self.app.app_context():
            self.assertEqual(batch_id, active_batch(get_db(), self.event_a)["id"])
        with client.session_transaction() as state:
            self.assertTrue(any("Retry Sync Registration Satellites" in message for _, message in state["_flashes"]))

    def test_rejected_import_does_not_run_satellite_sync(self):
        batch_id = self._process(self.event_a)
        with patch("app.routes.execute_event_satellite_sync") as sync:
            response = self.app.test_client().post("/events/{}/imports/{}/process".format(self.event_a, batch_id))
        self.assertEqual(302, response.status_code)
        sync.assert_not_called()

    def test_imports_page_does_not_expose_registrant_pii(self):
        self._process(self.event_a)
        response = self.app.test_client().get("/events/{}/imports".format(self.event_a))
        self.assertEqual(200, response.status_code)
        self.assertNotIn(b"Test Registrant", response.data)
        self.assertNotIn(b"@example.com", response.data)
        self.assertNotIn(b"0900", response.data)
        self.assertNotIn(self.staging_dir.encode(), response.data)
        self.assertNotIn(b">People</span>", response.data)

    def test_wrong_export_and_control_number_validation_unchanged(self):
        result = validate_file("tickets", self.paths["buyers"].name, str(self.paths["buyers"]))
        self.assertEqual("invalid", result.status)
        self.assertIn("wrong_export_type", {issue.category for issue in result.issues})
        with open(self.paths["tickets"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[1]["Control Number"] = rows[0]["Control Number"]
        write_csv(self.paths["tickets"], TICKET_FIELDS, rows)
        result = validate_file("tickets", self.paths["tickets"].name, str(self.paths["tickets"]))
        self.assertEqual("valid", result.status)
        self.assertEqual(1, result.duplicate_records)

    def test_duplicate_authoritative_registration_identity_is_rejected(self):
        with open(self.paths["registrants"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[1]["Registration Code"] = rows[0]["Registration Code"]
        write_csv(self.paths["registrants"], REGISTRANT_FIELDS, rows)
        result = validate_file(
            "registrants", self.paths["registrants"].name, str(self.paths["registrants"])
        )
        self.assertEqual("invalid", result.status)
        self.assertEqual(1, result.duplicate_records)
        self.assertIn("duplicate_identifier", {issue.category for issue in result.issues})

    def test_b1g_registrants_header_variant_is_recognized(self):
        write_csv(
            self.paths["registrants"],
            REGISTRANT_B1G_FIELDS,
            [{
                "ID": "1", "Event Name": "B1G Event", "Event Slug": "b1g-event",
                "Registration Code": "R-1", "Ticket Code": "T-1", "Ticket Status": "Assigned",
                "First Name": "Test", "Last Name": "Registrant", "Email Address": "test@example.com",
                "Mobile Number": "0900", "Gender": "Female", "Birth Month": "January",
                "Birth Year": "1990", "B1g Satellite Hub": "Metro East",
                "B1g Satellite": "B1G Antipolo", "Specify B1g Satellite": "",
            }],
        )
        result = validate_file("registrants", self.paths["registrants"].name, str(self.paths["registrants"]))
        self.assertEqual("valid", result.status)
        self.assertEqual("registrants", result.detected_type)

    def test_regional_b1g_registrants_variant_is_normalized_and_recognized(self):
        write_csv(
            self.paths["registrants"],
            REGISTRANT_REGIONAL_B1G_FIELDS,
            [{
                "ID": "1", "Event Name": "B1G Event", "Event Slug": "b1g-event",
                "Registration Code": "R-1", "Ticket Code": "T-1", "Ticket Status": "Assigned",
                "Bg Satellite Hub": "Mindanao South", "Mindanao South Hub": "B1G Tagum",
            }],
        )
        result = validate_file("registrants", self.paths["registrants"].name, str(self.paths["registrants"]))
        self.assertEqual("valid", result.status)
        self.assertEqual("registrants", result.detected_type)
        self.assertEqual("Mindanao South", result.rows[0]["B1g Satellite Hub"])
        self.assertEqual("B1G Tagum", result.rows[0]["B1g Satellite"])
        self.assertNotIn("Bg Satellite Hub", result.rows[0])

    def test_expanded_regional_b1g_registrants_variant_is_normalized_and_recognized(self):
        rows = [
            {
                "ID": "1", "Event Name": "B1G Event", "Event Slug": "b1g-event",
                "Registration Code": "R-1", "Ticket Code": "T-1", "Ticket Status": "Assigned",
                "Bg Satellite Hub": "Metro East", "Metro East Hub": "B1G Antipolo",
            },
            {
                "ID": "2", "Event Name": "B1G Event", "Event Slug": "b1g-event",
                "Registration Code": "R-2", "Ticket Code": "T-2", "Ticket Status": "Assigned",
                "Bg Satellite Hub": "ICP", "Icp Hub": "B1G Hong Kong",
            },
        ]
        write_csv(self.paths["registrants"], REGISTRANT_EXPANDED_REGIONAL_B1G_FIELDS, rows)

        result = validate_file(
            "registrants", self.paths["registrants"].name, str(self.paths["registrants"])
        )

        self.assertEqual("valid", result.status)
        self.assertEqual("registrants", result.detected_type)
        self.assertEqual("B1G Antipolo", result.rows[0]["B1g Satellite"])
        self.assertEqual("B1G Hong Kong", result.rows[1]["B1g Satellite"])
        self.assertNotIn("Icp Hub", result.rows[1])
        self.assertEqual("B1G Hong Kong", result.rows[1]["Specify Icp Hub"])

    def test_numbered_metro_columns_preserve_distinct_answers(self):
        from app.importer import normalize_export_rows
        from app.registration_satellites import METRO_SATELLITE_FIELDS

        headers = list(REGISTRANT_EXPANDED_REGIONAL_B1G_FIELDS) + list(METRO_SATELLITE_FIELDS.values())
        for hub, column in METRO_SATELLITE_FIELDS.items():
            with self.subTest(hub=hub):
                row = dict.fromkeys(headers, "")
                row.update({"Bg Satellite Hub": hub, column: "B1G Selected"})
                # Other questions must remain separate, even when populated.
                other = next(value for value in METRO_SATELLITE_FIELDS.values() if value != column)
                row[other] = "B1G Other"
                _, normalized = normalize_export_rows(headers, [(2, row)])
                self.assertEqual("B1G Selected", normalized[0][1]["B1g Satellite"])
                self.assertEqual("B1G Other", normalized[0][1][other])

    def test_repair_missed_metro_answer_is_previewable_and_idempotent(self):
        import json
        from app.registration_satellite_repair import repair_registration_satellites

        batch_id = self._process(self.event_a)
        with self.app.app_context():
            db = get_db()
            row = dict.fromkeys(REGISTRANT_EXPANDED_REGIONAL_B1G_FIELDS, "")
            row.update({"Bg Satellite Hub": "Metro East 1", "Metro East  Hub": "B1G Binangonan"})
            db.execute(
                "UPDATE registrants SET b1g_satellite_raw = NULL, satellite_name = NULL, "
                "b1g_satellite_hub_raw = 'Metro East 1', source_data_json = ? "
                "WHERE batch_id = ? AND ticket_code = 'T-LOCAL'",
                (json.dumps(row), batch_id),
            )
            preview = repair_registration_satellites(db, batch_id)
            self.assertEqual(1, preview["recoverable_records"])
            self.assertIsNone(db.execute(
                "SELECT satellite_name FROM registrants WHERE batch_id = ? AND ticket_code = 'T-LOCAL'",
                (batch_id,),
            ).fetchone()["satellite_name"])
            self.assertEqual(1, repair_registration_satellites(db, batch_id, apply=True)["recoverable_records"])
            self.assertEqual(0, repair_registration_satellites(db, batch_id, apply=True)["recoverable_records"])
            self.assertEqual("B1G Binangonan", db.execute(
                "SELECT satellite_name FROM registrants WHERE batch_id = ? AND ticket_code = 'T-LOCAL'",
                (batch_id,),
            ).fetchone()["satellite_name"])

    def test_legacy_metro_hub_recovers_only_an_unambiguous_answer(self):
        from app.importer import normalize_export_rows
        from app.registration_satellites import METRO_SATELLITE_FIELDS

        headers = list(REGISTRANT_EXPANDED_REGIONAL_B1G_FIELDS) + list(METRO_SATELLITE_FIELDS.values())
        for second_answer, expected in (("", "B1G Binangonan"), ("B1G Other", "")):
            row = dict.fromkeys(headers, "")
            row.update({"Bg Satellite Hub": "Metro East", "Metro East  Hub": "B1G Binangonan",
                        "Metro East   Hub": second_answer})
            _, normalized = normalize_export_rows(headers, [(2, row)])
            self.assertEqual(expected, normalized[0][1]["B1g Satellite"])

    def test_regional_b1g_registrants_process_regional_satellites(self):
        base = {
            "Event Name": "Event One", "Event Slug": "event-1", "Ticket Status": "Assigned",
            "First Name": "Test", "Last Name": "Registrant", "Email Address": "test@example.com",
            "Mobile Number": "0900", "Gender": "Female", "Birth Month": "January", "Birth Year": "1990",
        }
        rows = [
            dict(base, ID="1", **{"Registration Code": "R-1", "Ticket Code": "T-MAIN", "Bg Satellite Hub": "Mindanao South", "Mindanao South Hub": "B1G Tagum"}),
            dict(base, ID="2", **{"Registration Code": "R-2", "Ticket Code": "T-LOCAL", "Bg Satellite Hub": "Mindanao North", "Mindanao North Hub": "B1G Malaybalay"}),
            dict(base, ID="3", **{"Registration Code": "R-3", "Ticket Code": "T-INTL", "Bg Satellite Hub": "ICP", "Specify Icp Hub": "B1G Hong Kong"}),
        ]
        write_csv(self.paths["registrants"], REGISTRANT_REGIONAL_B1G_FIELDS, rows)
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            ranking = satellite_metrics(get_db(), batch_id)["ranking"]
            self.assertEqual(
                {"B1G Tagum", "B1G Malaybalay", "B1G Hong Kong"},
                {item["name"] for item in ranking},
            )
            stored = get_db().execute(
                "SELECT b1g_satellite_hub_raw, b1g_satellite_raw FROM registrants "
                "WHERE batch_id = ? AND ticket_code = 'T-MAIN'",
                (batch_id,),
            ).fetchone()
            self.assertEqual("Mindanao South", stored["b1g_satellite_hub_raw"])
            self.assertEqual("B1G Tagum", stored["b1g_satellite_raw"])

    def test_b1g_registrants_process_into_existing_dashboard_categories(self):
        base = {
            "Event Name": "Event One", "Event Slug": "event-1", "Ticket Status": "Assigned",
            "First Name": "Test", "Last Name": "Registrant", "Email Address": "test@example.com",
            "Mobile Number": "0900", "Gender": "Female", "Birth Month": "January", "Birth Year": "1990",
        }
        rows = [
            dict(base, ID="1", **{"Registration Code": "R-1", "Ticket Code": "T-MAIN", "B1g Satellite Hub": "CCF Center", "B1g Satellite": "B1G Main", "Specify B1g Satellite": ""}),
            dict(base, ID="2", **{"Registration Code": "R-2", "Ticket Code": "T-LOCAL", "B1g Satellite Hub": "Metro East", "B1g Satellite": "B1G Antipolo", "Specify B1g Satellite": ""}),
            dict(base, ID="3", **{"Registration Code": "R-3", "Ticket Code": "T-INTL", "B1g Satellite Hub": "ICP", "B1g Satellite": "Others", "Specify B1g Satellite": "B1G Singapore"}),
            dict(base, ID="4", **{"Registration Code": "R-4", "Ticket Code": "T-NON", "B1g Satellite Hub": "Others", "B1g Satellite": "Others", "Specify B1g Satellite": "B1G Naga"}),
            dict(base, ID="5", **{"Registration Code": "R-5", "Ticket Code": "T-UNKNOWN", "B1g Satellite Hub": "", "B1g Satellite": "", "Specify B1g Satellite": ""}),
        ]
        write_csv(self.paths["registrants"], REGISTRANT_B1G_FIELDS, rows)
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            metrics = overview_metrics(get_db(), batch_id)
            self.assertEqual(1, metrics["ccf_main"])
            self.assertEqual(3, metrics["satellites"])
            self.assertEqual(0, metrics["non_ccf"])
            self.assertEqual(1, metrics["unknown"])
            ranking = satellite_metrics(get_db(), batch_id)["ranking"]
            self.assertEqual(
                {"B1G Antipolo", "B1G Singapore", "B1G Naga"},
                {item["name"] for item in ranking},
            )
            raw = get_db().execute(
                "SELECT b1g_satellite_hub_raw FROM registrants WHERE batch_id = ? AND ticket_code = 'T-INTL'",
                (batch_id,),
            ).fetchone()
            self.assertEqual("ICP", raw["b1g_satellite_hub_raw"])

    def test_application_startup_does_not_mutate_existing_rows(self):
        batch_id = self._process(self.event_a)
        with self.app.app_context():
            get_db().execute(
                """
                UPDATE registrants
                SET gender_raw = NULL, life_stage_raw = NULL, ticket_name_raw = NULL,
                    birth_month_raw = NULL, birth_year_raw = NULL
                WHERE batch_id = ?
                """,
                (batch_id,),
            )
            get_db().commit()

        migrated_app = create_app({
            "TESTING": True,
            "DATABASE_URL": self.database_url,
            "STAGING_DIR": self.staging_dir,
        })
        with migrated_app.app_context():
            profile = participant_profile_metrics(get_db(), batch_id, "2025-09-05")
            self.assertEqual(5, profile["gender"]["total"])
            self.assertEqual(5, sum(item["count"] for item in profile["age"]["items"]))
            self.assertEqual(5, profile["age"]["unknown"])
            self.assertEqual(5, sum(item["count"] for item in profile["life_stage"]["items"]))
    def test_admin_tables_navigation_primary_exports_and_authorization(self):
        self._process(self.event_a)
        client = self.app.test_client()
        page = client.get("/events/{}/admin-tables/registrants".format(self.event_a))
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Admin Tables", page.data)
        self.assertIn(b"Generated Tickets", page.data)
        self.assertIn(b"Buyers", page.data)
        self.assertIn(b"All Registrants", page.data)
        self.assertIn(b"Curated Registrants", page.data)
        self.assertIn(b"admin_tables.js", page.data)
        self.assertIn(b"data-nav-group-toggle", page.data)
        self.assertIn(b">Settings</span>", page.data)
        self.assertIn(b'aria-controls="settings-submenu"', page.data)
        self.assertIn(b'id="settings-submenu"', page.data)
        self.assertIn(b">Data Quality</span></a>", page.data)
        self.assertIn(b">Imports</span></a>", page.data)
        self.assertIn(b'<span class="workspace-nav-label">Admin Tables</span>', page.data)
        self.assertIn(b">Users</span></a>", page.data)
        self.assertIn(b'aria-expanded="true"', page.data)
        self.assertIn(b'class="workspace-group is-expanded"', page.data)
        self.assertIn(b'class="application-header-page"', page.data)
        self.assertIn(b"Inspect complete imported source records without deduplication", page.data)
        self.assertNotIn(b"overview-header admin-tables-header", page.data)
        self.assertIn(b'class="admin-breadcrumb"', page.data)
        self.assertEqual(2, page.data.count(b"<h1"))
        self.assertNotIn(b"Registrant-Satellite Links", page.data)

        overview_page = client.get("/events/{}".format(self.event_a))
        self.assertIn(b'class="workspace-group"', overview_page.data)
        self.assertIn(b'aria-expanded="false"', overview_page.data)

        quality_page = client.get("/events/{}/data-quality".format(self.event_a))
        self.assertIn(b'class="workspace-group is-expanded"', quality_page.data)
        self.assertIn(
            ('class="workspace-link is-current" href="/events/{}/data-quality"'.format(self.event_a)).encode(),
            quality_page.data,
        )

        imports_page = client.get("/events/{}/imports".format(self.event_a))
        self.assertIn(b'class="workspace-group is-expanded"', imports_page.data)
        self.assertIn(
            ('class="workspace-link is-current" href="/events/{}/imports"'.format(self.event_a)).encode(),
            imports_page.data,
        )

        for dataset, label in (
            ("registrants", "Registrants"),
            ("tickets", "Generated Tickets"),
            ("buyers", "Buyers"),
        ):
            dataset_page = client.get(
                "/events/{}/admin-tables/{}".format(self.event_a, dataset)
            )
            self.assertEqual(200, dataset_page.status_code)
            self.assertIn(
                (
                    '<span class="application-header-module">Admin Tables</span> '
                    '<span class="application-header-separator" aria-hidden="true">/</span> '
                    "{}</h1>".format(label)
                ).encode(),
                dataset_page.data,
            )

        curated_page = client.get(
            "/events/{}/admin-tables/registrants?view=curated".format(self.event_a)
        )
        self.assertIn(b"Curated Registrants</h1>", curated_page.data)
        self.assertIn(b"Inspect canonical people generated by the existing curation layer", curated_page.data)

        restricted = create_app({
            "TESTING": True,
            "DATABASE_URL": self.database_url,
            "STAGING_DIR": self.staging_dir,
            "ADMIN_TABLES_ENABLED": False,
            "AUTHENTICATION_DISABLED": True,
            "WTF_CSRF_ENABLED": False,
        })
        restricted_client = restricted.test_client()
        self.assertEqual(
            403,
            restricted_client.get(
                "/events/{}/admin-tables/registrants".format(self.event_a)
            ).status_code,
        )
        overview = restricted_client.get("/events/{}".format(self.event_a))
        self.assertNotIn(('href="/events/{}/admin-tables/'.format(self.event_a)).encode(), overview.data)

    def test_admin_tables_preserve_complete_rows_and_expose_all_source_columns(self):
        self._process(self.event_a)
        client = self.app.test_client()
        registrants = client.get(
            "/events/{}/admin-tables/registrants/data?per_page=25".format(self.event_a)
        ).get_json()
        tickets = client.get(
            "/events/{}/admin-tables/tickets/data?per_page=25".format(self.event_a)
        ).get_json()
        buyers = client.get(
            "/events/{}/admin-tables/buyers/data?per_page=25".format(self.event_a)
        ).get_json()

        self.assertEqual(5, registrants["pagination"]["total"])
        self.assertEqual(6, tickets["pagination"]["total"])
        self.assertEqual(2, buyers["pagination"]["total"])
        registrant_labels = {column["label"] for column in registrants["columns"]}
        buyer_labels = {column["label"] for column in buyers["columns"]}
        self.assertIn("Email Address", registrant_labels)
        self.assertIn("Mobile Number", registrant_labels)
        self.assertIn("Gross Amount", buyer_labels)
        self.assertIn("Amount Paid", buyer_labels)
        self.assertEqual(
            [
                "Buyer Name",
                "Payment Status",
                "Payment Method",
                "Amount Paid",
                "Created At",
                "Validated At",
                "Validated By",
                "Failed At",
                "Failed By",
            ],
            [column["label"] for column in buyers["columns"] if column["default"]],
        )
        buyer_payment_status = next(
            column for column in buyers["columns"] if column["label"] == "Payment Status"
        )
        self.assertEqual("payment_status_badge", buyer_payment_status["renderer"])
        attestation_column = next(
            column
            for column in registrants["columns"]
            if column["label"] == "Upload Your Accomplished Attestation Form Here"
        )
        self.assertTrue(attestation_column["default"])
        self.assertEqual("attestation_form_link", attestation_column["renderer"])
        self.assertEqual(
            "https://files.example.com/attestation-1.pdf",
            registrants["rows"][0][attestation_column["key"]],
        )
        self.assertTrue(any(column["default"] for column in registrants["columns"]))
        self.assertTrue(all("expression" not in column for column in registrants["columns"]))

        admin_script = (Path(__file__).parents[1] / "app/static/admin_tables.js").read_text()
        self.assertIn('link.textContent = "View Attestation Form"', admin_script)
        self.assertIn('link.target = "_blank"', admin_script)
        self.assertIn('link.rel = "noopener noreferrer"', admin_script)
        self.assertIn('["http:", "https:"]', admin_script)
        self.assertIn('column.renderer === "payment_status_badge"', admin_script)
        self.assertIn("paymentStatusBadge(value, column)", admin_script)
        self.assertIn("displayValue(value, column)", admin_script)
        self.assertIn('badge.classList.add("is-success")', admin_script)
        self.assertIn('badge.classList.add("is-failed")', admin_script)
        admin_styles = (Path(__file__).parents[1] / "app/static/app.css").read_text()
        self.assertIn(".admin-payment-status-badge.is-success", admin_styles)
        self.assertIn(".admin-payment-status-badge.is-failed", admin_styles)

        with self.app.app_context():
            preserved = get_db().execute(
                "SELECT source_data_json FROM buyers WHERE batch_id = ? ORDER BY id LIMIT 1",
                (registrants["rows"][0]["batch_id"],),
            ).fetchone()[0]
            self.assertEqual("100", json.loads(preserved)["Gross Amount"])

    def test_admin_table_search_filters_sort_pagination_and_event_batch_scope(self):
        batch_a_1 = self._process(self.event_a)
        self._write_fixture(registrant_limit=2)
        batch_a_2 = self._process(self.event_a)
        self._write_fixture(registrant_limit=1)
        batch_b = self._process(self.event_b)
        client = self.app.test_client()

        active = client.get(
            "/events/{}/admin-tables/registrants/data?per_page=25".format(self.event_a)
        ).get_json()
        self.assertEqual(batch_a_2, active["batch"])
        self.assertEqual(2, active["pagination"]["total"])

        all_batches = client.get(
            "/events/{}/admin-tables/registrants/data?batch=all&per_page=25".format(self.event_a)
        ).get_json()
        self.assertEqual(7, all_batches["pagination"]["total"])
        self.assertNotIn(batch_b, {row["batch_id"] for row in all_batches["rows"]})

        filters = json.dumps([
            {"field": "gender_raw", "operator": "equals", "value": "Female"},
            {"field": "checked_in", "operator": "equals", "value": "yes"},
        ])
        filtered = client.get(
            "/events/{}/admin-tables/registrants/data".format(self.event_a),
            query_string={
                "batch": batch_a_1,
                "search": "Registrant",
                "filters": filters,
                "sort": "registration_code",
                "direction": "desc",
                "page": 1,
                "per_page": 25,
            },
        ).get_json()
        self.assertEqual(1, filtered["pagination"]["total"])
        self.assertEqual("Female", filtered["rows"][0]["gender_raw"])
        self.assertTrue(filtered["rows"][0]["checked_in"])

        bracket_filter = client.get(
            "/events/{}/admin-tables/registrants/data?filters%5Bregistration_type%5D=participant".format(self.event_a)
        ).get_json()
        self.assertEqual(2, bracket_filter["pagination"]["total"])
        date_filter = client.get(
            "/events/{}/admin-tables/tickets/data".format(self.event_a),
            query_string={
                "batch": batch_a_1,
                "filters": json.dumps([{
                    "field": "check_in_at", "operator": "exact", "value": "2025-09-05"
                }]),
            },
        ).get_json()
        self.assertEqual(4, date_filter["pagination"]["total"])
        numeric_filter = client.get(
            "/events/{}/admin-tables/buyers/data".format(self.event_a),
            query_string={
                "batch": batch_a_1,
                "filters": json.dumps([{
                    "field": "quantity", "operator": "greater_than", "value": "0"
                }]),
            },
        ).get_json()
        self.assertEqual(2, numeric_filter["pagination"]["total"])
        invalid_scope = client.get(
            "/events/{}/admin-tables/registrants/data?batch={}".format(self.event_a, batch_b)
        )
        self.assertEqual(400, invalid_scope.status_code)

    def test_curated_admin_view_and_complete_registration_source_lineage(self):
        with open(self.paths["registrants"], "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[1]["Last Name"] = rows[0]["Last Name"]
        rows[1]["Birth Month"] = rows[0]["Birth Month"] = "January"
        rows[1]["Birth Year"] = rows[0]["Birth Year"] = "1995"
        rows[1]["Gender"] = rows[0]["Gender"] = "Male"
        write_csv(self.paths["registrants"], REGISTRANT_FIELDS, rows)
        batch_id = self._process(self.event_a)
        client = self.app.test_client()

        page = client.get(
            "/events/{}/admin-tables/registrants?view=curated".format(self.event_a)
        )
        self.assertEqual(200, page.status_code)
        self.assertIn(b'data-dataset="curated"', page.data)

        curated = client.get(
            "/events/{}/admin-tables/curated/data?sort=source_registrant_count&direction=desc".format(self.event_a)
        ).get_json()
        self.assertEqual(4, curated["pagination"]["total"])
        merged = curated["rows"][0]
        self.assertEqual(2, merged["source_registrant_count"])
        detail = client.get(
            "/events/{}/admin-tables/registrants/curated/{}/sources?batch={}".format(
                self.event_a, merged["id"], batch_id
            )
        ).get_json()
        self.assertEqual(2, len(detail["sources"]))
        self.assertTrue(all(source["event_id"] == self.event_a for source in detail["sources"]))
        self.assertTrue(all(source["batch_id"] == batch_id for source in detail["sources"]))
        self.assertIn("Email Address", detail["sources"][0]["source_values"])
        self.assertIn("Mobile Number", detail["sources"][0]["source_values"])
        self.assertIn("registration_code", detail["sources"][0]["normalized_values"])

        self._process(self.event_b)
        self.assertEqual(
            404,
            client.get(
                "/events/{}/admin-tables/registrants/curated/{}/sources".format(
                    self.event_b, merged["id"]
                )
            ).status_code,
        )


class MigrationTests(unittest.TestCase):
    def test_normal_runtime_requires_mysql_database_url(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(DatabaseConfigurationError):
                create_app(
                    {
                        "DATABASE_URL": "sqlite+pysqlite:///{}".format(Path(temp) / "runtime.sqlite3"),
                        "STAGING_DIR": str(Path(temp) / "staging"),
                    }
                )

    def test_startup_does_not_create_or_upgrade_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            database = str(Path(temp) / "empty.sqlite3")
            app = create_app({
                "TESTING": True,
                "DATABASE_URL": "sqlite+pysqlite:///{}".format(database),
                "STAGING_DIR": str(Path(temp) / "staging"),
            })
            with app.app_context():
                self.assertEqual([], inspect(get_engine()).get_table_names())

    def test_sqlite_copy_preserves_ids_unicode_relationships_and_rejects_rerun(self):
        with tempfile.TemporaryDirectory() as temp:
            source_path = Path(temp) / "source.sqlite3"
            source_engine = create_engine("sqlite+pysqlite:///{}".format(source_path))
            sqlalchemy_event.listen(source_engine, "connect", enable_sqlite_foreign_keys)
            Base.metadata.create_all(source_engine)
            with source_engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO events (id, name, event_date, participant_target) "
                        "VALUES (7, 'Événement 家庭', '2026-09-05', 100)"
                    )
                )
                connection.execute(
                    text("INSERT INTO events (id, name) VALUES (8, 'Second Event')")
                )
                connection.execute(
                    text(
                        "INSERT INTO import_batches "
                        "(id, event_id, event_slug, event_name, status, activated_at) "
                        "VALUES (10, 7, 'unicode-event', 'Événement 家庭', 'inactive', "
                        "'2026-08-20 10:00:00')"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO import_batches "
                        "(id, event_id, event_slug, event_name, status, active_event_id, activated_at) "
                        "VALUES (11, 7, 'unicode-event', 'Événement 家庭', 'active', 7, "
                        "'2026-08-24 10:00:00')"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO import_batches (id, event_id, status, error_message) "
                        "VALUES (12, 8, 'failed', 'Representative failure')"
                    )
                )
                for file_id, export_type in enumerate(("tickets", "buyers", "registrants"), 20):
                    connection.execute(
                        text(
                            "INSERT INTO import_files "
                            "(id, batch_id, export_type, filename, staged_path, status) "
                            "VALUES (:id, 11, :kind, :filename, :path, 'valid')"
                        ),
                        {
                            "id": file_id,
                            "kind": export_type,
                            "filename": export_type + ".csv",
                            "path": "/private/" + export_type + ".csv",
                        },
                    )
                connection.execute(
                    text(
                        "INSERT INTO buyers (id, batch_id, buyer_reference, quantity) "
                        "VALUES (31, 11, 'BUY-1', 1)"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO tickets (id, batch_id, ticket_code, buyer_reference) "
                        "VALUES (41, 11, 'TICKET-1', 'BUY-1')"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO registrants "
                        "(id, batch_id, registration_code, ticket_code, first_name, last_name, "
                        "gender_raw, birth_date_raw, affiliation, satellite_name, "
                        "registration_type, ticket_matched, checked_in) VALUES "
                        "(51, 11, 'REG-1', 'TICKET-1', 'José', '李', 'Male', 'raw-value', "
                        "'Local Satellite', 'CCF 東京', 'participant', 1, 1)"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO validation_issues "
                        "(id, batch_id, severity, category, entity_type, message) "
                        "VALUES (61, 11, 'warning', 'sample_warning', 'registrants', 'Babala ⚠')"
                    )
                )
                connection.execute(
                    text(
                        "INSERT INTO validation_issues "
                        "(id, batch_id, severity, category, entity_type, source_row, message) "
                        "VALUES (62, 11, 'error', 'sample_error', 'tickets', 2, 'Invalid sample')"
                    )
                )
            source_engine.dispose()

            destination = create_engine("sqlite+pysqlite:///:memory:")
            sqlalchemy_event.listen(destination, "connect", enable_sqlite_foreign_keys)
            Base.metadata.create_all(destination)
            report = migrate(source_path, destination, require_mysql=False, progress=lambda _line: None)
            self.assertEqual(8, report["events"]["max_id"])
            self.assertEqual(51, report["registrants"]["max_id"])
            with destination.connect() as connection:
                row = connection.execute(
                    text("SELECT first_name, last_name, satellite_name, birth_date_raw FROM registrants")
                ).one()
                self.assertEqual(("José", "李", "CCF 東京", "raw-value"), tuple(row))
            with destination.begin() as connection:
                inserted = connection.execute(text("INSERT INTO events (name) VALUES ('After migration')"))
                self.assertGreater(inserted.lastrowid, 8)
            with self.assertRaises(MigrationError):
                migrate(source_path, destination, require_mysql=False, progress=lambda _line: None)


class ProvidedDatasetTests(unittest.TestCase):
    def test_supplied_exports_keep_verified_metrics_when_event_scoped(self):
        required = {
            "tickets": ROOT / "Aug20_26_0426PM_event_generated_tickets.csv",
            "buyers": ROOT / "Aug20_26_0427PM_event_buyers.csv",
            "registrants": ROOT / "Aug20_26_0432PM_event_registrants.csv",
        }
        if not all(path.exists() for path in required.values()):
            self.skipTest("Provided CSV fixtures are unavailable.")
        with tempfile.TemporaryDirectory() as temp:
            app = create_app({
                "TESTING": True,
                "DATABASE_URL": "sqlite+pysqlite:///{}".format(Path(temp) / "provided.sqlite3"),
                "STAGING_DIR": str(Path(temp) / "staging"),
                "AUTHENTICATION_DISABLED": True,
                "WTF_CSRF_ENABLED": False,
            })
            create_test_schema(app)
            validation = validate_batch({
                export_type: (str(path), path.name) for export_type, path in required.items()
            })
            self.assertTrue(validation.valid)
            with app.app_context():
                event_id = get_db().execute(
                    """
                    INSERT INTO events (name, event_date, participant_target)
                    VALUES ('B1G Converge 2025', '2025-09-05', 5000)
                    """
                ).lastrowid
                get_db().commit()
                batch_id = store_validation(get_db(), validation, event_id)
                process_batch(get_db(), batch_id)
                metrics = overview_metrics(get_db(), batch_id)
                self.assertEqual(4334, metrics["total_registrants"])
                self.assertEqual(3869, metrics["checked_in"])
                self.assertAlmostEqual(89.2708814, metrics["attendance_rate"])
                self.assertEqual(1280, metrics["ccf_main"])
                self.assertEqual(1506, metrics["satellites"])
                self.assertEqual(440, metrics["non_ccf"])
                self.assertEqual(1108, metrics["unknown"])
                dashboard = event_dashboard_metrics(get_db(), event_id)
                self.assertEqual(4312, dashboard["overview"]["participants"])
                self.assertEqual(0, dashboard["overview"]["volunteers"])
                self.assertEqual(4312, dashboard["overview"]["total_registrations"])
                self.assertEqual(4334, dashboard["overview"]["raw_registrations"])
                self.assertEqual(22, dashboard["overview"]["duplicate_records_merged"])
                self.assertAlmostEqual(86.24, dashboard["overview"]["progress_percentage"])
                self.assertTrue(all(dashboard["reconciliation"].values()))
                profile = dashboard["participant_profile"]
                gender = {item["label"]: item["count"] for item in profile["gender"]["items"]}
                self.assertEqual({"Male": 783, "Female": 2421, "Unknown": 1108}, gender)
                life_stage = {item["label"]: item["count"] for item in profile["life_stage"]["items"]}
                self.assertEqual(
                    {"Single": 3024, "Single Parent": 71, "Married": 95, "Unknown": 1122},
                    life_stage,
                )
                self.assertEqual(1108, profile["age"]["unknown"])
                age = {item["label"]: item["count"] for item in profile["age"]["items"]}
                self.assertEqual(
                    {
                        "Below 20": 20, "20–25": 640, "26–30": 1262,
                        "31–35": 808, "36–40": 280, "41+": 194,
                        "Unknown": 1108,
                    },
                    age,
                )
                satellites = satellite_metrics(get_db(), batch_id)
                self.assertEqual(1492, satellites["local_count"])
                self.assertEqual(8, satellites["international_count"])
            overview_page = app.test_client().get("/events/{}".format(event_id))
            self.assertEqual(200, overview_page.status_code)
            self.assertIn(b"4,334", overview_page.data)
            self.assertIn(b"4,312", overview_page.data)
            self.assertIn(b"2,421", overview_page.data)
            self.assertIn(b"3,024", overview_page.data)
            self.assertIn(b"1,262", overview_page.data)
            self.assertIn(b"86.2%", overview_page.data)
            self.assertNotIn(b"Checked-In Attendees", overview_page.data)
            self.assertNotIn(b"Attendance Rate", overview_page.data)


if __name__ == "__main__":
    unittest.main()
