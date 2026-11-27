"""Independent pre-event attendance summaries from Generated Tickets CSV exports."""
import csv
import json
import re
from io import StringIO

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.utils import secure_filename

from .aggregation import active_batch
from .auth import can_view_imports, import_mutation_required
from .db import get_db
from .pre_event_attendance import color_attendance, registrant_attendance
from .pre_event_colors import summarize_colors
from .pre_event_export import participant_colors_workbook
from .pre_event_volunteers import cluster_roster, volunteer_registrants
from .routes import get_event_or_404
from .time_utils import utc_now
from .volunteer_storage import load_snapshot, save_snapshot
from .volunteer_registration import normalized, parse_exports, read_csv

bp = Blueprint("pre_event", __name__)
MAX_BYTES = 10 * 1024 * 1024


def parse_tickets(content):
    """Read unique ticket codes and attendance using only the pre-event datetime field."""
    if len(content) > MAX_BYTES:
        raise ValueError("The CSV must be 10 MB or smaller.")
    try:
        reader = csv.reader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        headers = next(reader, [])
        keys = [re.sub(r"[^a-z0-9]", "", header.casefold()) for header in headers]
        if not keys or len(keys) != len(set(keys)):
            raise ValueError("The CSV must have a header row with unique column names.")
        # Accept spacing, hyphenation and capitalization variants from exports.
        required = ("ticketcode", "preeventcheckindatetime")
        if any(key not in keys for key in required):
            raise ValueError('Include "Ticket Code" and "Pre-Event Check-in Date Time" columns in the CSV.')
        code_index, datetime_index = (keys.index(key) for key in required)
        seen, tickets = set(), []
        for number, row in enumerate(reader, 2):
            if not any(value.strip() for value in row):
                continue
            if len(row) != len(headers):
                raise ValueError(f"Row {number} does not match the CSV column count.")
            code = row[code_index].strip().casefold()
            if not code:
                raise ValueError(f"Row {number} is missing its Ticket Code.")
            if code in seen:
                raise ValueError(f"Row {number} repeats a Ticket Code. Upload one row per ticket.")
            seen.add(code)
            tickets.append(dict(code=code, checked_in=bool(row[datetime_index].strip())))
        if not seen:
            raise ValueError("The CSV has no generated tickets.")
        return tickets
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("Upload a valid UTF-8 CSV exported from Generated Tickets.") from exc


def summarize_tickets(content):
    tickets = parse_tickets(content)
    return len(tickets), sum(ticket["checked_in"] for ticket in tickets)


@bp.before_request
def require_access():
    if not can_view_imports():
        abort(403)


@bp.url_value_preprocessor
def limit_upload(endpoint, values):
    if request.method == "POST":
        request.max_content_length = MAX_BYTES * (2 if endpoint == "pre_event.upload_volunteer_tickets" else 1) + 1024 * 1024


@bp.after_request
def private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _presentation(volunteer_mode=False):
    return dict(
        volunteer_mode=volunteer_mode,
        people_endpoint="pre_event.volunteer_people" if volunteer_mode else "pre_event.people",
        back_endpoint="pre_event.volunteer_index" if volunteer_mode else "pre_event.index",
        tickets_upload_endpoint="pre_event.upload_volunteer_tickets" if volunteer_mode else "pre_event.upload",
        group_upload_endpoint="pre_event.upload_volunteer_clusters" if volunteer_mode else "pre_event.upload_colors",
        export_endpoint="pre_event.export_volunteer_clusters" if volunteer_mode else "pre_event.export_colors",
        group_column="Cluster" if volunteer_mode else "Team color",
        group_label="cluster" if volunteer_mode else "color",
        group_plural="clusters" if volunteer_mode else "colors",
        person_label="volunteers" if volunteer_mode else "participants",
    )


