"""Validate paired volunteer exports and conservatively reconcile roster identities."""

import csv
import re
from collections import Counter, defaultdict
from io import StringIO
from pathlib import Path

from .time_utils import utc_now
from .transportation import IMPORT_HEADERS

MAX_CSV_BYTES = 10 * 1024 * 1024
STATUSES = ("Registered", "Pending validation", "Needs review", "Not found")


class RegistrationImportError(ValueError):
    pass


def normalized(value):
    return " ".join(str(value or "").casefold().split())


def phone(value):
    value = re.sub(r"\D", "", str(value or ""))
    if value.startswith("63") and len(value) == 12:
        value = "0" + value[2:]
    elif value.startswith("9") and len(value) == 10:
        value = "0" + value
    return value if len(value) >= 10 else ""


def read_csv(content, filename, required):
    if not filename.lower().endswith(".csv") or len(content) > MAX_CSV_BYTES:
        raise RegistrationImportError("Choose a CSV file of 10 MB or smaller for each export.")
    try:
        reader = csv.DictReader(StringIO(content.decode("utf-8-sig")), strict=True)
        headers = reader.fieldnames or []
        if len(set(headers)) != len(headers) or not required.issubset(headers):
            raise RegistrationImportError(f"{Path(filename).name}: missing or duplicate headers. Choose the correct export.")
        rows = []
        for row in reader:
            if len(rows) >= 20000:
                raise RegistrationImportError("Each export must contain at most 20,000 rows.")
            if None in row or any(value is None for value in row.values()):
                raise RegistrationImportError("A CSV row does not match its header. Re-export the file.")
            if any(value.strip() for value in row.values()):
                rows.append({key: value.strip() for key, value in row.items()})
        if not rows:
            raise RegistrationImportError("Both exports must contain data rows.")
        return rows
    except (UnicodeError, csv.Error) as exc:
        raise RegistrationImportError("The exports must be valid UTF-8 CSV files.") from exc


def parse_exports(ticket_content, ticket_filename, registrant_content, registrant_filename, event_name):
    tickets = read_csv(ticket_content, ticket_filename, {
        "Event Name", "Slug", "Ticket Code", "Ticket Name", "Ticket Status", "Payment Status"})
    source_rows = read_csv(registrant_content, registrant_filename, {"Event Name"})
    buyer_export = "Buyer Reference Number" in source_rows[0] and "Registration Code" not in source_rows[0]
    buyer_issues = {}
    if buyer_export:
        buyers = read_csv(registrant_content, registrant_filename, {
            "Event Name", "Slug", "Buyer Reference Number", "Buyer Name", "Email Address", "Mobile Number", "Payment Status"})
        refs = [row["Buyer Reference Number"] for row in buyers]
        if "" in refs or len(refs) != len(set(refs)):
            raise RegistrationImportError("Buyers contains blank or duplicate Buyer Reference Numbers.")
        if any("Buyer Reference Number" not in row for row in tickets):
            raise RegistrationImportError("Generated Tickets must include Buyer Reference Number.")
        grouped = defaultdict(list)
        for ticket in tickets:
            if ticket["Buyer Reference Number"]:
                grouped[ticket["Buyer Reference Number"]].append(ticket)
        if set(grouped) != set(refs):
            raise RegistrationImportError("Buyer references do not match. Upload matching Generated Tickets and Buyers exports.")
        registrants = []
        for buyer in buyers:
            ref = buyer["Buyer Reference Number"]
            for ticket in grouped[ref]:
                code = "Buyer {} / {}".format(ref, ticket["Ticket Code"])
                row = {"Event Name": buyer["Event Name"], "Event Slug": buyer["Slug"],
                       "Registration Code": code, "Ticket Code": ticket["Ticket Code"],
                       "Ticket Status": ticket["Ticket Status"], "First Name": buyer["Buyer Name"],
                       "Last Name": "", "Email Address": buyer["Email Address"],
                       "Mobile Number": buyer["Mobile Number"], "Buyer Reference Number": ref}
                issues = []
                if len(grouped[ref]) != 1:
                    issues.append("Buyer purchased multiple tickets; individual registrants need verification.")
                if normalized(buyer["Payment Status"]) != normalized(ticket["Payment Status"]):
                    issues.append("Payment status differs between exports.")
                if ticket.get("Buyer Name") and normalized(ticket["Buyer Name"]) != normalized(buyer["Buyer Name"]):
                    issues.append("Buyer name differs between exports.")
                buyer_issues[code] = " ".join(issues)
                registrants.append(row)
    else:
        registrants = read_csv(registrant_content, registrant_filename, {
        "Event Name", "Event Slug", "Registration Code", "Ticket Code", "Ticket Status",
        "First Name", "Last Name", "Email Address", "Mobile Number"})
    names = {normalized(row["Event Name"]) for row in tickets + registrants}
    allowed = {normalized(event_name), normalized(event_name + " (Volunteers)")}
    slugs = {row["Slug"] for row in tickets} | {row["Event Slug"] for row in registrants}
    if len(names) != 1 or not names.issubset(allowed) or len(slugs) != 1 or "" in slugs:
        raise RegistrationImportError("Both exports must belong to this Event and share the same event slug.")
    if any("volunteer" not in normalized(row["Ticket Name"]) for row in tickets):
        raise RegistrationImportError("Use the volunteer ticket export for this page.")
    for rows, key in ((tickets, "Ticket Code"), (registrants, "Registration Code"),
                      (registrants, "Ticket Code")):
        codes = [row[key] for row in rows]
        if "" in codes or len(codes) != len(set(codes)):
            raise RegistrationImportError(f"The exports contain blank or duplicate {key} values.")
    by_ticket = {row["Ticket Code"]: row for row in tickets}
    records = []
    for row in registrants:
        ticket = by_ticket.get(row["Ticket Code"])
        if ticket is None:
            raise RegistrationImportError("A registrant's Ticket Code is missing from Generated Tickets. Upload matching exports.")
        record = {key: row[key] for key in (
            "Registration Code", "Ticket Code", "First Name", "Last Name", "Email Address", "Mobile Number")}
        record["transportation"] = {
            header: row.get(header, "")
            for headers in IMPORT_HEADERS.values() for header in headers
        }
        if buyer_export:
            record["Buyer Reference Number"] = row["Buyer Reference Number"]
            record["identity_source"] = "buyer"
        record.update(ticket_status=ticket["Ticket Status"], payment_status=ticket["Payment Status"])
        ticket_state = normalized(ticket["Ticket Status"])
        payment = normalized(ticket["Payment Status"])
        if buyer_issues.get(row["Registration Code"]):
            status, reason = "Needs review", buyer_issues[row["Registration Code"]]
        elif ticket_state != normalized(row["Ticket Status"]):
            status, reason = "Needs review", "Ticket status differs between the two exports."
        elif ticket_state == "assigned" and payment == "payment validated":
            status, reason = "Registered", "Assigned ticket and validated payment."
        elif ticket_state == "pre-assigned" and payment == "for payment validation":
            status, reason = "Pending validation", "Registration exists; payment validation is pending."
        else:
            status, reason = "Needs review", "Ticket/payment state does not confirm successful registration."
        if buyer_export:
            reason += " Matched through Buyer Reference Number; identity comes from Buyers."
        record.update(status=status, reason=reason)
        records.append(record)
    return dict(ticket_filename=Path(ticket_filename.replace("\\", "/")).name,
                registrant_filename=Path(registrant_filename.replace("\\", "/")).name,
                source_type="buyers" if buyer_export else "registrants",
                event_name=tickets[0]["Event Name"], event_slug=next(iter(slugs)),
                ticket_count=len(tickets), registrant_count=len(registrants),
                unlinked_tickets=len(tickets) - len(registrants), records=records,
                uploaded_at=utc_now().isoformat())


