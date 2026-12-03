"""Event-scoped bus embarkation CSV imports. Callers commit the transaction."""
import csv
import io
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

MAX_BYTES = 5 * 1024 * 1024
HEADERS = (
    "Id", "Event Name", "Event Slug", "Embarkation Date", "Bus Name",
    "Registration Code", "Ticket Code", "Ticket Status", "First Name", "Last Name",
    "Email Address", "Check-in Datetime", "Created By", "Created At", "Updated By", "Updated At",
)


class BusEmbarkationError(ValueError):
    pass


def parse_bus_csv(content):
    if not content or len(content) > MAX_BYTES:
        raise BusEmbarkationError("Choose a nonempty bus embarkation CSV no larger than 5 MB.")
    try:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), strict=True)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not set(HEADERS).issubset(headers):
            raise BusEmbarkationError("Use the event bus registrants CSV with Id, Event Slug, Embarkation Date, Bus Name, Registration Code, Ticket Code, and Check-in Datetime columns.")
        rows = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise BusEmbarkationError("A CSV row has missing or extra columns.")
            if any(value.strip() for value in row.values()):
                rows.append({key: value.strip() for key, value in row.items()})
            if len(rows) > 5000:
                raise BusEmbarkationError("Upload no more than 5,000 rows at once.")
    except (UnicodeError, csv.Error) as exc:
        raise BusEmbarkationError("Upload a valid UTF-8 CSV export.") from exc
    if not rows:
        raise BusEmbarkationError("The CSV has no data rows.")
    return rows


def _checkin(value):
    if not value:
        return None
    local = datetime.strptime(value, "%B %d, %Y %I:%M %p")
    return local.replace(tzinfo=ZoneInfo("Asia/Manila")).astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ")


def import_bus_embarkations(db, event_id, content, filename, user_id):
    rows = parse_bus_csv(content)
    db.lock_event(event_id)
    if not db.is_mysql:
        db.execute("UPDATE events SET id = id WHERE id = ?", (event_id,))
    batch = db.execute("SELECT id, event_slug FROM import_batches WHERE event_id = ? AND status = 'active'", (event_id,)).fetchone()
    if not batch:
        raise BusEmbarkationError("Activate a registration import for this Event first.")
    if not batch["event_slug"] or any(row["Event Slug"] != batch["event_slug"] for row in rows):
        raise BusEmbarkationError("The CSV must belong to the same source Event as the active registration import.")
    indexes = defaultdict(lambda: defaultdict(set))
    for record in db.execute(
        "SELECT r.registration_code, r.ticket_code, link.attestation_participant_id "
        "FROM registrants r JOIN attestation_participant_registrants link "
        "ON link.registrant_id = r.id AND link.batch_id = r.batch_id "
        "WHERE link.event_id = ? AND r.batch_id = ?", (event_id, batch["id"]),
    ).fetchall():
        for header, column in (("Registration Code", "registration_code"), ("Ticket Code", "ticket_code")):
            value = str(record[column] or "").strip().casefold()
            if value:
                indexes[header][value].add(record["attestation_participant_id"])
    existing = {record["source_id"]: record for record in db.execute(
        "SELECT * FROM bus_embarkations WHERE event_id = ?", (event_id,),
    ).fetchall()}
    duplicates = Counter(row["Id"] for row in rows)
    report = {"total": len(rows), "counts": dict(imported=0, updated=0, unchanged=0, skipped=0), "rows": []}
    import_id = db.execute(
        "INSERT INTO bus_embarkation_imports (event_id, filename, report_json, created_by_user_id) "
        "VALUES (?, ?, '{}', ?)", (event_id, filename[:255], user_id),
    ).lastrowid
    for number, row in enumerate(rows, 2):
        item = dict(row=number, name=" ".join(filter(None, (row["First Name"], row["Last Name"]))),
                    bus=row["Bus Name"], date=row["Embarkation Date"], checkin=row["Check-in Datetime"])
        candidates = set()
        for key in ("Registration Code", "Ticket Code"):
            candidates.update(indexes[key].get(row[key].casefold(), ()))
        reason = None
        try:
            embarkation_date = date.fromisoformat(row["Embarkation Date"]).isoformat()
            checked_in_at = _checkin(row["Check-in Datetime"])
        except ValueError:
            reason = "Invalid embarkation date or check-in time"
        if not row["Id"] or len(row["Id"]) > 100 or not row["Bus Name"] or len(row["Bus Name"]) > 255:
            reason = "Missing or invalid Id / Bus Name"
        elif duplicates[row["Id"]] > 1:
            reason = "Duplicate Id in CSV"
        elif len(candidates) != 1:
            reason = "Ambiguous registration / ticket codes" if candidates else "No matching registrant"
        if reason:
            item.update(status="skipped", reason=reason)
        else:
            participant_id = next(iter(candidates))
            source_json = json.dumps(row, sort_keys=True, ensure_ascii=False)
            previous = existing.get(row["Id"])
            if previous and previous["source_data_json"] == source_json and previous["attestation_participant_id"] == participant_id:
                item["status"] = "unchanged"
            else:
                values = (participant_id, embarkation_date, row["Bus Name"], checked_in_at, source_json, import_id)
                if previous:
                    reset = (previous["attestation_participant_id"] != participant_id
                             or previous["embarkation_date"] != embarkation_date
                             or previous["bus_name"] != row["Bus Name"])
                    status = "pending" if reset else previous["verification_status"]
                    db.execute(
                        "UPDATE bus_embarkations SET attestation_participant_id = ?, embarkation_date = ?, "
                        "bus_name = ?, checked_in_at = ?, source_data_json = ?, import_id = ?, "
                        "verification_status = ?, verification_revision = verification_revision + 1, "
                        "verified_at = ? WHERE id = ?",
                        values + (status, None if reset else previous["verified_at"], previous["id"]),
                    )
                    if reset and previous["verification_status"] != "pending":
                        db.execute(
                            "INSERT INTO bus_embarkation_verification_history "
                            "(embarkation_id, previous_status, new_status, revision, source) "
                            "VALUES (?, ?, 'pending', ?, 'import')",
                            (previous["id"], previous["verification_status"], previous["verification_revision"] + 1),
                        )
                    item["status"] = "updated"
                else:
                    db.execute(
                        "INSERT INTO bus_embarkations (attestation_participant_id, embarkation_date, bus_name, "
                        "checked_in_at, source_data_json, import_id, event_id, source_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        values + (event_id, row["Id"]),
                    )
                    item["status"] = "imported"
        report["counts"][item["status"]] += 1
        report["rows"].append(item)
    db.execute("UPDATE bus_embarkation_imports SET report_json = ? WHERE id = ?", (json.dumps(report), import_id))
    return import_id, report