def _page_state(event_id):
    event = get_event_or_404(event_id)
    db = get_db()
    report = db.execute("SELECT * FROM pre_event_snapshots WHERE event_id = ?", (event_id,)).fetchone()
    color_snapshot = db.execute("SELECT payload FROM pre_event_color_snapshots WHERE event_id = ?", (event_id,)).fetchone()
    color_report = json.loads(color_snapshot["payload"]) if color_snapshot else None
    batch = active_batch(db, event_id)
    registrants = db.execute(
        "SELECT ticket_code, first_name, last_name FROM registrants WHERE batch_id = ?",
        (batch["id"],),
    ).fetchall() if batch else []
    tickets = json.loads(report["tickets_json"]) if report and report["tickets_json"] is not None else None
    registrant_report = registrant_attendance(registrants, tickets, color_report) if batch else None
    attendance, attendance_message = None, None
    if color_report:
        if "participants" not in color_report:
            attendance_message = "Re-upload the Participant Color workbook to enable attendance matching."
        elif not report or report["tickets_json"] is None:
            attendance_message = "Upload the latest Generated Tickets CSV to calculate attendance per color."
        elif not batch:
            attendance_message = "Activate a Registrants import in this event’s Imports page to link ticket codes to participant names."
        else:
            attendance = color_attendance(color_report, tickets, registrants)
    return dict(event=event, active_batch=batch, report=report, color_report=color_report,
                attendance=attendance, attendance_message=attendance_message, registrant_report=registrant_report,
                source_registrants=registrants, registration_import=None, **_presentation())


def _volunteer_state(event_id):
    event = get_event_or_404(event_id)
    db = get_db()
    stored = db.execute("SELECT payload FROM pre_event_volunteer_snapshots WHERE event_id=?", (event_id,)).fetchone()
    report = json.loads(stored["payload"]) if stored else None
    tickets = report["tickets"] if report else None
    if report:
        report["tickets_json"] = json.dumps(tickets)
    roster, imported = load_snapshot(event_id), load_snapshot(event_id, registrations=True)
    grouped, registrants, message = None, volunteer_registrants(imported), None
    try:
        grouped, linked = cluster_roster(roster, imported)
        if grouped:
            registrants = linked
    except ValueError as exc:
        message = str(exc)
    attendance = None
    if not grouped:
        message = message or 'Upload the volunteers workbook with a Cluster column to view cluster attendance.'
    elif not imported:
        message = 'Upload volunteer Registrants with Generated Tickets to link volunteers to their clusters.'
    elif tickets is None:
        message = 'Upload the latest volunteer Generated Tickets CSV to calculate attendance per cluster.'
    else:
        attendance = color_attendance(grouped, tickets, registrants, group_label="cluster")
    return dict(event=event, active_batch=active_batch(db, event_id), report=report, color_report=grouped,
                attendance=attendance, attendance_message=message, registration_import=imported,
                registrant_report=registrant_attendance(registrants, tickets, grouped, group_label="cluster") if imported else None,
                source_registrants=registrants, **_presentation(True))


@bp.get("/events/<int:event_id>/pre-event")
def index(event_id):
    return _render_index(_page_state(event_id))


@bp.get("/events/<int:event_id>/pre-event/volunteers")
def volunteer_index(event_id):
    return _render_index(_volunteer_state(event_id))


def _render_index(state):
    overview = state["registrant_report"]
    percentage = round(overview["checked_in"] * 100 / overview["total"], 1) if overview and overview["total"] else 0
    return render_template("pre_event.html", **state, percentage=percentage,
                           pie_degrees=overview["checked_in"] * 360 / overview["total"] if overview and overview["total"] else 0)


