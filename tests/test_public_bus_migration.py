import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config


class PublicBusMigrationTests(unittest.TestCase):
    def test_existing_embarkations_start_pending_and_survive_downgrade(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"DATABASE_URL": ""}):
            path = Path(directory) / "migration.sqlite3"
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{path}")
            command.upgrade(config, "c7d9e1f3a502")
            with sqlite3.connect(path) as db:
                db.execute("INSERT INTO events (id, name) VALUES (1, 'Bus Event')")
                db.execute("INSERT INTO attestation_participants (id, event_id) VALUES (1, 1)")
                db.execute("INSERT INTO bus_embarkation_imports (id, event_id, filename, report_json) VALUES (1, 1, 'bus.csv', '{}')")
                db.execute("INSERT INTO bus_embarkations (id, event_id, source_id, attestation_participant_id, import_id, embarkation_date, bus_name, checked_in_at, source_data_json) VALUES (1, 1, '880', 1, 1, '2025-12-05', 'Bus 1', '2025-12-04 21:01:00', '{}')")
            command.upgrade(config, "head")
            with sqlite3.connect(path) as db:
                self.assertEqual((None, 1), db.execute("SELECT public_bus_password_hash, public_bus_access_version FROM events").fetchone())
                self.assertEqual(('pending', 0, None), db.execute("SELECT verification_status, verification_revision, verified_at FROM bus_embarkations").fetchone())
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE bus_embarkations SET verification_status = 'invalid'")
                db.execute("INSERT INTO bus_embarkation_verification_history (embarkation_id, previous_status, new_status, revision, source, access_version) VALUES (1, 'pending', 'verified', 1, 'public', 1)")
            command.downgrade(config, "c7d9e1f3a502")
            with sqlite3.connect(path) as db:
                self.assertEqual(('Bus 1', '2025-12-04 21:01:00'), db.execute("SELECT bus_name, checked_in_at FROM bus_embarkations").fetchone())
