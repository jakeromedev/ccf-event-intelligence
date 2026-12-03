"""Shared-password bus rosters and durable public embarkation verification."""
import json
import re
from datetime import date

from flask import (
    Blueprint, abort, current_app, g, jsonify, make_response, redirect,
    render_template, request, url_for,
)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import SQLAlchemyError

from .db import get_db
from .models import verify_password_hash

bp = Blueprint("public_bus", __name__, url_prefix="/public/events/<int:event_id>/bus-embarkation")
ACCESS_SECONDS = 7 * 24 * 60 * 60
STATUS_LABELS = {"pending": "Pending", "verified": "Verified", "not_verified": "Not verified"}


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="public-bus-access-v1")


def _cookie_name(event_id):
    return f"public_bus_access_{event_id}"


def has_access(event):
    try:
        payload = _serializer().loads(request.cookies.get(_cookie_name(event["id"]), ""), max_age=ACCESS_SECONDS)
    except (BadSignature, SignatureExpired):
        return False
    return isinstance(payload, dict) and payload.get("event_id") == event["id"] and payload.get("version") == event["public_bus_access_version"]


@bp.before_request
def gate():
    event_id = request.view_args["event_id"]
    event = get_db().execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not event or not event["public_bus_password_hash"]:
        abort(404)
    g.bus_event = event
    if request.endpoint != "public_bus.access" and not has_access(event):
        if request.endpoint in {"public_bus.save_verification", "public_bus.edit_status"}:
            return jsonify(error="Access expired. Enter the bus verification password again.",
                           access_url=url_for("public_bus.access", event_id=event_id)), 401
        return redirect(url_for("public_bus.access", event_id=event_id))


@bp.after_request
def private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _natural_name(name):
    return [(0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"(\d+)", name.casefold())]


@bp.route("", methods=("GET", "POST"))
def access(event_id):
    event = g.bus_event
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) <= 128 and verify_password_hash(event["public_bus_password_hash"], password):
            response = redirect(url_for("public_bus.access", event_id=event_id))
            response.set_cookie(
                _cookie_name(event_id),
                _serializer().dumps(dict(event_id=event_id, version=event["public_bus_access_version"])),
                max_age=ACCESS_SECONDS, httponly=True,
                secure=current_app.config["SESSION_COOKIE_SECURE"], samesite="Lax",
                path=url_for("public_bus.access", event_id=event_id),
            )
            return response
        error = "The bus verification password is incorrect."
    if error or not has_access(event):
        return make_response(render_template("public_bus_access.html", event=event, password_error=error), 401 if error else 200)
    groups = get_db().execute(
        "SELECT bus_name, embarkation_date, COUNT(*) total, "
        "SUM(CASE WHEN verification_status = 'verified' THEN 1 ELSE 0 END) verified "
        "FROM bus_embarkations WHERE event_id = ? GROUP BY bus_name, embarkation_date", (event_id,),
    ).fetchall()
    groups = sorted(groups, key=lambda row: (row["embarkation_date"], _natural_name(row["bus_name"])))
    return render_template("public_bus_select.html", event=event, groups=groups)


def group_rows(event_id):
    bus_name = request.args.get("bus", "").strip()
    embarkation_date = request.args.get("date", "")
    try:
        date.fromisoformat(embarkation_date)
    except ValueError:
        abort(400, "Choose a valid embarkation date.")
    if not bus_name or len(bus_name) > 255:
        abort(400, "Choose a bus.")
    records = get_db().execute(
        "SELECT id, bus_name, embarkation_date, source_data_json, verification_status, verification_revision "
        "FROM bus_embarkations WHERE event_id = ? AND bus_name = ? AND embarkation_date = ?",
        (event_id, bus_name, embarkation_date),
    ).fetchall()
    if not records:
        abort(404)
    people = []
    for record in records:
        source = json.loads(record["source_data_json"])
        name = " ".join(str(source.get(key) or "").strip() for key in ("First Name", "Last Name")).strip()
        people.append(dict(id=record["id"], name=name or "Name not provided",
                           status=record["verification_status"], revision=record["verification_revision"],
                           edit_url=url_for("public_bus.edit_status", event_id=event_id, record_id=record["id"]),
                           save_url=url_for("public_bus.save_verification", event_id=event_id, record_id=record["id"])))
    people.sort(key=lambda person: (person["name"].casefold(), person["id"]))
    return records[0]["bus_name"], embarkation_date, people


