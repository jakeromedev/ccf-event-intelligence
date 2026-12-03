# B1G Admin Internal System

A privacy-conscious, event-based dashboard whose Phase 1 MVP is complete and
whose Phase 2 production-readiness foundations are implemented. Production
acceptance remains gated by the unresolved decisions and target-environment
verification in `docs/PHASE_2_DECISIONS.md` and
`docs/PRODUCTION_ACCEPTANCE.md`. The standalone Analytics module has been removed;
the main dashboard and Satellite reporting remain available.

## Runtime architecture

- Application/runtime data: MySQL 8 + SQLAlchemy; schema: Alembic only.
- Local development: `run.py` and a local MySQL database.
- Automated tests: isolated SQLite plus the complete suite against disposable MySQL.
- Staging/production: Gunicorn in the supplied OCI container, behind an explicit
  trusted HTTPS reverse proxy, with secure environment-driven configuration.
- Operations: minimal liveness/readiness, JSON logs, CI, checksummed backup/
  guarded restore tooling, deployment/rollback/incident/UAT runbooks.

SQLite is not an application or production database. It remains only for
isolated tests and reading the retained historical source during one-time transfer.

## Phase 1 features

- Three required CSV upload slots with header-based export detection
- Server-side schema, identifier, relationship, and consistency validation
- Atomic batch activation: a failed or incomplete batch never replaces active data
- Deterministic, batch-scoped unique-person curation with complete raw-source traceability
- Conservative satellite normalization with source-variation auditing and multi-satellite support
- Event management with isolated import history and one active batch per Event
- Import History records the signed-in uploader for new batches; historical
  imports without attribution show "Not recorded". The recorded username is
  preserved if the account is renamed or removed and is searchable in history.
- Switchable processed import batches with administrator-controlled batch deletion
- Event-scoped Event Date and Participant Target settings
- Unique participant, unique volunteer, raw-registration, target, progress, and remaining-slot metrics
- Participant-only Gender, Life Stage, and event-date Age distributions with Unknown reconciliation
- Configurable Event-scoped Satellite Datasets with independent participant targets
- Read-only event dashboard JSON at `/events/<event_id>/dashboard`
- Registrant and checked-in attendance metrics
- Approved CCF Main, Local Satellite, International Satellite, Non-CCF, and Unknown classification
- Dynamic satellite ranking and attendance rates
- Separate import-quality and curation-quality reporting with duplicate/source drill-downs
- Permission-protected Admin Tables for Registrants, Generated Tickets, and Buyers
- Server-side Admin Table search, filters, sorting, pagination, column controls, and curated-source inspection

## MySQL development setup

Python 3.9 or newer and MySQL 8.0.16+ are required. Create a dedicated database
and account; use a different password outside local development.

This workspace includes a native (non-containerized) MySQL 8.4 installation
under the Git-ignored `instance/` directory. Start it and load the local-only
connection settings with:

```sh
.venv/bin/python scripts/local_mysql.py start
. instance/mysql.env
```

Use `status` or `stop` in place of `start` to inspect or stop the server. The
server is bound to `127.0.0.1:3306`; its data, configuration, logs, and local
credentials are not committed. The SQL below is only needed when provisioning
a different MySQL installation.

```sql
CREATE DATABASE ccf_events
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;
CREATE USER 'ccf_app'@'localhost' IDENTIFIED BY 'change-this-password';
GRANT ALL PRIVILEGES ON ccf_events.* TO 'ccf_app'@'localhost';
```

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export DATABASE_URL='mysql+pymysql://ccf_app:change-this-password@127.0.0.1:3306/ccf_events'
.venv/bin/alembic upgrade head
.venv/bin/flask --app 'app:create_app()' db-check
.venv/bin/flask --app 'app:create_app()' admin-init
.venv/bin/python run.py
```

Open <http://127.0.0.1:5050>. Create or open an Event, then use its **Imports** workspace to upload all three CSV exports.

`DATABASE_URL` is required. Credentials, host, port, and database name are not
stored in the repository. SQLAlchemy uses pooled, pre-pinged connections. Flask
startup verifies configuration but never creates or alters schema; run Alembic
explicitly for every deployment.

The terminal-only `admin-init` command creates the single `admin` account and
prints its generated password. Running it again resets that same account's
password, invalidates its existing sessions, and never creates another admin.
Browser registrations always create pending standard-user accounts; the admin
approves them from **Users** in the application navigation. See
[Authentication and user approval](docs/AUTHENTICATION.md) for the complete workflow
and security model.

The default is port `5050` because macOS AirPlay Receiver commonly reserves port `5000`. To select another port:

```sh
CCF_DASHBOARD_PORT=8000 .venv/bin/python run.py
```

To import the three provided project CSVs from the command line:

```sh
.venv/bin/python scripts/import_provided.py
```

## Transfer the existing SQLite data

First back up the MySQL database and verify that the Alembic-managed application
tables are empty. Then run:

```sh
export DATABASE_URL='mysql+pymysql://ccf_app:change-this-password@127.0.0.1:3306/ccf_events'
.venv/bin/alembic upgrade head
.venv/bin/python scripts/migrate_sqlite_to_mysql.py \
  --source instance/ccf_dashboard.sqlite3
