"""Event-scoped volunteer snapshots included in transactional SQL backups."""
import json
import re
from pathlib import Path

import click
from flask import current_app

from .db import get_db


def load_snapshot(event_id, registrations=False):
    row = get_db().execute(
        "SELECT payload FROM volunteer_snapshots WHERE event_id = ? AND kind = ?",
        (event_id, "registrations" if registrations else "roster"),
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def save_snapshot(event_id, report, registrations=False, commit=True):
    db = get_db()
    if not db.lock_event(event_id):
        raise ValueError("Volunteer snapshot event does not exist.")
    kind = "registrations" if registrations else "roster"
    payload = json.dumps(report, ensure_ascii=False)
    db.execute("DELETE FROM volunteer_snapshots WHERE event_id = ? AND kind = ?", (event_id, kind))
    db.execute("INSERT INTO volunteer_snapshots (event_id, kind, payload) VALUES (?, ?, ?)",
               (event_id, kind, payload))
    if commit:
        db.commit()


def migrate_legacy_snapshots():
    """Explicit one-time transfer; never load legacy files during normal reads/restore."""
    folder = Path(current_app.config["STAGING_DIR"]) / "volunteers"
    db = get_db()
    migrated = []
    try:
        for path in sorted(folder.glob("*.json")):
            match = re.fullmatch(r"(\d+)(-registrations)?\.json", path.name)
            if not match:
                continue
            event_id, registrations = int(match[1]), bool(match[2])
            if not db.lock_event(event_id):
                raise ValueError(f"Legacy snapshot {path.name} has no matching event; resolve it before migration.")
            report = json.loads(path.read_text(encoding="utf-8"))
            required = ("records",) if registrations else ("fields", "rows")
            if not isinstance(report, dict) or any(not isinstance(report.get(key), list) for key in required):
                raise ValueError(f"Invalid legacy snapshot: {path.name}")
            existing = load_snapshot(event_id, registrations)
            if existing is not None and existing != report:
                raise ValueError(f"Legacy snapshot {path.name} differs from database data; refusing to overwrite.")
            if existing is None:
                save_snapshot(event_id, report, registrations, commit=False)
            migrated.append(path)
        db.commit()
    except Exception:
        db.rollback()
        raise
    # Archive only after commit. A rerun after interruption compares payloads safely.
    for path in migrated:
        path.rename(path.with_suffix(".json.migrated"))
    return len(migrated)


def init_app(app):
    @app.cli.command("migrate-volunteer-snapshots")
    def migrate_command():
        """Move this environment's legacy volunteer JSON files into SQL storage."""
        try:
            count = migrate_legacy_snapshots()
        except (ValueError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Migrated and archived {count} volunteer snapshots.")
