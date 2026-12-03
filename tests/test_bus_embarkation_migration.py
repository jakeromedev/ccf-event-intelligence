import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config


class BusEmbarkationMigrationTests(unittest.TestCase):
    def test_upgrade_constraints_and_downgrade_preserve_event(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"DATABASE_URL": ""}):
            path = Path(directory) / "migration.sqlite3"
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{path}")
            command.upgrade(config, "f8c1e4a7b250")
            with sqlite3.connect(path) as db:
                db.execute("INSERT INTO events (id, name) VALUES (1, 'Bus Event')")
                db.execute("INSERT INTO attestation_participants (id, event_id) VALUES (1, 1)")
            command.upgrade(config, "head")
            with sqlite3.connect(path) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("INSERT INTO bus_embarkation_imports (id, event_id, filename, report_json) VALUES (1, 1, 'bus.csv', '{}')")
                insert = "INSERT INTO bus_embarkations (event_id, source_id, attestation_participant_id, import_id, embarkation_date, bus_name, source_data_json) VALUES (1, '880', 1, 1, '2025-12-05', 'Bus 1', '{}')"
                db.execute(insert)
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(insert)
            command.downgrade(config, "f8c1e4a7b250")
            with sqlite3.connect(path) as db:
                self.assertEqual(('Bus Event',), db.execute("SELECT name FROM events WHERE id = 1").fetchone())
                self.assertEqual(0, db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('bus_embarkations', 'bus_embarkation_imports')").fetchone()[0])
