"""Excel-backed volunteer review; no volunteer CRUD or registration mutations."""

import json
import os
import tempfile
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .aggregation import active_batch
from .auth import can_view_imports, import_mutation_required
from .db import get_db
from .routes import get_event_or_404
from .time_utils import utc_now
from .volunteer_registration import RegistrationImportError, parse_exports, reconcile

bp = Blueprint("volunteers", __name__)
SHEET = "Volunteers Database"
MAX_BYTES = 10 * 1024 * 1024


class VolunteerWorkbookError(ValueError):
    pass


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def examine_workbook(content, filename):
    """Keep source columns and row numbers; ignore blank rows, never deduplicate."""
    if not filename.lower().endswith(".xlsx"):
        raise VolunteerWorkbookError("Choose an Excel .xlsx file. Save older .xls files as .xlsx first.")
    if len(content) > MAX_BYTES:
        raise VolunteerWorkbookError("The workbook must be 10 MB or smaller.")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
                raise VolunteerWorkbookError("This workbook is too large when expanded.")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        if SHEET not in workbook.sheetnames:
            raise VolunteerWorkbookError('The workbook must contain a sheet named "Volunteers Database".')
        sheet = workbook[SHEET]
        # Some Google Sheets exports omit dimensions; others include formatted empty rows.
        sheet.reset_dimensions()
        source = sheet.iter_rows()
        header = next(source, ())
        if not header or len(header) > 100:
            raise VolunteerWorkbookError("Use a header in row 1 with no more than 100 columns.")
        labels = [_text(cell.value) for cell in header]
        if not any(label.strip() for label in labels):
            raise VolunteerWorkbookError("The first row must contain field names.")
        rows, kinds = [], [Counter() for _ in labels]
        for number, cells in enumerate(source, 2):
            if number > 20001 or len(cells) > 100:
                raise VolunteerWorkbookError("The sheet must have at most 20,000 data rows and 100 columns.")
            if len(cells) > len(labels) and any(c.value is not None for c in cells[len(labels):]):
                raise VolunteerWorkbookError("Some data columns have no header in row 1. Add their field names first.")
            values = [cell.value for cell in cells[:len(labels)]]
            values += [None] * (len(labels) - len(values))
            if not any(_text(value).strip() for value in values):
                continue
            for index, value in enumerate(values):
                if not _text(value).strip():
                    continue
                kind = ("Date/time" if isinstance(value, (date, datetime)) else
                        "Boolean" if isinstance(value, bool) else
                        "Number" if isinstance(value, (int, float)) else "Text")
                kinds[index][kind] += 1
            rows.append({"number": number, "cells": [_text(value) for value in values]})
        if not rows:
            raise VolunteerWorkbookError("Volunteers Database has no populated data rows.")
        fields = []
        for index, label in enumerate(labels):
            populated = sum(kinds[index].values())
            fields.append(dict(column=get_column_letter(index + 1), name=label or "Unnamed field",
                               types=", ".join(kinds[index]) or "Empty", filled=populated,
                               missing=len(rows) - populated,
                               distinct=len({r["cells"][index] for r in rows if r["cells"][index].strip()})))
        notes = []
        for field in fields:
            if not field["filled"]:
                notes.append(f'{field["column"]}: {field["name"]} is entirely empty.')
            if ", " in field["types"]:
                notes.append(f'{field["column"]}: {field["name"]} contains mixed cell types ({field["types"]}).')
        if "Shirt Sizes" in labels and "Shirt Size" in labels:
            a, b = labels.index("Shirt Sizes"), labels.index("Shirt Size")
            differences = sum(r["cells"][a].strip() != r["cells"][b].strip() for r in rows)
            notes.append(f'Two shirt-size fields are present; {differences} rows differ. Both are preserved.')
        role_index = next((i for i, label in enumerate(labels) if label.startswith("Role")), None)
        if role_index is not None:
            roles = Counter(r["cells"][role_index].strip() for r in rows)
            notes.append("Observed roles: " + ", ".join(f"{name or 'Blank'} ({count})" for name, count in roles.items()) + ".")
        duplicates = [name for name, count in Counter(labels).items() if count > 1]
        if duplicates:
            notes.append("Repeated field names are preserved by column: " + ", ".join(duplicates))
        return dict(filename=Path(filename.replace("\\", "/")).name, sheet=SHEET,
                    fields=fields, rows=rows, notes=notes, uploaded_at=utc_now().isoformat())
    except VolunteerWorkbookError:
        raise
    except (BadZipFile, KeyError, ValueError, TypeError, OSError, EOFError) as exc:
        raise VolunteerWorkbookError("This file could not be read. Upload a valid, unencrypted .xlsx workbook.") from exc
    except Exception as exc:
        # XML/parser errors must not expose workbook contents or become a server error.
        raise VolunteerWorkbookError("This workbook could not be parsed. Re-save it as .xlsx and try again.") from exc
    finally:
        if workbook is not None:
            workbook.close()