@bp.get("/bus")
def roster(event_id):
    bus, embarkation_date, people = group_rows(event_id)
    counts = {key: sum(person["status"] == key for person in people) for key in STATUS_LABELS}
    return render_template("public_bus_roster.html", event=g.bus_event, bus=bus, date=embarkation_date,
                           people=people, counts=counts, status_labels=STATUS_LABELS)


@bp.get("/verify")
def verify(event_id):
    bus, embarkation_date, people = group_rows(event_id)
    counts = {key: sum(person["status"] == key for person in people) for key in STATUS_LABELS}
    review_all = request.args.get("review") == "1"
    queue = people if review_all else [person for person in people if person["status"] == "pending"]
    return render_template("public_bus_verify.html", event=g.bus_event, bus=bus, date=embarkation_date,
                           people=queue, review_all=review_all,
                           roster_summary=dict(total=len(people), counts=counts))


@bp.post("/records/<int:record_id>/verify")
def save_verification(event_id, record_id):
    return _save_status(event_id, record_id, {"verified", "not_verified"})


@bp.post("/records/<int:record_id>/status")
def edit_status(event_id, record_id):
    return _save_status(event_id, record_id, set(STATUS_LABELS))


def _save_status(event_id, record_id, allowed_statuses):
    payload = request.get_json(silent=True)
    if (not isinstance(payload, dict) or not isinstance(payload.get("status"), str)
            or payload.get("status") not in allowed_statuses
            or type(payload.get("revision")) is not int):
        return jsonify(error="Provide a verification decision and the current revision."), 400
    db = get_db()
    try:
        db.lock_event(event_id)
        if not db.is_mysql:
            db.execute("UPDATE events SET id = id WHERE id = ?", (event_id,))
        # Recheck under the lock so a password rotation revokes in-flight writes.
        event = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not event["public_bus_password_hash"] or not has_access(event):
            db.rollback()
            return jsonify(error="Access changed. Enter the bus verification password again.",
                           access_url=url_for("public_bus.access", event_id=event_id)), 401
        record = db.execute("SELECT * FROM bus_embarkations WHERE event_id = ? AND id = ?", (event_id, record_id)).fetchone()
        if not record:
            db.rollback()
            abort(404)
        if (record["verification_revision"] != payload["revision"]
                or record["bus_name"] != payload.get("bus") or record["embarkation_date"] != payload.get("date")):
            db.rollback()
            return jsonify(error="This roster or decision changed in another session. Reload the roster before continuing."), 409
        status = payload["status"]
        revision = record["verification_revision"]
        if record["verification_status"] != status:
            revision += 1
            db.execute(
                "UPDATE bus_embarkations SET verification_status = ?, verification_revision = ?, "
                "verified_at = CASE WHEN ? = 'pending' THEN NULL ELSE CURRENT_TIMESTAMP END WHERE id = ?",
                (status, revision, status, record_id),
            )
            db.execute(
                "INSERT INTO bus_embarkation_verification_history "
                "(embarkation_id, previous_status, new_status, revision, source, access_version) "
                "VALUES (?, ?, ?, ?, 'public', ?)",
                (record_id, record["verification_status"], status, revision, event["public_bus_access_version"]),
            )
        db.commit()
        return jsonify(status=status, revision=revision)
    except SQLAlchemyError:
        db.rollback()
        current_app.logger.exception("public_bus_verification_failed")
        return jsonify(error="The decision could not be saved. Please try again."), 500
