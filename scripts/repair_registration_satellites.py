#!/usr/bin/env python3
"""Recover satellite answers missed by older importers; defaults to preview."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app
from app.aggregation import active_batch
from app.db import get_db
from app.registration_satellite_repair import repair_registration_satellites
from app.satellite_aliases import link_confirmed_satellite_aliases
from app.satellite_analytics import canonical_satellite_metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--batch-id", type=int)
    scope.add_argument("--event-name", help="Exact Event name; repairs its active batch.")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with create_app().app_context():
        db = get_db()
        try:
            batch_id = args.batch_id
            if args.event_name:
                events = db.execute("SELECT id FROM events WHERE name = ?", (args.event_name,)).fetchall()
                if len(events) != 1:
                    raise ValueError("Event name must match exactly one Event.")
                batch = active_batch(db, events[0]["id"])
                if batch is None:
                    raise ValueError("The Event has no active batch.")
                batch_id = batch["id"]
            before = canonical_satellite_metrics(db, batch_id)["needs_mapping"]
            # Validate alias targets before any repair writes.
            link_confirmed_satellite_aliases(db, batch_id)
            result = repair_registration_satellites(db, batch_id, apply=args.apply)
            result.update(link_confirmed_satellite_aliases(db, batch_id, apply=args.apply))
            result["needs_mapping_before"] = before
            if args.apply:
                result["needs_mapping_after"] = canonical_satellite_metrics(db, batch_id)["needs_mapping"]
                db.commit()
        except Exception:
            db.rollback()
            raise
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