def snapshot_path(event_id, registrations=False):
    suffix = "-registrations" if registrations else ""
    return Path(current_app.config["STAGING_DIR"]) / "volunteers" / f"{int(event_id)}{suffix}.json"


def save_snapshot(event_id, report, registrations=False):
    path = snapshot_path(event_id, registrations=registrations)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@bp.before_request
def require_access():
    if not can_view_imports():
        abort(403)


@bp.url_value_preprocessor
def limit_upload(endpoint, values):
    # Runs before global CSRF validation reads the multipart form.
    if request.method == "POST":
        request.max_content_length = MAX_BYTES * (2 if endpoint == "volunteers.upload_registrations" else 1) + 1024 * 1024


@bp.after_request
def private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/events/<int:event_id>/volunteers")
def index(event_id):
    event = get_event_or_404(event_id)
    path = snapshot_path(event_id)
    report = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    registration_path = snapshot_path(event_id, registrations=True)
    registration_import = json.loads(registration_path.read_text(encoding="utf-8")) if registration_path.exists() else None
    verification = reconcile(report, registration_import) if report and registration_import else None
    if verification:
        for name in ("Registration status", "Registration code", "Ticket code", "Payment status"):
            report["fields"].append(dict(name=name, types="Text"))
        for row in report["rows"]:
            result = verification["results"][row["number"]]
            row["verification"] = result
            row["cells"].extend([
                result["status"],
                "; ".join(item["Registration Code"] for item in result["matches"]),
                "; ".join(item["Ticket Code"] for item in result["matches"]),
                "; ".join(item["payment_status"] for item in result["matches"]),
            ])
    query = request.args.get("q", "").strip()[:100]
    rows = report["rows"] if report else []
    filters, selected_filters = [], {}
    field_names = [" ".join(field["name"].split()).casefold()
                   for field in report["fields"]] if report else []
    primary = []
    for name in ("last name", "first name", "registration status", "cluster", "committee",
                 "role (core, ftv, ptv)", "role", "contact number", "email address", "shirt size"):
        if name in field_names:
            primary.append(field_names.index(name))
    # Older workbooks without separate names keep their source name intact.
    separate_names = "last name" in field_names and "first name" in field_names
    if not separate_names and "complete name" in field_names:
        primary.insert(0, field_names.index("complete name"))
    secondary = [i for i, name in enumerate(field_names)
                 if i not in primary and not (separate_names and name == "complete name")]
    visible_columns = primary + secondary
    default_sort = field_names.index("last name") if "last name" in field_names else None
    sort = request.args.get("sort", default_sort, type=int)
    if sort not in visible_columns:
        sort = default_sort
    direction = "desc" if request.args.get("direction") == "desc" else "asc"
    for key, label, aliases in (
        ("registration_status", "Registration", ("registration status",)),
        ("cluster", "Cluster", ("cluster",)),
        ("committee", "Committee", ("committee",)),
        ("role", "Role", ("role (core, ftv, ptv)", "role")),
        ("shirt_size", "Shirt size", ("shirt size", "shirt sizes")),
    ):
        column = next((field_names.index(name) for name in aliases if name in field_names), None)
        if column is None:
            continue
        selected = request.args.get(key, "").strip()[:200]
        options = sorted({row["cells"][column].strip() for row in rows
                          if row["cells"][column].strip()}, key=str.casefold)
        if selected and selected not in options:
            options.append(selected)
        filters.append(dict(key=key, label=label, column=column,
                            options=options, selected=selected))
        if selected:
            selected_filters[key] = selected
    for item in filters:
        if item["selected"]:
            rows = [row for row in rows
                    if row["cells"][item["column"]].strip() == item["selected"]]
    if query:
        rows = [row for row in rows if any(query.casefold() in value.casefold() for value in row["cells"])]
    if sort is not None:
        first_name = field_names.index("first name") if "first name" in field_names else None

        def sort_key(row):
            value = row["cells"][sort].strip()
            if report["fields"][sort]["types"] == "Number":
                try:
                    number = Decimal(value)
                    key = (0, number) if number.is_finite() else (1, value.casefold())
                except InvalidOperation:
                    key = (1, value.casefold())
            else:
                key = (1, value.casefold())
            return key, row["cells"][first_name].strip().casefold() if first_name is not None else "", row["number"]

        populated = [row for row in rows if row["cells"][sort].strip()]
        blanks = [row for row in rows if not row["cells"][sort].strip()]
        rows = sorted(populated, key=sort_key, reverse=direction == "desc") + blanks
    pages = max(1, (len(rows) + 24) // 25)
    page = min(max(1, request.args.get("page", 1, type=int) or 1), pages)
    return render_template("volunteers.html", event=event, active_batch=active_batch(get_db(), event_id),
                           report=report, rows=rows[(page-1)*25:page*25], total=len(rows),
                           query=query, page=page, pages=pages,
                           filters=filters, selected_filters=selected_filters,
                           columns=dict(primary=primary, secondary=secondary),
                           sort=sort, direction=direction,
                           registration_import=registration_import, verification=verification)


@bp.post("/events/<int:event_id>/volunteers/registrations")
@import_mutation_required
def upload_registrations(event_id):
    event = get_event_or_404(event_id)
    try:
        if not snapshot_path(event_id).exists():
            raise RegistrationImportError("Upload the Excel volunteer roster first.")
        tickets, registrants = request.files.get("tickets"), request.files.get("registrants")
        if tickets is None or registrants is None or not tickets.filename or not registrants.filename:
            raise RegistrationImportError("Select both Generated Tickets and Registrants CSV files.")
        imported = parse_exports(tickets.stream.read(MAX_BYTES + 1), tickets.filename,
                                 registrants.stream.read(MAX_BYTES + 1), registrants.filename, event["name"])
        imported["uploaded_by"] = current_user.username if current_user.is_authenticated else "Local operator"
        save_snapshot(event_id, imported, registrations=True)
    except RegistrationImportError as exc:
        flash(str(exc), "error")
    else:
        flash(f'Checked {imported["registrant_count"]} registrants against {imported["ticket_count"]} tickets.', "success")
    return redirect(url_for("volunteers.index", event_id=event_id))


@bp.post("/events/<int:event_id>/volunteers/upload")
@import_mutation_required
def upload(event_id):
    get_event_or_404(event_id)
    file = request.files.get("workbook")
    try:
        if file is None or not file.filename:
            raise VolunteerWorkbookError("Choose the volunteers Excel workbook first.")
        report = examine_workbook(file.stream.read(MAX_BYTES + 1), file.filename)
        report["uploaded_by"] = current_user.username if current_user.is_authenticated else "Local operator"
        save_snapshot(event_id, report)
    except VolunteerWorkbookError as exc:
        flash(str(exc), "error")
    else:
        flash(f'Loaded {len(report["rows"])} volunteer rows from Volunteers Database.', "success")
    return redirect(url_for("volunteers.index", event_id=event_id))
