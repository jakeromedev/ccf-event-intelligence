import hashlib
import io
import unittest

from sqlalchemy import Column, MetaData, String, Table, select, text
from sqlalchemy.exc import IntegrityError

from app.database_backup import BackupError, export_backup, restore_backup, schema_fingerprint
from app.db import get_engine
from app.models import Base
from tests import test_auth as fixtures


class DatabaseBackupTests(unittest.TestCase):
    def test_revision_collation_does_not_change_schema_fingerprint(self):
        table = Table('alembic_version', MetaData(),
                      Column('version_num', String(32), primary_key=True))
        original = schema_fingerprint([table])
        table.c.version_num.type.collation = 'utf8mb4_unicode_ci'
        self.assertEqual(original, schema_fingerprint([table]))
        self.assertNotEqual(original, schema_fingerprint([table], legacy=True))
        self.assertEqual('utf8mb4_unicode_ci', table.c.version_num.type.collation)
        table.c.version_num.type.length = 64
        self.assertNotEqual(original, schema_fingerprint([table]))

    def test_application_column_collation_still_changes_fingerprint(self):
        table = Table('events', MetaData(), Column('name', String(160)))
        original = schema_fingerprint([table])
        table.c.name.type.collation = 'utf8mb4_unicode_ci'
        self.assertNotEqual(original, schema_fingerprint([table]))

    def setUp(self):
        self.fixture = fixtures.AuthenticationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.client = self.fixture.client
        self.admin = self.fixture.create_user('admin', role='admin')
        self.fixture.login('admin', 'StrongPassword12!')

    def seed(self, conn):
        conn.execute(text("INSERT INTO events (id, name) VALUES (101, :name)"),
                     {'name': "B1G ' ; DROP TABLE users; --\n旅行 🚌"})
        conn.execute(text("INSERT INTO import_batches (id, event_id, status, imported_by_user_id) VALUES (102, 101, 'validated', :user)"), {'user': self.admin})

    def snapshot(self, conn):
        return {t.name: [tuple(r) for r in conn.execute(select(t))]
                for t in Base.metadata.sorted_tables}

    def resign(self, data):
        body = data.rsplit(b'-- sha256 ', 1)[0]
        return io.BytesIO(body + b'-- sha256 ' + hashlib.sha256(body).hexdigest().encode() + b'\n')

    def test_round_trip_preserves_users_and_all_records(self):
        with self.app.app_context():
            engine = get_engine()
            with engine.begin() as conn:
                self.seed(conn)
                expected = self.snapshot(conn)
            with export_backup(engine) as dump:
                data = dump.read()
                self.assertNotIn(b'INSERT INTO `users`', data)
                self.assertNotIn(b'DELETE FROM `users`', data)
                self.assertNotIn(b'argon2', data)
                with engine.begin() as conn:
                    conn.execute(text("UPDATE events SET name = 'changed'"))
                    conn.execute(text("INSERT INTO events (id, name) VALUES (103, 'extra')"))
                counts, cleared = restore_backup(engine, io.BytesIO(data))
                self.assertEqual(1, counts['events'])
                self.assertEqual(0, cleared)
            with engine.connect() as conn:
                self.assertEqual(expected, self.snapshot(conn))

    def test_rejects_corruption_sql_users_and_truncation_without_changes(self):
        with self.app.app_context():
            engine = get_engine()
            with engine.begin() as conn:
                self.seed(conn)
                expected = self.snapshot(conn)
            with export_backup(engine) as dump:
                data = dump.read()
            for invalid in (data[:-50], data.replace(b'validated', b'bad'),
                            data.replace(b'COMMIT;', b'DELETE FROM `users`;\nCOMMIT;')):
                # A text change to hex-encoded values needs a concrete checksum mutation.
                if invalid == data:
                    invalid = data.replace(b'COMMIT;', b'COMMIT; -- bad')
                with self.assertRaises((BackupError, ValueError)):
                    restore_backup(engine, io.BytesIO(invalid))
                with engine.connect() as conn:
                    self.assertEqual(expected, self.snapshot(conn))

    def test_bulk_rows_and_transportation_audit_round_trip(self):
        with self.app.app_context():
            engine = get_engine()
            with engine.begin() as conn:
                self.seed(conn)
                conn.execute(Base.metadata.tables['events'].insert(),
                             [{'id': 1000 + i, 'name': 'Event {}'.format(i)} for i in range(205)])
                conn.execute(text('INSERT INTO attestation_participants (id, event_id) VALUES (201, 101)'))
                conn.execute(text("INSERT INTO participant_transportation (event_id, attestation_participant_id, direction, mode, revision, updated_by_user_id) VALUES (101, 201, 'to_mmrc', 'bus', 1, :user)"), {'user': self.admin})
                conn.execute(text("INSERT INTO participant_transportation_history (event_id, attestation_participant_id, direction, action, revision, previous_value_json, new_value_json, changed_by_user_id, changed_by_username) VALUES (101, 201, 'to_mmrc', 'set', 1, :previous, :new, :user, 'admin')"),
                             {'previous': '{"mode":null}', 'new': '{"mode":"bus"}', 'user': self.admin})
                expected = self.snapshot(conn)
            with export_backup(engine) as dump:
                restore_backup(engine, dump)
            with engine.connect() as conn:
                self.assertEqual(expected, self.snapshot(conn))

    def test_schema_mismatch_rejected(self):
        with self.app.app_context():
            engine = get_engine()
            with export_backup(engine) as dump:
                data = dump.read()
            with engine.begin() as conn:
                conn.execute(text('CREATE TABLE unexpected_table (id INTEGER PRIMARY KEY)'))
            try:
                with self.assertRaisesRegex(BackupError, 'schema version'):
                    restore_backup(engine, io.BytesIO(data))
            finally:
                # MySQL tests share a disposable database across fixtures.
                # This deliberately unmodeled table is not dropped by Base.
                with engine.begin() as conn:
                    conn.execute(text('DROP TABLE unexpected_table'))

    def test_constraint_failure_rolls_back_deletions_and_inserts(self):
        with self.app.app_context():
            engine = get_engine()
            with engine.begin() as conn:
                self.seed(conn)
                expected = self.snapshot(conn)
            with export_backup(engine) as dump:
                data = dump.read()
            # Change the batch's event FK to a nonexistent ID, with a valid checksum.
            data = data.replace(b'VALUES (102, 101,', b'VALUES (102, 999999,')
            with self.assertRaises(IntegrityError):
                restore_backup(engine, self.resign(data))
            with engine.connect() as conn:
                self.assertEqual(expected, self.snapshot(conn))

    def test_missing_users_rejected_without_modifying_accounts(self):
        with self.app.app_context():
            engine = get_engine()
            with engine.begin() as conn:
                self.seed(conn)
            with export_backup(engine) as dump:
                data = dump.read()
            # Replace the final imported_by_user_id field (username is NULL).
            data = data.replace((', {}, NULL);'.format(self.admin)).encode(), b', 999999, NULL);')
            with self.assertRaisesRegex(BackupError, 'users missing'):
                restore_backup(engine, self.resign(data))
            with engine.connect() as conn:
                self.assertEqual(self.admin, conn.execute(text('SELECT imported_by_user_id FROM import_batches')).scalar())
            counts, cleared = restore_backup(engine, self.resign(data), clear_missing_users=True)
            self.assertEqual(1, cleared)
            self.assertEqual(1, counts['import_batches'])
            with engine.connect() as conn:
                self.assertIsNone(conn.execute(text('SELECT imported_by_user_id FROM import_batches')).scalar())
                self.assertEqual(self.admin, conn.execute(text('SELECT id FROM users')).scalar())

    def test_admin_page_download_restore_and_csrf(self):
        token = self.fixture.csrf('/admin/backups')
        page = self.client.get('/admin/backups')
        self.assertIn(b'Backup &amp; Restore', page.data)
        self.assertIn(b'backups.css', page.data)
        self.assertIn(b'aria-current="page"', page.data)
        self.assertEqual(400, self.client.post('/admin/backups/export').status_code)
        response = self.client.post('/admin/backups/export', data={'csrf_token': token})
        self.assertEqual(200, response.status_code)
        self.assertIn('attachment;', response.headers['Content-Disposition'])
        self.assertEqual('no-store', response.headers['Cache-Control'])
        data = response.data
        response.close()
        restored = self.client.post('/admin/backups/restore', data={
            'csrf_token': token, 'confirmation': 'RESTORE', 'dump': (io.BytesIO(data), 'backup.sql')}, follow_redirects=True)
        self.assertIn(b'Existing users were preserved', restored.data)
        rejected = self.client.post('/admin/backups/restore', data={
            'csrf_token': token, 'confirmation': '', 'dump': (io.BytesIO(data), 'backup.sql')}, follow_redirects=True)
        self.assertIn(b'type RESTORE', rejected.data)

    def test_non_admin_and_anonymous_denied(self):
        self.fixture.logout()
        self.assertEqual(302, self.client.get('/admin/backups').status_code)
        for role in ('user', 'registration'):
            self.fixture.create_user('backup-' + role, role=role)
            self.fixture.login('backup-' + role, 'StrongPassword12!')
            self.assertEqual(403, self.client.get('/admin/backups').status_code)
            # Disable CSRF only for checking the independent authorization boundary.
            self.app.config['WTF_CSRF_ENABLED'] = False
            for action in ('export', 'restore'):
                self.assertEqual(403, self.client.post('/admin/backups/' + action).status_code)
            self.client.post('/logout')
            self.app.config['WTF_CSRF_ENABLED'] = True
