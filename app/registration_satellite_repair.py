"""Recover missing imported satellite answers from retained provider data."""

import json

from .attestation_identity import reconcile_attestation_participants
from .classifier import classify_affiliation, clean
from .curation import rebuild_batch_curation
from .importer import (
    _assert_manual_assignments_preserved,
    _manual_assignment_snapshot,
    normalize_export_rows,
)


def repair_registration_satellites(db, batch_id, apply=False):
    """Preview by default; callers own the transaction when applying repairs."""
    batch = db.execute("SELECT event_id FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None:
        raise ValueError("The import batch does not exist.")
    changes = []
    for record in db.execute("SELECT * FROM registrants WHERE batch_id = ?", (batch_id,)).fetchall():
        if clean(record["b1g_satellite_raw"]) or clean(record["satellite_name"]):
            continue
        try:
            source = json.loads(record["source_data_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(source, dict):
            continue
        _, rows = normalize_export_rows(list(source), [(2, source)])
        row = rows[0][1]
        classification = classify_affiliation(row)
        if not clean(row.get("B1g Satellite")) or not classification.satellite_name:
            continue
        changes.append((record["id"], row, classification))

    if apply and changes:
        protected = _manual_assignment_snapshot(db, batch["event_id"])
        links = db.execute(
            "SELECT normalized_name, directory_id FROM satellites WHERE batch_id = ?",
            (batch_id,),
        ).fetchall()
        for record_id, row, classification in changes:
            db.execute(
                "UPDATE registrants SET b1g_satellite_raw = ?, affiliation = ?, "
                "satellite_name = ?, source_data_json = ? WHERE id = ?",
                (row["B1g Satellite"], classification.affiliation,
                 classification.satellite_name, json.dumps(row, ensure_ascii=False), record_id),
            )
        rebuild_batch_curation(db, batch_id)
        # Retain existing directory decisions when replacing derived aggregates.
        for link in links:
            if link["directory_id"] is not None:
                db.execute(
                    "UPDATE satellites SET directory_id = ? WHERE batch_id = ? AND normalized_name = ?",
                    (link["directory_id"], batch_id, link["normalized_name"]),
                )
        reconcile_attestation_participants(db, batch["event_id"], batch_id)
        _assert_manual_assignments_preserved(db, batch["event_id"], protected)
    return {"batch_id": batch_id, "recoverable_records": len(changes), "applied": apply}