def reconcile(roster, imported):
    """Require a unique name + contact match; never confirm fuzzy/name-only matches."""
    fields = {normalized(field["name"]): i for i, field in enumerate(roster["fields"])}

    def cell(row, name):
        return row["cells"][fields[name]] if name in fields else ""

    indexes = {kind: defaultdict(set) for kind in ("email", "phone", "name")}
    for row in roster["rows"]:
        first, last = normalized(cell(row, "first name")), normalized(cell(row, "last name"))
        name = normalized(first + " " + last) if first and last else normalized(cell(row, "complete name"))
        for kind, key in (("email", normalized(cell(row, "email address"))),
                          ("phone", phone(cell(row, "contact number"))), ("name", name)):
            if key:
                indexes[kind][key].add(row["number"])
    candidates = defaultdict(list)
    unmatched = []
    for record in imported["records"]:
        name = normalized(record["First Name"] + " " + record["Last Name"])
        emails = indexes["email"].get(normalized(record["Email Address"]), set())
        phones = indexes["phone"].get(phone(record["Mobile Number"]), set())
        names = indexes["name"].get(name, set())
        matches = emails | phones | names
        if not matches:
            unmatched.append(dict(record, reason="No matching volunteer in the Excel roster."))
            continue
        verified = len(matches) == 1 and bool(names & (emails | phones))
        evidence = "Name + " + ("email" if emails else "phone") if verified else "Uncertain identity match"
        for number in matches:
            candidates[number].append(dict(record, verified=verified, evidence=evidence))
    results = {}
    for row in roster["rows"]:
        matches = candidates[row["number"]]
        if not matches:
            result = dict(status="Not found", reason="No matching registrant in the uploaded exports.", matches=[])
        elif len(matches) > 1 or not matches[0]["verified"]:
            result = dict(status="Needs review", reason="Multiple matches or identity needs verification.", matches=matches)
        else:
            result = dict(status=matches[0]["status"], reason=matches[0]["reason"], matches=matches)
        results[row["number"]] = result
    counts = Counter(result["status"] for result in results.values())
    return dict(results=results, counts={status: counts[status] for status in STATUSES}, unmatched=unmatched)
