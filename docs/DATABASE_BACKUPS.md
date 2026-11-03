# Database backups excluding user accounts

Administrators can open **Settings → Backup & Restore** (`/admin/backups`).
Download SQL backup exports all tables except `users`, including empty tables,
audit history, manual overrides, and the current Alembic migration revision.
Volunteer roster and registration-verification snapshots are included, preserving
the source data used by volunteer shirt-size and transportation dashboard totals.
The database must use transactional InnoDB tables without triggers.

## Copy production data locally

1. Download a backup from production as an administrator.
2. Run the same application migrations against the local MySQL database, and
   sign in with its existing administrator account.
3. Open the local Backup & Restore page. Download a local backup before replacing data.
4. Select the production `.sql` file and type `RESTORE`. All events are replaced.
   Pause imports and editing during restore. User accounts are never imported,
   deleted, or modified.

By default, every referenced user ID must exist locally and refer to the same
person. Missing IDs cause a rollback. The optional **Clear references to user IDs
missing from this database** checkbox sets only missing nullable user references
to NULL. Audit usernames stored in the records remain intact. This is an explicit
exception to an exact copy; IDs that already exist are not remapped.

## Format and limits

- This is a data-only SQL dump, not a schema, filesystem, or server backup.
  Imported files on disk, server secrets, and configuration are not included.
- The restore endpoint accepts only files produced by this feature with matching
  schema, engine, migration revision, row totals, and SHA-256 integrity checksum.
  It parses a restricted SQL grammar and uses bound inserts; uploaded SQL is
  never executed. Arbitrary mysqldump files are not supported by this UI.
- Restore deletes/inserts in dependency order within one transaction, preserving
  primary keys. Any parse, integrity, or database constraint failure rolls back
  changes. Foreign key checks stay enabled. Auto-increment counters are not reset.
- Downloads use a consistent MySQL repeatable-read snapshot and temporary files;
  inserts are batched on restore. Backup files contain sensitive participant data.
- The application does not impose an upload file-size limit. Synchronous operations
  remain subject to the configured web-server timeout (120 seconds by default).
- Schema validation ignores environment-specific collation on Alembic's migration
  revision column. Application column definitions and migration revisions must match.
- CSRF and administrator checks protect export and restore, including when the
  development authentication bypass is enabled.

## Upgrade existing volunteer storage

Pause the app and imports, retain a pre-upgrade SQL backup and the existing
`STAGING_DIR/volunteers/` directory, then run with the environment's database and
staging configuration loaded:

```sh
.venv/bin/alembic upgrade head
.venv/bin/flask --app 'app:create_app()' migrate-volunteer-snapshots
```

Run the transfer once on the original environment before exporting a new backup
or restoring another environment's data. It imports all legacy snapshots in one
transaction, preserves their payloads, and renames committed files to
`.json.migrated`. Repeated runs do not duplicate data. Orphan event IDs, invalid
payloads, or files differing from existing database snapshots abort the transfer
without overwriting database records. Resolve those files before retrying.

Normal requests and SQL restore never read legacy files. Restore replaces the
snapshot table with the backup's contents, including an empty table, so leftover
files cannot attach stale volunteers to restored event IDs. Do not run the
legacy transfer after restoring unrelated events.

Both environments must have migration `a3d6f9b2c705` (or the same later revision)
before exchanging new backups. Older-schema SQL files remain incompatible with
the newer schema: restore them into a matching older environment, upgrade it,
transfer its original volunteer files if available, then export a new backup.
User accounts remain excluded; uploaded-by names inside snapshots are preserved.

Validation: `python -m unittest tests.test_database_backup.DatabaseBackupTests`.
Tests use an isolated SQLite database unless `MYSQL_TEST_DATABASE_URL` points to
a disposable MySQL database containing `test` in its name. That test database is
reset by the fixture; never point it at production.
