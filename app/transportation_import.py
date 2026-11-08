"""TOS workbook updates using durable transportation audit writes."""
import io
import json
import re
from collections import Counter, defaultdict
from zipfile import ZipFile, BadZipFile

from openpyxl import load_workbook

from .aggregation import active_batch
from .transportation import TransportationError, resolve_transportation, update_transportation


def keyword_mode(value):
    text = str(value or "").casefold()
    matches = [mode for pattern, mode in (
        (r"\bbus\b", "bus"), (r"\bcarpool\b", "carpool"),
        (r"\bpublic\s+transportation\b", "public_transportation"),
    ) if re.search(pattern, text)]
    return matches[0] if len(matches) == 1 else None


def import_transportation_workbook(db, event_id, actor_id, content):
    if len(content) > 5 * 1024 * 1024:
        raise TransportationError("Workbook must be no larger than 5 MB.")
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024:
                raise TransportationError("Workbook contents are too large.")
        workbook = load_workbook(io.BytesIO(content))
    except (BadZipFile, ValueError, KeyError) as exc:
        raise TransportationError("Upload a valid .xlsx workbook.") from exc
    if "Transpo" not in workbook.sheetnames:
        raise TransportationError("The workbook must contain the Transpo sheet.")
    sheet = workbook["Transpo"]
    required = {"C2": "Email Address", "I2": "Action",
                "J2": "Transportation From Ccf To Mmrc", "K2": "Transportation From Mmrc To Ccf"}
    if any(str(sheet[cell].value or "").strip().casefold() != header.casefold() for cell, header in required.items()):
        raise TransportationError("Use the TOS layout: email in C, Action in I, updated trips in J/K, headers on row 2.")
    if sheet.max_row > 5002:
        raise TransportationError("Import at most 5,000 rows at a time.")
    db.lock_event(event_id)
    # Establish an outer transaction before the per-person savepoints on SQLite.
    if not db.is_mysql:
        db.execute("UPDATE events SET id = id WHERE id = ?", (event_id,))
    batch = active_batch(db, event_id)
    if batch is None:
        raise TransportationError("Activate a registration import first.")
    identities = defaultdict(set)
    for row in db.execute(
        "SELECT link.attestation_participant_id, r.source_data_json FROM attestation_participant_registrants link "
        "JOIN registrants r ON r.id = link.registrant_id AND r.batch_id = link.batch_id "
        "WHERE link.event_id = ? AND link.batch_id = ?", (event_id, batch["id"]),
    ).fetchall():
        email = str(json.loads(row["source_data_json"] or "{}").get("Email Address") or "").strip().casefold()
        if email:
            identities[email].add(row["attestation_participant_id"])
    emails = Counter(str(sheet.cell(n, 3).value or "").strip().casefold() for n in range(3, sheet.max_row + 1))
    counts = dict(updated=0, unchanged=0, skipped=0)
    for n in range(3, sheet.max_row + 1):
        if not any(sheet.cell(n, col).value is not None for col in range(1, 13)):
            continue
        email = str(sheet.cell(n, 3).value or "").strip().casefold()
        changes = {direction: mode for column, direction in ((10, "to_mmrc"), (11, "from_mmrc"))
                   if sheet.cell(n, column).data_type != "f" and (mode := keyword_mode(sheet.cell(n, column).value))}
        if not changes or not email or emails[email] != 1 or len(identities[email]) != 1:
            counts["skipped"] += 1
            continue
        person = next(iter(identities[email]))
        state = resolve_transportation(db, event_id, person)
        result = update_transportation(
            db, event_id, person, changes, changed_by_user_id=actor_id,
            expected_batch_id=batch["id"],
            expected_revisions={d: state["trips"][d]["revision"] for d in changes},
            reason="TOS workbook import, Transpo row {}".format(n),
        )
        if result["changed"]:
            sheet.cell(n, 9).value = "Systems - Updated"
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return output, counts
