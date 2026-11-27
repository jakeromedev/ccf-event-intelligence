"""Reconcile the latest uploaded ticket check-ins with participant color identities."""
from collections import defaultdict
import hashlib
import json
import unicodedata


def name_key(first, last):
    parts = [" ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())
             for value in (first, last)]
    if not all(parts):
        return None
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def registrant_attendance(registrants, tickets=None, color_report=None, group_label="color"):
    """Use every active imported registrant as the attendance denominator."""
    flags = {ticket["code"]: ticket["checked_in"] for ticket in tickets or []}
    colors = {row["label"].casefold(): row["label"] for row in (color_report or {}).get("colors", [])}
    assignments = {person["identity"]: colors[person["color"]]
                   for person in (color_report or {}).get("participants", [])}
    people = []
    for row in registrants:
        code = str(row["ticket_code"] or "").strip().casefold()
        known = tickets is not None
        checked = bool(flags.get(code, False))
        people.append(dict(
            name=" ".join(str(row[key] or "").strip() for key in ("first_name", "last_name")).strip() or "Name unavailable",
            ticket_code=code,
            color=assignments.get(row.get("attendance_identity") or name_key(row["first_name"], row["last_name"]), f"Not in {group_label} roster"),
            status=("checked_in" if checked else "not_checked_in") if known else "unavailable",
            note=("No matching ticket in the latest upload; counted as not checked in."
                  if known and code not in flags else "Attendance is not available yet." if not known else ""),
        ))
    checked_in = sum(person["status"] == "checked_in" for person in people)
    return dict(total=len(people), checked_in=checked_in, not_checked_in=len(people) - checked_in,
                people=people, available=tickets is not None)


def color_attendance(color_report, tickets, registrants, group_label="color"):
    """Match one ticket to one roster person; leave ambiguous names unresolved."""
    by_code, codes_by_person, names = {}, defaultdict(set), {}
    for row in registrants:
        code = str(row["ticket_code"] or "").strip().casefold()
        identity = row.get("attendance_identity") or name_key(row["first_name"], row["last_name"])
        if code:
            names[code] = " ".join(str(row[key] or "").strip() for key in ("first_name", "last_name")).strip()
        if code and identity:
            by_code[code] = identity
            codes_by_person[identity].add(code)
    roster = {person["identity"]: person["color"] for person in color_report["participants"]}
    rows = {color["label"].casefold(): dict(color, checked_in=0, not_checked_in=0, unmatched=color["count"])
            for color in color_report["colors"]}
    people = {person["identity"]: dict(
        name=person.get("name") or next((names[code] for code in sorted(codes_by_person[person["identity"]])),
                                       "Name unavailable — re-upload the color workbook"),
        color=rows[person["color"]]["label"], status="unmatched", ticket_code="",
        note="No uniquely linked ticket in the latest upload.",
    ) for person in color_report["participants"]}
    ticket_people, unlinked_people = [], []
    unmatched_tickets = unmatched_checked_in = ambiguous_tickets = 0
    for ticket in tickets:
        code = ticket["code"]
        identity = by_code.get(code)
        ambiguous = identity is not None and len(codes_by_person[identity]) != 1
        color = roster.get(identity)
        ticket_person = dict(name=names.get(code) or "Name unavailable", ticket_code=code,
                             color=rows[color]["label"] if color is not None else f"Not in {group_label} roster",
                             status="checked_in" if ticket["checked_in"] else "not_checked_in",
                             note="" if identity else "No named registrant linked to this ticket in the active import.",
                             ambiguous=ambiguous)
        ticket_people.append(ticket_person)
        if color is None or ambiguous:
            unmatched_tickets += 1
            unmatched_checked_in += int(ticket["checked_in"])
            ambiguous_tickets += int(ambiguous)
            if ambiguous:
                ticket_person["note"] = f"Multiple registrations share this identity; {group_label} attendance is unresolved."
            elif identity:
                ticket_person["note"] = f"No unique identity match in the {group_label} roster."
            unlinked_people.append(ticket_person)
            continue
        row = rows[color]
        row["checked_in" if ticket["checked_in"] else "not_checked_in"] += 1
        row["unmatched"] -= 1
        people[identity].update(status=ticket_person["status"], ticket_code=code, note="")
    result = list(rows.values())
    return dict(colors=result, total=color_report["total"],
                checked_in=sum(row["checked_in"] for row in result),
                not_checked_in=sum(row["not_checked_in"] for row in result),
                unmatched=sum(row["unmatched"] for row in result),
                unmatched_tickets=unmatched_tickets, unmatched_checked_in=unmatched_checked_in,
                ambiguous_tickets=ambiguous_tickets, people=list(people.values()),
                ticket_people=ticket_people, unlinked_people=unlinked_people)