```

The copier opens SQLite read-only, preserves primary keys, copies all 12 tables
in dependency order, validates counts/ID ranges/ownership/uniqueness and
dashboard/Data Quality snapshots, and verifies MySQL auto-increment state. It
aborts if any destination application table is non-empty. Logical orphan
diagnostics for buyer references and ticket codes are reported but are not
treated as migration failures because they are valid Data Quality findings.
The source SQLite file is never deleted or modified.

To rebuild derived curation for a historical batch or Event:

```sh
.venv/bin/python scripts/rebuild_curation.py --batch-id 12
.venv/bin/python scripts/rebuild_curation.py --event-id 3
```

## Bus embarkation imports

The **Imports** page also accepts the **event_bus_registrants CSV** under
**Bus Embarkation** (UTF-8, up to 5 MB / 5,000 rows). Upload the full export,
including Id, Event Slug, Embarkation Date, Bus Name, Registration Code,
Ticket Code, and Check-in Datetime. The source Event Slug must match the active
registration import. Registration and ticket codes match participants; missing
or conflicting matches and invalid rows appear as skipped in the results.
Bus records are saved by Event and export Id, so repeated uploads are unchanged
or update existing records. Boarding times are interpreted in Manila time;
blank times indicate no recorded boarding. Recent uploads and their row results
remain available on Imports. Approved import operators with transportation
permissions can upload. Apply `.venv/bin/alembic upgrade head` before use.

Under **Public bus verification** in the same section, set or change the shared
password and copy the public verification link. This password is separate from
the public dashboard password; changing or disabling it revokes remembered
browser access. The public flow is **Choose bus → Participant list → Verify Bus
Embarkation**. Buses are grouped by bus name and embarkation date from imported
records. The roster shows full names and Pending, Verified, or Not verified.
Swipe right (or choose **Verified**) to verify; swipe left (or choose **Not
verified**) otherwise. Decisions save immediately, and **Previous participant**
lets coordinators correct a decision. Existing uploaded check-in times do not
automatically verify anyone. Repeated identical imports retain verification;
moving a participant to another bus or date resets that record to Pending.
Reopening verification resumes only Pending participants and shows the bus's
saved totals. A fully reviewed bus opens its completion summary; choose
**Review saved decisions** to revisit earlier choices. Returning with browser
Back or Forward refreshes saved statuses. Simultaneous or outdated edits require
reloading the roster before continuing.

The participant list also offers **Edit status** for each person. Choose
Verified, Not verified, or Pending and save; badges and bus totals update in
place. Pending returns the person to the verification queue. These corrections
use the same shared-password access, revision checks, and decision history.

## Pre-Event check-ins

Open an event and select **Pre-Event** in the sidebar. Upload a Generated Tickets
UTF-8 CSV with **Ticket Code** and **Pre-Event Check-in Date Time** columns
(spacing, capitalization, and hyphen variants are accepted), up to 10 MB.
The single pie chart uses all registrants in the event’s active Registrants
import as its base quantity. A registrant is checked in when their Ticket Code
matches a non-empty pre-event datetime in the latest ticket upload. Blank
datetimes and missing ticket matches count as not checked in. Extra generated
tickets without a registrant are excluded from the chart. Its clickable counts
open the same registrant population and attendance filters.

Each successful upload replaces that event's saved summary; rejected uploads
keep the previous summary. Ticket codes must be present and unique. The page
uses the existing Imports viewing and upload permissions. Run
`.venv/bin/alembic upgrade head` before using the new page. These uploads are
independent of the main event imports.

On the same page, upload a **Participant Color .xlsx** workbook (up to 10 MB)
to see attendance by **Team Color**. The participant sheet
must have **Team Color**, **First name**, and **Last name** headers in row 1.
Ticket Codes from the latest Generated Tickets upload link to participant names
through the event’s active Registrants import, then to the color workbook by
normalized first and last name. The table shows roster size, checked in, not
checked in, and unmatched participants for each color. Only the Generated Tickets
**Pre-Event Check-in Date Time** determines attendance; the workbook’s **Check In**
checkbox is ignored. Ambiguous names are left unmatched. Tickets without a unique
color-roster match (including how many are checked in) are reported separately.
Lodge headings and side summary tables are excluded; missing colors
appear as **Unassigned**. Duplicate participant names must be resolved before
uploading. The latest color upload replaces only the color summary, independently
of the Generated Tickets upload. Updating either upload recalculates the table.
Uploads saved before attendance matching was added must be uploaded again;
the old summaries do not retain the identities needed for matching.
Click any attendance count to open its participant list, filtered by color and
attendance status. The list includes ticket codes and explains unresolved
matches. Names are retained from color workbook uploads so unmatched roster
participants can also be identified. Tickets with no named registrant show
their ticket code and a missing-name explanation.
The color table also shows a clickable check-in rate: checked-in participants
divided by that color’s full roster, including unmatched participants.
Use **Export Excel** in Participant colors to download matched participants,
grouped alphabetically by color and sorted by full name within each color.
The workbook includes team color, name, attendance, and ticket code. Unmatched
participants are excluded.

The **Volunteers** tab provides the same pre-event chart, clickable attendance
lists, rates, unmatched-column toggle, and Excel export grouped by **Cluster**.
It reuses the event's saved **Volunteers Database** workbook and volunteer
registration import. Upload a volunteer Generated Tickets CSV on this tab;
optionally include the corresponding Registrants or Buyers CSV to update the
volunteer registration base. Volunteer ticket uploads are stored separately
from participant tickets. Uploading a workbook with a **Cluster** column here
also updates the shared Volunteers roster.

The volunteer pie chart uses the uploaded volunteer registrants as its base.
Cluster matching uses the existing unique name plus email/phone identity checks;
uncertain matches stay unmatched. Cluster rates use each cluster's full roster.
Exports include matched volunteers only, sorted by cluster and then full name.
Apply migrations before using the new tab with `.venv/bin/alembic upgrade head`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The default suite uses an isolated SQLAlchemy test database. To run the full
integration suite against MySQL, provide a disposable database whose name
contains `test`; the suite drops and recreates its application tables:

```sh
export MYSQL_TEST_DATABASE_URL='mysql+pymysql://ccf_test:password@127.0.0.1:3306/ccf_events_test'
.venv/bin/python -m unittest discover -s tests -v
```

Never point this variable at production. Operational timestamps are stored as
naive UTC `DATETIME` values and converted to `Asia/Manila` (`PHT`) for display.
MySQL connections explicitly use UTC so database- and application-generated
timestamps follow the same storage convention.

Staged uploads and the retained SQLite rollback artifact remain under
`instance/`, which is excluded from version control. Dashboard analytics remain
aggregated and privacy-limited. Complete source-row values are available only
through the permission-protected Admin Tables module; deployments can connect
their identity provider through `ADMIN_TABLES_AUTHORIZER`.

## Module documentation

- [Documentation index](docs/README.md)
- [Project Phase Checklists](docs/PHASE_CHECKLISTS.md)
- [Event Dashboard module](docs/DASHBOARD_MODULE.md)
- [Event Imports module](docs/EVENT_IMPORTS_MODULE.md)
- [Current Database Structure](docs/CURRENT_DATABASE_STRUCTURE.md)
- [Admin Tables module](docs/ADMIN_TABLES_MODULE.md)
- [Registrations module](docs/REGISTRATIONS_MODULE.md)
- [Authentication and user approval](docs/AUTHENTICATION.md)
- [Production deployment runbook](docs/DEPLOYMENT_RUNBOOK.md)
