import json
import re
import unittest
from unittest.mock import patch

from sqlalchemy.exc import SQLAlchemyError

from app.bus_embarkation_import import import_bus_embarkations
from app.db import get_db
from app.models import hash_password, verify_password_hash
from tests import test_phase1 as fixtures
from tests.test_bus_embarkation_import import export

PASSWORD = "BusVerification12!"
CSRF = re.compile(rb'name="csrf_token"[^>]*value="([^"]+)"')


class PublicBusTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.event = self.fixture.event_a
        self.fixture._process(self.event)
        self.app.config.update(AUTHENTICATION_DISABLED=False, WTF_CSRF_ENABLED=True)
        self.path = f"/public/events/{self.event}/bus-embarkation"
        self.imports = f"/events/{self.event}/imports"
        self.settings = self.imports + "/bus-embarkation/public-access"
        with self.app.app_context():
            db = get_db()
            self.user = db.execute(
                "INSERT INTO users (username, password_hash, role, status, approved_at) "
                "VALUES ('admin', ?, 'admin', 'approved', CURRENT_TIMESTAMP)", (hash_password(PASSWORD),),
            ).lastrowid
            db.execute("UPDATE events SET public_bus_password_hash = ?, public_dashboard_password_hash = ? WHERE id = ?",
                       (hash_password(PASSWORD), hash_password("DifferentDashboard12!"), self.event))
            db.execute("UPDATE events SET public_bus_password_hash = ? WHERE id = ?",
                       (hash_password(PASSWORD), self.fixture.event_b))
            import_bus_embarkations(db, self.event, export(
                {"First Name": "Alexandra", "Last Name": "Reyes"},
                {"Id": "881", "Bus Name": "Bus 2", "Registration Code": "R-2", "Ticket Code": "T-LOCAL", "First Name": "Jamie", "Last Name": "Santos"},
                {"Id": "882", "Bus Name": "Bus 10", "Registration Code": "R-3", "Ticket Code": "T-INTL", "First Name": "Morgan", "Last Name": "Cruz"},
            ), "buses.csv", self.user)
            self.record_id = db.execute("SELECT id FROM bus_embarkations WHERE source_id = '880'").fetchone()["id"]
            db.commit()
        self.client = self.app.test_client()

    def csrf(self, client=None, path=None):
        page = (client or self.client).get(path or self.path)
        return CSRF.search(page.data).group(1).decode()

    def unlock(self, client=None):
        client = client or self.client
        token = self.csrf(client)
        response = client.post(self.path, data={"password": PASSWORD, "csrf_token": token})
        self.assertEqual(302, response.status_code)
        return token

    def record(self):
        with self.app.app_context():
            return dict(get_db().execute("SELECT * FROM bus_embarkations WHERE id = ?", (self.record_id,)).fetchone())

    def save(self, token, status="verified", revision=0, client=None, record_id=None, **changes):
        payload = dict(status=status, revision=revision, bus="Bus 1", date="2025-12-05")
        payload.update(changes)
        return (client or self.client).post(
            self.path + f"/records/{record_id or self.record_id}/verify", json=payload,
            headers={"X-CSRFToken": token},
        )

    def operator(self):
        client = self.app.test_client()
        token = self.csrf(client, "/login")
        self.assertEqual(302, client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token}).status_code)
        return client, self.csrf(client, self.imports)

    def page_data(self, response, element):
        pattern = rb'<script type="application/json" id="' + element.encode() + rb'">(.*?)</script>'
        return json.loads(re.search(pattern, response.data, re.S).group(1))

    def test_reload_keeps_saved_decisions_and_requires_explicit_review(self):
        token = self.unlock()
        self.assertEqual(200, self.save(token).status_code)
        path = self.path + "/verify?bus=Bus+1&date=2025-12-05"
        reopened = self.client.get(path)
        self.assertEqual([], self.page_data(reopened, "bus-people"))
        self.assertEqual({"total": 1, "counts": {"verified": 1, "not_verified": 0, "pending": 0}},
                         self.page_data(reopened, "bus-roster-summary"))
        self.assertIn(b"All participants already have saved decisions", reopened.data)
        self.assertIn(b"Review saved decisions", reopened.data)
        roster = self.client.get(self.path + "/bus?bus=Bus+1&date=2025-12-05")
        self.assertIn(b'class="bus-badge verified"', roster.data)
        review = self.client.get(path + "&review=1")
        queue = self.page_data(review, "bus-people")
        self.assertEqual([(self.record_id, "verified", 1)], [(p["id"], p["status"], p["revision"]) for p in queue])
        self.assertEqual(200, self.save(token, "not_verified", revision=1).status_code)
        reopened = self.client.get(path)
        self.assertEqual([], self.page_data(reopened, "bus-people"))
        self.assertEqual(1, self.page_data(reopened, "bus-roster-summary")["counts"]["not_verified"])

    def test_partial_round_resumes_pending_participants_only(self):
        token = self.unlock()
        with self.app.app_context():
            db = get_db()
            import_bus_embarkations(db, self.event, export({"Id": "883", "Registration Code": "R-4",
                "Ticket Code": "T-NON", "First Name": "Sam", "Last Name": "Dela Cruz"}), "more.csv", self.user)
            db.commit()
        self.assertEqual(200, self.save(token).status_code)
        path = self.path + "/verify?bus=Bus+1&date=2025-12-05"
        reopened = self.client.get(path)
        queue = self.page_data(reopened, "bus-people")
        self.assertEqual([("Sam Dela Cruz", "pending")], [(p["name"], p["status"]) for p in queue])
        self.assertEqual({"total": 2, "counts": {"verified": 1, "not_verified": 0, "pending": 1}},
                         self.page_data(reopened, "bus-roster-summary"))
        self.assertIn(b"Review saved decisions", reopened.data)
        self.assertEqual(2, len(self.page_data(self.client.get(path + "&review=1"), "bus-people")))

    def test_gate_password_csrf_private_responses_and_cookie_scope(self):
        page = self.client.get(self.path)
        self.assertEqual(200, page.status_code)
        self.assertNotIn(b"Alexandra", page.data)
        self.assertEqual("private, no-store", page.headers["Cache-Control"])
        self.assertEqual("noindex, nofollow", page.headers["X-Robots-Tag"])
        self.assertEqual(302, self.client.get(self.path + "/bus?bus=Bus+1&date=2025-12-05").status_code)
        self.assertEqual(400, self.client.post(self.path, data={"password": PASSWORD}).status_code)
        token = self.csrf()
        self.assertEqual(401, self.client.post(self.path, data={"password": "wrong", "csrf_token": token}).status_code)
        self.assertEqual(401, self.save(token).status_code)
        self.assertEqual("pending", self.record()["verification_status"])
        response = self.client.post(self.path, data={"password": PASSWORD, "csrf_token": token})
        cookie = response.headers["Set-Cookie"]
        for value in ("HttpOnly", "SameSite=Lax", "Max-Age=604800", f"Path={self.path}"):
            self.assertIn(value, cookie)
        dashboard = self.client.get(f"/public/events/{self.event}/dashboard")
        self.assertIn(b"Dashboard password", dashboard.data)

    def test_roster_edit_status_persists_all_choices_and_pending_requeues(self):
        token = self.unlock()
        endpoint = self.path + f"/records/{self.record_id}/status"
        roster_url = self.path + "/bus?bus=Bus+1&date=2025-12-05"
        page = self.client.get(roster_url)
        self.assertIn(b"Edit status for Alexandra Reyes", page.data)
        self.assertIn(b'id="bus-status-dialog"', page.data)
        for revision, status in enumerate(("verified", "not_verified", "pending")):
            response = self.client.post(endpoint, json=dict(status=status, revision=revision,
                bus="Bus 1", date="2025-12-05"), headers={"X-CSRFToken": token})
            self.assertEqual(200, response.status_code)
            self.assertEqual({"status": status, "revision": revision + 1}, response.get_json())
            self.assertEqual(status, self.record()["verification_status"])
            self.assertIn(f'class="bus-badge {status}"'.encode(), self.client.get(roster_url).data)
        self.assertIsNone(self.record()["verified_at"])
        queue = self.page_data(self.client.get(self.path + "/verify?bus=Bus+1&date=2025-12-05"), "bus-people")
        self.assertEqual([(self.record_id, "pending")], [(person["id"], person["status"]) for person in queue])
        with self.app.app_context():
            history = get_db().execute("SELECT new_status FROM bus_embarkation_verification_history ORDER BY id").fetchall()
            self.assertEqual(["verified", "not_verified", "pending"], [row["new_status"] for row in history])

    def test_roster_edit_requires_access_csrf_current_revision_and_correct_bus(self):
        endpoint = self.path + f"/records/{self.record_id}/status"
        payload = dict(status="verified", revision=0, bus="Bus 1", date="2025-12-05")
        token = self.csrf()
        self.assertEqual(401, self.client.post(endpoint, json=payload, headers={"X-CSRFToken": token}).status_code)
        token = self.unlock()
        self.assertEqual(400, self.client.post(endpoint, json=payload).status_code)
        self.assertEqual(409, self.client.post(endpoint, json=dict(payload, bus="Bus 2"), headers={"X-CSRFToken": token}).status_code)
        self.assertEqual(200, self.client.post(endpoint, json=payload, headers={"X-CSRFToken": token}).status_code)
        self.assertEqual(409, self.client.post(endpoint, json=dict(payload, status="not_verified"), headers={"X-CSRFToken": token}).status_code)
        self.assertEqual("verified", self.record()["verification_status"])

    def test_bus_choices_roster_and_cards_contain_names_and_status_only(self):
        self.unlock()
        choices = self.client.get(self.path)
        self.assertLess(choices.data.index(b"<h2>Bus 2"), choices.data.index(b"<h2>Bus 10"))
        roster = self.client.get(self.path + "/bus?bus=Bus+1&date=2025-12-05")
        self.assertIn(b"Alexandra Reyes", roster.data)
        self.assertIn(b"Pending", roster.data)
        self.assertIn(b"Verify Bus Embarkation", roster.data)
        self.assertNotIn(b"test1@example.com", roster.data)
        self.assertNotIn(b"Jamie Santos", roster.data)
        cards = self.client.get(self.path + "/verify?bus=Bus+1&date=2025-12-05")
        self.assertIn(b"bus-swipe-card", cards.data)
        self.assertIn(b"Alexandra Reyes", cards.data)
        self.assertNotIn(b"Email Address", cards.data)
        self.assertEqual(404, self.client.get(self.path + "/bus?bus=Unknown&date=2025-12-05").status_code)

    def test_save_both_decisions_noops_and_stale_revision_protection(self):
        token = self.unlock()
        other = self.app.test_client()
        other_token = self.unlock(other)
        self.assertEqual({"status": "verified", "revision": 1}, self.save(token).get_json())
        self.assertIsNotNone(self.record()["verified_at"])
        self.assertEqual(409, self.save(other_token, "not_verified", client=other).status_code)
        self.assertEqual({"status": "verified", "revision": 1}, self.save(token, revision=1).get_json())
        self.assertEqual(200, self.save(token, "not_verified", revision=1).status_code)
        self.assertEqual("not_verified", self.record()["verification_status"])
        with self.app.app_context():
            history = get_db().execute("SELECT * FROM bus_embarkation_verification_history ORDER BY id").fetchall()
            self.assertEqual(["verified", "not_verified"], [r["new_status"] for r in history])

    def test_invalid_payload_csrf_wrong_event_and_wrong_bus_do_not_write(self):
        token = self.unlock()
        for options in ({"status": []}, {"status": "pending"}, {"revision": True}):
            self.assertEqual(400, self.save(token, **options).status_code)
        self.assertEqual(400, self.save("").status_code)
        self.assertEqual(409, self.save(token, bus="Bus 2").status_code)
        self.assertEqual(404, self.save(token, record_id=99999).status_code)
        response = self.client.post(f"/public/events/{self.fixture.event_b}/bus-embarkation/records/{self.record_id}/verify",
                                    json=dict(status="verified", revision=0), headers={"X-CSRFToken": token})
        self.assertEqual(401, response.status_code)
        self.assertEqual("pending", self.record()["verification_status"])

    def test_password_settings_rotate_disable_and_reject_invalid_changes(self):
        token = self.unlock()
        operator, operator_token = self.operator()
        self.assertIn(b"Public bus verification", operator.get(self.imports).data)
        for password, confirmation in (("x" * 129, "x" * 129), ("1234", "different")):
            self.assertEqual(302, operator.post(self.settings, data=dict(public_bus_password=password,
                public_bus_password_confirmation=confirmation, csrf_token=operator_token)).status_code)
            self.assertIn(b"Choose your bus", self.client.get(self.path).data)
        operator.post(self.settings, data=dict(public_bus_password="1234",
            public_bus_password_confirmation="1234", csrf_token=operator_token))
        self.assertIn(b"Bus verification password", self.client.get(self.path).data)
        self.assertEqual(401, self.save(token).status_code)
        with self.app.app_context():
            event = get_db().execute("SELECT * FROM events WHERE id = ?", (self.event,)).fetchone()
            self.assertTrue(verify_password_hash(event["public_bus_password_hash"], "1234"))
            self.assertTrue(verify_password_hash(event["public_dashboard_password_hash"], "DifferentDashboard12!"))
        self.assertEqual(302, self.client.post(self.path, data=dict(password="1234", csrf_token=token)).status_code)
        self.assertIn(b"Choose your bus", self.client.get(self.path).data)
        operator.post(self.settings, data=dict(disable_public_bus="1", csrf_token=operator_token))
        self.assertEqual(404, self.client.get(self.path).status_code)

    def test_reimport_preserves_decisions_and_bus_move_requires_new_verification(self):
        token = self.unlock()
        self.save(token)
        with self.app.app_context():
            db = get_db()
            import_bus_embarkations(db, self.event, export({"First Name": "Alexandra", "Last Name": "Reyes"}), "repeat.csv", self.user)
            db.commit()
        self.assertEqual("verified", self.record()["verification_status"])
        self.assertEqual(1, self.record()["verification_revision"])
        with self.app.app_context():
            db = get_db()
            import_bus_embarkations(db, self.event, export({"Bus Name": "Bus 3"}), "move.csv", self.user)
            db.commit()
        self.assertEqual("pending", self.record()["verification_status"])
        self.assertIsNone(self.record()["verified_at"])
        self.assertEqual(409, self.save(token, revision=1).status_code)

    def test_history_failure_rolls_back_decision(self):
        token = self.unlock()
        with self.app.app_context():
            db = get_db()
            execute = db.execute

            def fail_history(sql, params=None):
                if "INSERT INTO bus_embarkation_verification_history" in sql:
                    raise SQLAlchemyError("Simulated history failure")
                return execute(sql, params)

            with patch("app.public_bus.get_db", return_value=db), patch.object(db, "execute", side_effect=fail_history):
                self.assertEqual(500, self.save(token).status_code)
        self.assertEqual("pending", self.record()["verification_status"])