@bp.get("/events/<int:event_id>/pre-event/people")
def people(event_id, volunteer_mode=False):
    state = _volunteer_state(event_id) if volunteer_mode else _page_state(event_id)
    scope = request.args.get("scope", "colors")
    metric = request.args.get("metric", "roster")
    color = request.args.get("color", "").casefold()
    labels = {"roster": "All volunteers" if volunteer_mode else "All participants", "checked_in": "Checked in",
              "not_checked_in": "Not checked in", "unmatched": "Unmatched volunteers" if volunteer_mode else "Unmatched participants",
              "ambiguous": "Ambiguous ticket matches"}
    if scope not in ("colors", "tickets", "unlinked", "registrants") or metric not in labels:
        abort(400, "Invalid attendance list.")
    if (scope != "colors" and (color or metric == "unmatched")) or (scope != "unlinked" and metric == "ambiguous"):
        abort(400, "Invalid attendance filter.")
    attendance = state["attendance"]
    if scope == "registrants":
        registrants = state["registrant_report"]
        if not registrants or (metric != "roster" and not registrants["available"]):
            abort(409, "Upload volunteer Registrants and Generated Tickets to view attendance names." if volunteer_mode
                  else "Activate a Registrants import and upload Generated Tickets to view attendance names.")
        rows = registrants["people"]
    elif scope == "colors" and metric == "roster" and not attendance:
        report = state["color_report"]
        if not report or "participants" not in report:
            abort(409, "Upload the volunteers workbook to view names." if volunteer_mode
                  else "Upload the Participant Color workbook to view names.")
        colors = {row["label"].casefold(): row["label"] for row in report["colors"]}
        rows = [dict(name=person.get("name") or "Name unavailable — re-upload the color workbook",
                     color=colors[person["color"]], status="unavailable", ticket_code="", note="Attendance is not available yet.")
                for person in report["participants"]]
    elif scope in ("tickets", "unlinked") and not attendance:
        if scope == "unlinked" or not state["report"] or not state["report"]["tickets_json"]:
            abort(409, "Upload both files and activate a Registrants import to view attendance names.")
        attendance = color_attendance(dict(total=0, colors=[], participants=[]),
                                      json.loads(state["report"]["tickets_json"]), state["source_registrants"], state["group_label"])
        rows = attendance["ticket_people"]
    elif attendance:
        rows = attendance[{"colors": "people", "tickets": "ticket_people", "unlinked": "unlinked_people"}[scope]]
    else:
        abort(409, state["attendance_message"] or "Upload both files to view attendance names.")
    if color:
        if not state["color_report"] or color not in {row["label"].casefold() for row in state["color_report"]["colors"]}:
            abort(400, "Invalid cluster." if volunteer_mode else "Invalid team color.")
        rows = [row for row in rows if row["color"].casefold() == color]
    if metric == "ambiguous":
        rows = [row for row in rows if row.get("ambiguous")]
    elif metric != "roster":
        rows = [row for row in rows if row["status"] == metric]
    rows = sorted(rows, key=lambda row: (row["name"].casefold(), row["ticket_code"]))
    title = labels[metric] + (" · " + color if color else "")
    if scope == "registrants" and metric == "roster":
        title = "All registrants"
    return render_template("pre_event_people.html", **state, rows=rows, list_title=title,
                           status_labels=dict(labels, unavailable="Unavailable"))


@bp.get("/events/<int:event_id>/pre-event/volunteers/people")
def volunteer_people(event_id):
    return people(event_id, volunteer_mode=True)


@bp.get("/events/<int:event_id>/pre-event/volunteers/clusters/export")
def export_volunteer_clusters(event_id):
    state = _volunteer_state(event_id)
    if state["attendance"] is None:
        abort(409, state["attendance_message"])
    return send_file(
        participant_colors_workbook(state["attendance"]["people"], "Volunteer Clusters", "Cluster"),
        as_attachment=True, download_name=f"volunteer-clusters-event-{event_id}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", max_age=0,
    )


@bp.get("/events/<int:event_id>/pre-event/colors/export")
def export_colors(event_id):
    state = _page_state(event_id)
    if state["attendance"] is None:
        abort(409, state["attendance_message"] or "Upload participant colors and Generated Tickets to export matched participants.")
    return send_file(
        participant_colors_workbook(state["attendance"]["people"]), as_attachment=True,
        download_name=f"participant-colors-event-{event_id}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        max_age=0,
    )


@bp.post("/events/<int:event_id>/pre-event/upload")
@import_mutation_required
def upload(event_id):
    get_event_or_404(event_id)
    db = get_db()
    try:
        file = request.files.get("tickets")
        if not file or not file.filename.lower().endswith(".csv"):
            raise ValueError("Choose a Generated Tickets .csv file.")
        tickets = parse_tickets(file.read(MAX_BYTES + 1))
        total, checked_in = len(tickets), sum(ticket["checked_in"] for ticket in tickets)
        filename = (secure_filename(file.filename) or "generated-tickets.csv")[:255]
        db.lock_event(event_id)
        db.execute("DELETE FROM pre_event_snapshots WHERE event_id = ?", (event_id,))
        db.execute(
            """INSERT INTO pre_event_snapshots (event_id, filename, uploaded_at, total, checked_in, tickets_json)
               VALUES (?, ?, ?, ?, ?, ?)""", (event_id, filename, utc_now(), total, checked_in, json.dumps(tickets)),
        )
        db.commit()
        flash("Pre-Event updated from the latest Generated Tickets upload.", "success")
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
    except SQLAlchemyError:
        db.rollback()
        flash("The upload could not be saved. Please try again. Your previous summary is unchanged.", "error")
    return redirect(url_for("pre_event.index", event_id=event_id))


