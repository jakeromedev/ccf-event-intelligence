import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.database_backup import export_backup, restore_backup, BackupError
from app.db import get_db, get_engine
from app.volunteer_storage import load_snapshot, save_snapshot, migrate_legacy_snapshots
from tests import test_phase1 as fixtures
from tests.test_volunteer_registration import roster, parse, exports


class VolunteerStorageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.event = self.fixture.event_a

    def legacy(self, event, report, registrations=False):
        folder = Path(self.app.config['STAGING_DIR']) / 'volunteers'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'{event}{"-registrations" if registrations else ""}.json'
        path.write_text(json.dumps(report), encoding='utf-8')
        return path

    def test_backup_round_trip_replaces_both_snapshots_and_ignores_stale_files(self):
        with self.app.app_context():
            expected = roster()
            imported = parse(*exports())
            save_snapshot(self.event, expected)
            save_snapshot(self.event, imported, True)
            with export_backup(get_engine()) as dump:
                data = dump.read()
            save_snapshot(self.event, dict(expected, filename='changed.xlsx'))
            save_snapshot(self.fixture.event_b, expected)
            self.legacy(self.fixture.event_b, expected)
            counts, _ = restore_backup(get_engine(), io.BytesIO(data))
            get_db().rollback()
            self.assertEqual(2, counts['volunteer_snapshots'])
            self.assertEqual(expected, load_snapshot(self.event))
            self.assertEqual(imported, load_snapshot(self.event, True))
            self.assertIsNone(load_snapshot(self.fixture.event_b))
            with self.assertRaises(BackupError):
                restore_backup(get_engine(), io.BytesIO(data[:-10]))
            get_db().rollback()
            self.assertEqual(expected, load_snapshot(self.event))

    def test_legacy_transfer_preserves_payloads_archives_and_is_repeatable(self):
        with self.app.app_context():
            expected, imported = roster(), parse(*exports())
            path = self.legacy(self.event, expected)
            pair = self.legacy(self.event, imported, True)
            self.assertIsNone(load_snapshot(self.event))
            self.assertEqual(2, migrate_legacy_snapshots())
            self.assertFalse(path.exists())
            self.assertFalse(pair.exists())
            self.assertTrue(path.with_suffix('.json.migrated').exists())
            self.assertEqual(expected, load_snapshot(self.event))
            self.assertEqual(imported, load_snapshot(self.event, True))
            self.assertEqual(0, migrate_legacy_snapshots())
            self.legacy(self.event, expected)
            self.assertEqual(1, migrate_legacy_snapshots())

    def test_legacy_transfer_is_atomic_and_refuses_orphans_and_overwrites(self):
        with self.app.app_context():
            path = self.legacy(self.event, roster())
            orphan = self.legacy(999999, roster())
            with self.assertRaisesRegex(ValueError, 'no matching event'):
                migrate_legacy_snapshots()
            self.assertIsNone(load_snapshot(self.event))
            self.assertTrue(path.exists())
            orphan.unlink()
            save_snapshot(self.event, dict(roster(), filename='newer.xlsx'))
            with self.assertRaisesRegex(ValueError, 'refusing to overwrite'):
                migrate_legacy_snapshots()
            self.assertEqual('newer.xlsx', load_snapshot(self.event)['filename'])

    def test_event_delete_cascades_and_missing_event_cannot_be_saved(self):
        with self.app.app_context():
            save_snapshot(self.event, roster())
            save_snapshot(self.event, parse(*exports()), True)
            db = get_db()
            db.execute('DELETE FROM events WHERE id = ?', (self.event,))
            db.commit()
            self.assertIsNone(load_snapshot(self.event))
            self.assertIsNone(load_snapshot(self.event, True))
            with self.assertRaises(ValueError):
                save_snapshot(self.event, roster())


class VolunteerMigrationTests(unittest.TestCase):
    def test_upgrade_matches_metadata_and_downgrade_preserves_events(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'DATABASE_URL': ''}):
            config = Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))
            url = 'sqlite+pysqlite:///' + str(Path(directory) / 'migration.sqlite3')
            config.set_main_option('sqlalchemy.url', url)
            command.upgrade(config, 'f2c5e8a1b704')
            engine = create_engine(url)
            try:
                with engine.begin() as conn:
                    conn.execute(text("INSERT INTO events (id, name) VALUES (1, 'Existing')"))
                command.upgrade(config, 'head')
                command.check(config)
                self.assertIn('volunteer_snapshots', inspect(engine).get_table_names())
                command.downgrade(config, 'f2c5e8a1b704')
                self.assertNotIn('volunteer_snapshots', inspect(engine).get_table_names())
                with engine.connect() as conn:
                    self.assertEqual('Existing', conn.execute(text('SELECT name FROM events')).scalar())
            finally:
                engine.dispose()
