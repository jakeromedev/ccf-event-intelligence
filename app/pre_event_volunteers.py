"""Build cluster attendance from the shared volunteer roster and registration imports."""
from collections import Counter

from .pre_event_attendance import name_key
from .volunteer_registration import normalized, reconcile

PALETTE = ("#2563eb", "#7c3aed", "#0891b2", "#059669", "#d97706", "#db2777")


def cluster_roster(roster, imported=None):
    """Link only the unique name-and-contact identities verified by the volunteer workflow."""
    if not roster:
        return None, []
    fields = {normalized(field["name"]): i for i, field in enumerate(roster["fields"])}
    if "cluster" not in fields:
        raise ValueError('Upload a volunteer workbook with a "Cluster" column.')

    def cell(row, field):
        return row["cells"][fields[field]].strip() if field in fields else ""

    verification = reconcile(roster, imported) if imported else None
    counts, labels, participants, links = Counter(), {}, [], {}
    for row in roster["rows"]:
        name = " ".join(value for value in (cell(row, "first name"), cell(row, "last name")) if value)
        name = name or cell(row, "complete name")
        if not name:
            continue
        label = " ".join(cell(row, "cluster").split()) or "Unassigned"
        key = label.casefold()
        labels.setdefault(key, label)
        counts[key] += 1
        identity = name_key(str(row["number"]), "volunteer roster")
        participants.append(dict(identity=identity, color=key, name=name))
        if verification:
            matches = verification["results"][row["number"]]["matches"]
            if len(matches) == 1 and matches[0]["verified"]:
                links[matches[0]["Registration Code"]] = identity
    if not participants:
        raise ValueError("The volunteer workbook has no named volunteers.")
    registrants = []
    for row in (imported or {}).get("records", []):
        registrants.append(dict(ticket_code=row["Ticket Code"], first_name=row["First Name"], last_name=row["Last Name"],
                                attendance_identity=links.get(row["Registration Code"])))
    groups = [dict(label=labels[key], count=counts[key], swatch=PALETTE[index % len(PALETTE)])
              for index, key in enumerate(sorted(counts))]
    return dict(filename=roster["filename"], uploaded_at=roster["uploaded_at"], sheet=roster["sheet"],
                total=len(participants), colors=groups, participants=participants), registrants


def volunteer_registrants(imported):
    return [dict(ticket_code=row["Ticket Code"], first_name=row["First Name"], last_name=row["Last Name"])
            for row in (imported or {}).get("records", [])]