@bp.post("/events/<int:event_id>/pre-event/colors/upload")
@import_mutation_required
def upload_colors(event_id):
    get_event_or_404(event_id)
    db = get_db()
    try:
        file = request.files.get("colors")
        if not file or not file.filename.lower().endswith(".xlsx"):
            raise ValueError("Choose a Participant Color .xlsx workbook.")
        summary = summarize_colors(file.read(MAX_BYTES + 1))
        summary.update(filename=(secure_filename(file.filename) or "participant-colors.xlsx")[:255],
                       uploaded_at=utc_now().isoformat())
        db.lock_event(event_id)
        db.execute("DELETE FROM pre_event_color_snapshots WHERE event_id = ?", (event_id,))
        db.execute("INSERT INTO pre_event_color_snapshots (event_id, payload) VALUES (?, ?)",
                   (event_id, json.dumps(summary, ensure_ascii=False)))
        db.commit()
        flash("Participant colors updated. Attendance uses the latest Generated Tickets upload.", "success")
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
    except SQLAlchemyError:
        db.rollback()
        flash("The color workbook could not be saved. Please try again. Your previous color summary is unchanged.", "error")
    return redirect(url_for("pre_event.index", event_id=event_id))


@bp.post("/events/<int:event_id>/pre-event/volunteers/upload")
@import_mutation_required
def upload_volunteer_tickets(event_id):
    event = get_event_or_404(event_id)
    db = get_db()
    try:
        file = request.files.get("tickets")
        if not file or not file.filename.lower().endswith(".csv"):
            raise ValueError("Choose a volunteer Generated Tickets .csv file.")
        content = file.read(MAX_BYTES + 1)
        tickets = parse_tickets(content)
        source = read_csv(content, file.filename, {"Event Name", "Slug", "Ticket Name", "Ticket Code"})
        event_names = {normalized(row["Event Name"]) for row in source}
        allowed = {normalized(event["name"]), normalized(event["name"] + " (Volunteers)")}
        if len(event_names) != 1 or not event_names.issubset(allowed):
            raise ValueError("The volunteer Generated Tickets must belong to this event.")
        if len({row["Slug"] for row in source}) != 1 or not all(row["Slug"] for row in source):
            raise ValueError("The volunteer tickets must share one event slug.")
        if any("volunteer" not in normalized(row["Ticket Name"]) for row in source):
            raise ValueError("Use the volunteer Generated Tickets export on the Volunteers tab.")
        registrations = request.files.get("registrants")
        imported = None
        if registrations and registrations.filename:
            imported = parse_exports(content, file.filename, registrations.read(MAX_BYTES + 1),
                                     registrations.filename, event["name"])
            imported["uploaded_by"] = current_user.username if current_user.is_authenticated else "Local operator"
        previous_import = imported or load_snapshot(event_id, registrations=True)
        if previous_import and any(row["Slug"] != previous_import["event_slug"] for row in source):
            raise ValueError("The volunteer tickets must match the saved volunteer Registrants event slug.")
        snapshot = dict(filename=(secure_filename(file.filename) or "volunteer-tickets.csv")[:255],
                        uploaded_at=utc_now().isoformat(), tickets=tickets,
                        total=len(tickets), checked_in=sum(ticket["checked_in"] for ticket in tickets))
        db.lock_event(event_id)
        if imported:
            save_snapshot(event_id, imported, registrations=True, commit=False)
        db.execute("DELETE FROM pre_event_volunteer_snapshots WHERE event_id=?", (event_id,))
        db.execute("INSERT INTO pre_event_volunteer_snapshots (event_id,payload) VALUES (?,?)",
                   (event_id, json.dumps(snapshot)))
        db.commit()
        flash("Volunteer pre-event attendance updated.", "success")
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
    except SQLAlchemyError:
        db.rollback()
        flash("The volunteer upload could not be saved. Previous uploads are unchanged.", "error")
    return redirect(url_for("pre_event.volunteer_index", event_id=event_id))


@bp.post("/events/<int:event_id>/pre-event/volunteers/clusters/upload")
@import_mutation_required
def upload_volunteer_clusters(event_id):
    from .volunteers import examine_workbook

    get_event_or_404(event_id)
    try:
        file = request.files.get("workbook")
        if not file or not file.filename:
            raise ValueError("Choose the volunteers .xlsx workbook.")
        roster = examine_workbook(file.read(MAX_BYTES + 1), file.filename)
        cluster_roster(roster)
        roster["uploaded_by"] = current_user.username if current_user.is_authenticated else "Local operator"
        save_snapshot(event_id, roster)
        flash("Volunteer clusters updated from the Volunteers Database sheet.", "success")
    except ValueError as exc:
        get_db().rollback()
        flash(str(exc), "error")
    except SQLAlchemyError:
        get_db().rollback()
        flash("The volunteer workbook could not be saved. The previous roster is unchanged.", "error")
    return redirect(url_for("pre_event.volunteer_index", event_id=event_id))
