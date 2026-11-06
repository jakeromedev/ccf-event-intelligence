"""Focused registration records and attestation verification operations."""

import json

from .attestation_identity import resolve_attestation_participant

from .admin_tables import (
    AdminTableQueryError,
    PER_PAGE_OPTIONS,
    SELECT_OPERATORS,
    TEXT_OPERATORS,
    _categorical_options,
    _column,
    _filter_clause,
    _json_expression,
    _parse_filters,
    resolve_batch_scope,
)
from .time_utils import format_operational_datetime, utc_now
from .url_safety import safe_external_url


ATTESTATION_STATUSES = ("pending", "verified", "invalid", "to_verify")
REMARK_STATUSES = ("pending", "resolved")
MAX_REMARK_LENGTH = 4000
MAX_REGISTRATION_FILTERS = 20
UNSPECIFIED_FORM = object()
ATTESTATION_STATUS_LABELS = {
    "pending": "Pending",
    "verified": "Verified",
    "invalid": "Invalid",
    "to_verify": "Re-verify",
}
FACEBOOK_GROUP_STATUS_LABELS = {
    "joined": "Joined",
    "not_joined": "Not Joined",
    "reached_out": "Reached-out",
}


SOURCE_HEADERS = {
    "email_address": ("Email Address",),
    "mobile_number": ("Mobile Number",),
    "shirt_size": ("Shirt Size",),
    "transportation_to_mmrc": (
        "Transportation From Ccf To Mmrc",
        "Transportation To MMRC",
    ),
    "transportation_from_mmrc": (
        "Transportation From Mmrc To Ccf",
        "Transportation From MMRC",
    ),
    "plate_number": ("Plate No", "Plate Number"),
    "attestation_form": ("Upload Your Accomplished Attestation Form Here",),
    "dgroup_leader_name": (
        "Complete Name Of Dgroup Leader",
        "Dgroup Leader's Name",
        "Dgroup Leader Name",
        "Name Of Your Dgroup Leader",
    ),
    "facebook_link_or_name": (
        "Social Media Account",
        "FB Link/Name",
        "Fb Link/Name",
        "Facebook Link/Name",
        "Facebook Link / Name",
    ),
    "ticket_reference_number": (
        "Ticket Ref Number",
        "Ticket Reference Number",
    ),
}


def _source_expression(db, field):
    expressions = [_json_expression(db, header) for header in SOURCE_HEADERS[field]]
    if len(expressions) == 1:
        return expressions[0]
    return "COALESCE({})".format(", ".join(expressions))


def _registration_column(
    key,
    label,
    expression,
    data_type="text",
    group="Registrant",
    searchable=False,
    filterable=False,
    sortable=False,
    renderer=None,
    hidden=False,
):
    column = _column(
        key,
        label,
        expression,
        data_type=data_type,
        group=group,
        default=True,
        searchable=searchable,
        renderer=renderer,
    )
    column["filterable"] = filterable
    column["sortable"] = sortable
    column["hidden"] = hidden
    return column


def registration_columns(db):
    """Return query columns, including search-only identifiers hidden from the UI."""
    return [
        _registration_column(
            "registration_code",
            "Registration Code",
            "record.registration_code",
            searchable=True,
            sortable=True,
            hidden=True,
        ),
        _registration_column(
            "ticket_code",
            "Ticket Code",
            "record.ticket_code",
            searchable=True,
            sortable=True,
            hidden=True,
        ),
        _registration_column(
            "attestation_form",
            "Actions",
            "COALESCE(verification.form_url, {})".format(_source_expression(db, "attestation_form")),
            group="Attestation & Payment",
            renderer="actions",
        ),
        _registration_column(
            "attestation_status",
            "AF Status",
            "COALESCE(verification.status, 'pending')",
            data_type="select",
            group="Attestation & Payment",
            filterable=True,
            sortable=True,
            renderer="attestation_status",
        ),
        _registration_column(
            "remarks",
            "Remarks",
            "CASE WHEN COALESCE(remark_counts.pending_remark_count, 0) > 0 "
            "THEN 'has_pending' ELSE 'no_pending' END",
            data_type="select",
            group="Attestation & Payment",
            filterable=True,
            renderer="remarks",
        ),
        _registration_column(
            "payment_status",
            "Payment Status",
            "ticket.payment_status",
            data_type="select",
            group="Attestation & Payment",
            filterable=True,
            sortable=True,
            renderer="payment_status",
        ),
        _registration_column(
            "facebook_group_status",
            "FB Group",
            "CASE WHEN COALESCE(facebook_group.joined, 0) = 1 "
            "THEN 'joined' WHEN COALESCE(facebook_group.reached_out, 0) = 1 "
            "THEN 'reached_out' ELSE 'not_joined' END",
            data_type="select",
            group="Registrant Details",
            filterable=True,
            sortable=True,
            renderer="facebook_group_status",
        ),
        _registration_column(
            "facebook_group_outreach_count",
            "Outreach Count",
            "COALESCE(outreach_counts.outreach_count, 0)",
            data_type="number",
            hidden=True,
        ),
        _registration_column(
            "first_name",
            "First Name",
            "record.first_name",
            group="Registrant Details",
            searchable=True,
            sortable=True,
        ),
        _registration_column(
            "last_name",
            "Last Name",
            "record.last_name",
            group="Registrant Details",
            searchable=True,
            sortable=True,
        ),
        _registration_column(
            "email_address",
            "Email Address",
            _source_expression(db, "email_address"),
            group="Registrant Details",
            searchable=True,
        ),
        _registration_column(
            "mobile_number",
            "Mobile Number",
            _source_expression(db, "mobile_number"),
            group="Registrant Details",
            searchable=True,
        ),
        _registration_column(
            "dgroup_leader_name",
            "Dgroup Leader's Name",
            _source_expression(db, "dgroup_leader_name"),
            group="Registrant Details",
            hidden=True,
        ),
        _registration_column(
            "facebook_link_or_name",
            "FB Link/Name",
            _source_expression(db, "facebook_link_or_name"),
            group="Registrant Details",
            hidden=True,
        ),
        _registration_column(
            "ticket_reference_number",
            "Ticket Ref Number",
            "COALESCE({}, ticket.buyer_reference)".format(
                _source_expression(db, "ticket_reference_number")
            ),
            group="Registrant Details",
            hidden=True,
        ),
        _registration_column(
            "gender",
            "Gender",
            "record.gender_raw",
            data_type="select",
            group="Registrant Details",
            filterable=True,
        ),
        _registration_column(
            "birth_month",
            "Birth Month",
            "record.birth_month_raw",
            data_type="select",
            group="Registrant Details",
        ),
        _registration_column(
            "birth_year",
            "Birth Year",
            "record.birth_year_raw",
            group="Registrant Details",
        ),
        _registration_column(
            "life_stage",
            "Life Stage",
            "record.life_stage_raw",
            data_type="select",
            group="Registrant Details",
        ),
        _registration_column(
            "satellite",
            "Satellite",
            "record.satellite_name",
            data_type="select",
            group="Registrant Details",
            filterable=True,
        ),
        _registration_column(
            "shirt_size",
            "Shirt Size",
            _source_expression(db, "shirt_size"),
            data_type="select",
            group="Logistics",
            filterable=True,
            sortable=True,
        ),
        _registration_column(
            "transportation_to_mmrc",
            "Transportation To MMRC",
            _source_expression(db, "transportation_to_mmrc"),
            data_type="select",
            group="Logistics",
            filterable=True,
        ),
        _registration_column(
            "transportation_from_mmrc",
            "Transportation From MMRC",
            _source_expression(db, "transportation_from_mmrc"),
            data_type="select",
            group="Logistics",
            filterable=True,
        ),
        _registration_column(
            "plate_number",
            "Plate Number",
            _source_expression(db, "plate_number"),
            group="Logistics",
        ),
        _registration_column(
            "last_reviewed_by",
            "Last Reviewed By",
            "reviewer.username",
            group="Attestation & Payment",
        ),
        _registration_column(
            "last_reviewed_at",
            "Last Reviewed At",
            "verification.updated_at",
            group="Attestation & Payment",
            renderer="reviewed_at",
        ),
        _registration_column(
            "pending_remark_count",
            "Pending Remark Count",
            "COALESCE(remark_counts.pending_remark_count, 0)",
            data_type="number",
            group="Attestation & Payment",
            hidden=True,
        ),
        _registration_column(
            "resolved_remark_count",
            "Resolved Remark Count",
            "COALESCE(remark_counts.resolved_remark_count, 0)",
            data_type="number",
            group="Attestation & Payment",
            hidden=True,
        ),
        _registration_column(
            "total_remark_count",
            "Total Remark Count",
            "COALESCE(remark_counts.total_remark_count, 0)",
            data_type="number",
            group="Attestation & Payment",
            hidden=True,
        ),
    ]


def _base_sql():
    return """
        FROM registrants record
        JOIN import_batches batch ON batch.id = record.batch_id
        JOIN events event ON event.id = batch.event_id
        LEFT JOIN tickets ticket
          ON ticket.batch_id = record.batch_id
         AND ticket.ticket_code = record.ticket_code
        LEFT JOIN attestation_participant_registrants participant_mapping
          ON participant_mapping.batch_id = record.batch_id
         AND participant_mapping.registrant_id = record.id
        LEFT JOIN attestation_verifications verification
          ON verification.event_id = batch.event_id
         AND verification.attestation_participant_id =
             participant_mapping.attestation_participant_id
        LEFT JOIN (
            SELECT event_id, attestation_participant_id,
                   COUNT(*) AS total_remark_count,
                   COUNT(CASE WHEN status = 'pending' THEN 1 END)
                       AS pending_remark_count,
                   COUNT(CASE WHEN status = 'resolved' THEN 1 END)
                       AS resolved_remark_count
            FROM registrant_remarks
            GROUP BY event_id, attestation_participant_id
        ) remark_counts
          ON remark_counts.event_id = batch.event_id
         AND remark_counts.attestation_participant_id =
             participant_mapping.attestation_participant_id
        LEFT JOIN users reviewer
          ON reviewer.id = verification.updated_by_user_id
        LEFT JOIN (
            SELECT event_id, attestation_participant_id, COUNT(*) AS outreach_count
            FROM registrant_facebook_group_outreach
            GROUP BY event_id, attestation_participant_id
        ) outreach_counts
          ON outreach_counts.event_id = batch.event_id
         AND outreach_counts.attestation_participant_id =
             participant_mapping.attestation_participant_id
        LEFT JOIN registrant_facebook_group_memberships facebook_group
          ON facebook_group.event_id = batch.event_id
         AND facebook_group.attestation_participant_id =
             participant_mapping.attestation_participant_id
    """


def registrations_data(db, event_id, active_batch_id, args, *, export_all=False):
    """Build one page of source registration records inside an Event boundary."""
    batch_scope = resolve_batch_scope(db, event_id, args.get("batch"), active_batch_id)
    columns = registration_columns(db)
    column_map = {column["key"]: column for column in columns}
    raw_filters = args.get("filters")
    json_filter_count = 0
    if raw_filters:
        try:
            parsed_filters = json.loads(raw_filters)
        except (TypeError, ValueError):
            parsed_filters = None
        if isinstance(parsed_filters, list):
            json_filter_count = len(parsed_filters)
    indexed_filter_count = sum(
        1 for key in args if key.startswith("filters[") and key.endswith("]")
    )
    if json_filter_count + indexed_filter_count > MAX_REGISTRATION_FILTERS:
        raise AdminTableQueryError(
            "Registrations supports at most {} filters.".format(
                MAX_REGISTRATION_FILTERS
            )
        )
    filters = _parse_filters(args, column_map)
    for item in filters:
        if not column_map[item["field"]]["filterable"]:
            raise AdminTableQueryError("That Registrations column cannot be filtered.")

    search = (args.get("search") or args.get("q") or "").strip()[:200]
    try:
        page = max(int(args.get("page", 1)), 1)
        per_page = int(args.get("per_page", 50))
    except (TypeError, ValueError):
        raise AdminTableQueryError("Pagination values must be numeric.")
    if per_page not in PER_PAGE_OPTIONS:
        per_page = 50

    default_sort = "last_name" if export_all else "registration_code"
    requested_sort = args.get("sort")
    sort = requested_sort or default_sort
    if sort not in column_map or not column_map[sort]["sortable"]:
        sort = default_sort
    direction = (args.get("direction") or "asc").casefold()
    if direction not in ("asc", "desc"):
        direction = "asc"

    base_sql = _base_sql()
    conditions = ["event.id = ?"]
    params = [event_id]
    if batch_scope != "all":
        if batch_scope is None:
            conditions.append("1 = 0")
        else:
            conditions.append("record.batch_id = ?")
            params.append(batch_scope)
    options_conditions = list(conditions)
    options_params = list(params)

    if search:
        searchable = [column for column in columns if column["searchable"]]
        conditions.append(
            "(" + " OR ".join(
                "LOWER(CAST({} AS TEXT)) LIKE LOWER(?)".format(column["expression"])
                for column in searchable
            ) + ")"
        )
        params.extend(["%{}%".format(search)] * len(searchable))

    quick_filter_conditions = list(conditions)
    quick_filter_params = list(params)
    for item in filters:
        clause, values = _filter_clause(
            column_map[item["field"]], item["operator"], item["value"]
        )
        conditions.append(clause)
        params.extend(values)
        if item["field"] != "attestation_status":
            quick_filter_conditions.append(clause)
            quick_filter_params.extend(values)

    where_sql = " AND ".join(conditions)
    quick_filter_where_sql = " AND ".join(quick_filter_conditions)
    total = db.execute(
        "SELECT COUNT(*) {} WHERE {}".format(base_sql, where_sql), params
    ).fetchone()[0]
    if export_all and total > 1048575:
        raise AdminTableQueryError("Too many rows for one Excel sheet. Narrow the batch or filters and export again.")
    pages = max((total + per_page - 1) // per_page, 1)
    page = min(page, pages)
    offset = (page - 1) * per_page
    selected_columns = ", ".join(
        '{} AS "{}"'.format(column["expression"], column["key"])
        for column in columns
    )
    order_by = "{} {}, record.id ASC".format(column_map[sort]["expression"], direction.upper())
    if export_all:
        selected_columns += ', record.source_data_json AS export_source_json'
    if export_all and sort == "last_name":
        order_by = (
            "CASE WHEN TRIM(COALESCE(record.last_name, '')) = '' THEN 1 ELSE 0 END, "
            "LOWER(TRIM(record.last_name)) {}, LOWER(TRIM(record.first_name)) ASC, record.id ASC"
        ).format(direction.upper())
    rows = db.execute(
        "SELECT record.id AS id, record.batch_id AS batch_id, {columns} "
        "{base} WHERE {where} "
        "ORDER BY {order_by} LIMIT ? OFFSET ?".format(
            columns=selected_columns,
            base=base_sql,
            where=where_sql,
            order_by=order_by,
        ),
        params + ([total, 0] if export_all else [per_page, offset]),
    ).fetchall()

    summary = db.execute(
        """
        SELECT
            COUNT(*) AS total_registrations,
            COUNT(CASE
                WHEN COALESCE(verification.status, 'pending') = 'pending' THEN 1
            END) AS attestation_pending,
            COUNT(CASE WHEN verification.status = 'verified' THEN 1 END)
                AS attestation_verified,
            COUNT(CASE WHEN verification.status = 'invalid' THEN 1 END)
                AS attestation_invalid,
            COUNT(CASE WHEN verification.status = 'to_verify' THEN 1 END)
                AS attestation_to_verify,
            COUNT(CASE
                WHEN LOWER(TRIM(ticket.payment_status)) = 'payment validated' THEN 1
            END) AS payment_validated,
            COUNT(CASE WHEN facebook_group.joined = 1 THEN 1 END)
                AS facebook_group_joined
        {base} WHERE {where}
        """.format(base=base_sql, where=where_sql),
        params,
    ).fetchone()
    quick_filter_counts = db.execute(
        """
        SELECT
            COUNT(*) AS total_registrations,
            COUNT(CASE
                WHEN COALESCE(verification.status, 'pending') = 'pending' THEN 1
            END) AS attestation_pending,
            COUNT(CASE WHEN verification.status = 'verified' THEN 1 END)
                AS attestation_verified,
            COUNT(CASE WHEN verification.status = 'invalid' THEN 1 END)
                AS attestation_invalid,
            COUNT(CASE WHEN verification.status = 'to_verify' THEN 1 END)
                AS attestation_to_verify
        {base} WHERE {where}
        """.format(base=base_sql, where=quick_filter_where_sql),
        quick_filter_params,
    ).fetchone()

    serialized_rows = []
    for row in rows:
        values = dict(row)
        values["attestation_form"] = safe_external_url(values["attestation_form"])
        if values.get("last_reviewed_at"):
            values["last_reviewed_at"] = format_operational_datetime(
                values["last_reviewed_at"]
            )
        serialized_rows.append(values)

    if export_all:
        return {"batch": batch_scope, "rows": serialized_rows}

    filter_columns = [column for column in columns if column["filterable"]]
    public_columns = [
        {key: value for key, value in column.items() if key != "expression"}
        for column in columns
        if not column["hidden"]
    ]
    column_options = _categorical_options(
        db, base_sql, options_conditions, options_params, filter_columns
    )
    column_options["attestation_status"] = [
        {"value": value, "label": ATTESTATION_STATUS_LABELS[value]}
        for value in ATTESTATION_STATUSES
    ]
    column_options["remarks"] = [
        {"value": "has_pending", "label": "Has Pending Remarks"}
    ]
    column_options["facebook_group_status"] = [
        {"value": value, "label": label}
        for value, label in FACEBOOK_GROUP_STATUS_LABELS.items()
    ]
    return {
        "batch": batch_scope,
        "columns": public_columns,
        "column_options": column_options,
        "rows": serialized_rows,
        "summary": dict(summary),
        "quick_filter_counts": dict(quick_filter_counts),
        "query": {
            "search": search,
            "filters": filters,
            "sort": sort,
            "direction": direction,
            "default_sort": default_sort,
        },
        "pagination": {
            "page": page,
            "pages": pages,
            "per_page": per_page,
            "total": total,
            "start": offset + 1 if total else 0,
            "end": min(offset + per_page, total),
            "has_previous": page > 1,
            "has_next": page < pages,
        },
    }


def update_attestation_verification(
    db,
    event_id,
    active_batch_id,
    registrant_id,
    batch_argument,
    status,
    reviewer_user_id,
    remark_text=None,
    expected_form_url=UNSPECIFIED_FORM,
    resolve_remarks=False,
):
    """Update current verification state after enforcing Event and batch ownership."""
    batch_scope = resolve_batch_scope(
        db, event_id, batch_argument, active_batch_id
    )
    registration = db.execute(
        """
        SELECT record.id, record.batch_id
        FROM registrants record
        JOIN import_batches batch ON batch.id = record.batch_id
        WHERE record.id = ? AND batch.event_id = ?
        """,
        (registrant_id, event_id),
    ).fetchone()
    if (
        registration is None
        or batch_scope is None
        or (batch_scope != "all" and registration["batch_id"] != batch_scope)
    ):
        return None
    if status not in ("pending", "verified", "invalid"):
        raise AdminTableQueryError("Attestation status is invalid.")
    if not isinstance(resolve_remarks, bool):
        raise AdminTableQueryError("Resolve remarks must be true or false.")
    if resolve_remarks and status != "verified":
        raise AdminTableQueryError("Remarks can only be resolved together with a Verified status.")
    if remark_text is not None:
        if status != "invalid":
            raise AdminTableQueryError("Remarks may only accompany an Invalid status.")
        if not isinstance(remark_text, str):
            raise AdminTableQueryError("Remark text must be text.")
        remark_text = remark_text.strip()
        if not remark_text:
            remark_text = None
        elif len(remark_text) > MAX_REMARK_LENGTH:
            raise AdminTableQueryError(
                "Remark text cannot exceed {} characters.".format(MAX_REMARK_LENGTH)
            )

    participant_id = resolve_attestation_participant(
        db, event_id, registration["batch_id"], registrant_id
    )
    if participant_id is None:
        return None

    db.execute(
        "SELECT id FROM attestation_participants WHERE id = ? AND event_id = ?"
        + (" FOR UPDATE" if db.is_mysql else ""), (participant_id, event_id),
    ).fetchone()
    if expected_form_url is not UNSPECIFIED_FORM:
        current_form = db.execute(
            "SELECT form_url FROM attestation_verifications WHERE event_id = ? "
            "AND attestation_participant_id = ?" + (" FOR UPDATE" if db.is_mysql else ""),
            (event_id, participant_id),
        ).fetchone()
        current_url = safe_external_url(current_form["form_url"]) if current_form else None
        if not current_url:
            original = db.execute("SELECT source_data_json FROM registrants WHERE id = ?", (registrant_id,)).fetchone()
            source = json.loads(original["source_data_json"] or "{}")
            current_url = safe_external_url(source.get(SOURCE_HEADERS["attestation_form"][0])) if isinstance(source, dict) else None
        if expected_form_url != current_url:
            raise AdminTableQueryError("The current AF has changed. Reopen the review to load the latest form before saving.")
    reviewed_at = utc_now()
    updated = db.execute(
        """
        UPDATE attestation_verifications
        SET registrant_id = ?, status = ?, updated_by_user_id = ?, updated_at = ?
        WHERE event_id = ? AND attestation_participant_id = ?
        """,
        (
            registrant_id,
            status,
            reviewer_user_id,
            reviewed_at,
            event_id,
            participant_id,
        ),
    )
    if updated.rowcount == 0:
        db.execute(
            """
            INSERT INTO attestation_verifications (
                event_id, attestation_participant_id, registrant_id, status,
                updated_by_user_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                participant_id,
                registrant_id,
                status,
                reviewer_user_id,
                reviewed_at,
                reviewed_at,
            ),
        )
    remark_id = None
    if remark_text:
        remark_id = db.execute(
            """
            INSERT INTO registrant_remarks (
                event_id, attestation_participant_id, remark, status,
                created_by_user_id, created_at, updated_at
            ) VALUES (?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                event_id,
                participant_id,
                remark_text,
                reviewer_user_id,
                reviewed_at,
                reviewed_at,
            ),
        ).lastrowid
    resolved_count = 0
    if resolve_remarks:
        resolved_count = db.execute(
            """UPDATE registrant_remarks
               SET status = 'resolved', resolved_by_user_id = ?, resolved_at = ?, updated_at = ?
               WHERE event_id = ? AND attestation_participant_id = ? AND status = 'pending'""",
            (reviewer_user_id, reviewed_at, reviewed_at, event_id, participant_id),
        ).rowcount
    db.commit()
    reviewer = db.execute(
        "SELECT username FROM users WHERE id = ?", (reviewer_user_id,)
    ).fetchone()
    history = attestation_submission_history(
        db, event_id, active_batch_id, registrant_id, batch_argument,
    )
    result = {
        "resolved_remark_count": resolved_count,
        "pending_remark_count": history["pending_remark_count"],
        "latest_remark": history["latest_remark"],
        "batch_id": registration["batch_id"],
        "status": status,
        "label": ATTESTATION_STATUS_LABELS[status],
        "updated_by": reviewer["username"] if reviewer else None,
        "updated_at": format_operational_datetime(reviewed_at),
    }
    if remark_id is not None:
        result["remark"] = _remark_payload(
            _select_remark(db, event_id, participant_id, remark_id)
        )
    return result


def update_facebook_group_membership(
    db,
    event_id,
    active_batch_id,
    registrant_id,
    batch_argument,
    joined,
    updater_user_id,
    status=None,
    record_outreach=False,
):
    """Set a durable, event-scoped Facebook Group membership tag."""
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    if status is None:
        if not isinstance(joined, bool):
            raise AdminTableQueryError("Facebook Group joined must be true or false.")
        status = "joined" if joined else "not_joined"
    if not isinstance(status, str) or status not in FACEBOOK_GROUP_STATUS_LABELS:
        raise AdminTableQueryError("Facebook Group status is invalid.")
    if not isinstance(record_outreach, bool) or record_outreach != (status == "reached_out"):
        raise AdminTableQueryError("Reached Out requires confirmation to save an outreach record.")
    joined = status == "joined"
    reached_out = status == "reached_out"
    db.execute(
        "SELECT id FROM attestation_participants WHERE id = ? AND event_id = ?"
        + (" FOR UPDATE" if db.is_mysql else ""), (participant_id, event_id),
    ).fetchone()

    updated_at = utc_now()
    updated = db.execute(
        """
        UPDATE registrant_facebook_group_memberships
        SET joined = ?, reached_out = ?, updated_by_user_id = ?, updated_at = ?
        WHERE event_id = ? AND attestation_participant_id = ?
        """,
        (joined, reached_out, updater_user_id, updated_at, event_id, participant_id),
    )
    if updated.rowcount == 0:
        db.execute(
            """
            INSERT INTO registrant_facebook_group_memberships (
                event_id, attestation_participant_id, joined, reached_out,
                updated_by_user_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                participant_id,
                joined,
                reached_out,
                updater_user_id,
                updated_at,
                updated_at,
            ),
        )
    if record_outreach:
        db.execute(
            """INSERT INTO registrant_facebook_group_outreach (
                event_id, attestation_participant_id, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?)""",
            (event_id, participant_id, updater_user_id, updated_at),
        )
    count = db.execute(
        "SELECT COUNT(*) FROM registrant_facebook_group_outreach "
        "WHERE event_id = ? AND attestation_participant_id = ?",
        (event_id, participant_id),
    ).fetchone()[0]
    db.commit()
    updater = db.execute(
        "SELECT username FROM users WHERE id = ?", (updater_user_id,)
    ).fetchone()
    label = FACEBOOK_GROUP_STATUS_LABELS[status]
    if reached_out and count > 1:
        label += " ({})".format(count)
    return {
        "batch_id": registration["batch_id"],
        "joined": joined,
        "status": status,
        "label": label,
        "outreach_count": count,
        "updated_by": updater["username"] if updater else None,
        "updated_at": format_operational_datetime(updated_at),
    }


def _scoped_registration_participant(
    db, event_id, active_batch_id, registrant_id, batch_argument
):
    """Resolve a row locator to durable ownership inside its requested scope."""
    batch_scope = resolve_batch_scope(
        db, event_id, batch_argument, active_batch_id
    )
    registration = db.execute(
        """
        SELECT record.id, record.batch_id
        FROM registrants record
        JOIN import_batches batch ON batch.id = record.batch_id
        WHERE record.id = ? AND batch.event_id = ?
        """,
        (registrant_id, event_id),
    ).fetchone()
    if (
        registration is None
        or batch_scope is None
        or (batch_scope != "all" and registration["batch_id"] != batch_scope)
    ):
        return None
    participant_id = resolve_attestation_participant(
        db, event_id, registration["batch_id"], registrant_id
    )
    if participant_id is None:
        return None
    return registration, participant_id


def facebook_group_outreach_history(db, event_id, active_batch_id, registrant_id, batch_argument):
    """Read confirmed outreach for the scoped registration's durable owner."""
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    rows = db.execute(
        """SELECT outreach.id, outreach.created_at, operator.username
           FROM registrant_facebook_group_outreach outreach
           LEFT JOIN users operator ON operator.id = outreach.created_by_user_id
           WHERE outreach.event_id = ? AND outreach.attestation_participant_id = ?
           ORDER BY outreach.created_at DESC, outreach.id DESC""",
        (event_id, participant_id),
    ).fetchall()
    return {"registrant_id": registrant_id, "batch_id": registration["batch_id"],
            "total": len(rows), "entries": [
                {"id": row["id"], "created_by": row["username"] or "Former operator",
                 "created_at": format_operational_datetime(row["created_at"])}
                for row in rows
            ]}


def attestation_submission_history(db, event_id, active_batch_id, registrant_id, batch_argument):
    """Return distinct original and re-uploaded forms for one durable participant."""
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    source_rows = db.execute(
        """SELECT record.id, record.source_data_json, batch.created_at
           FROM attestation_participant_registrants owner
           JOIN registrants record ON record.id = owner.registrant_id AND record.batch_id = owner.batch_id
           JOIN import_batches batch ON batch.id = record.batch_id AND batch.event_id = owner.event_id
           WHERE owner.event_id = ? AND owner.attestation_participant_id = ?
           ORDER BY batch.created_at, record.id""", (event_id, participant_id),
    ).fetchall()
    verification = db.execute(
        "SELECT form_url, status FROM attestation_verifications "
        "WHERE event_id = ? AND attestation_participant_id = ?", (event_id, participant_id),
    ).fetchone()
    current_url = safe_external_url(verification["form_url"]) if verification else None
    forms = []
    seen = set()
    for row in source_rows:
        try:
            source = json.loads(row["source_data_json"] or "{}")
        except (ValueError, TypeError):
            source = {}
        url = safe_external_url(source.get(SOURCE_HEADERS["attestation_form"][0])) if isinstance(source, dict) else None
        if row["id"] == registrant_id and not current_url:
            current_url = url
        if not url or url in seen:
            continue
        seen.add(url)
        forms.append({
            "id": "original:{}".format(row["id"]), "url": url,
            "label": "Original AF", "kind": "original",
            "imported_at": format_operational_datetime(row["created_at"]),
            "sort_at": str(row["created_at"] or ""),
        })
    for row in db.execute(
        """SELECT id, form_url, created_at FROM attestation_resubmissions
           WHERE event_id = ? AND attestation_participant_id = ? ORDER BY created_at, id""",
        (event_id, participant_id),
    ).fetchall():
        url = safe_external_url(row["form_url"])
        if not url:
            continue
        # If a later full export repeats this link, retain its re-upload provenance.
        forms = [form for form in forms if form["url"] != url]
        forms.append({
            "id": "resubmission:{}".format(row["id"]), "url": url,
            "label": "Re-uploaded AF", "kind": "resubmission",
            "imported_at": format_operational_datetime(row["created_at"]),
            "sort_at": str(row["created_at"] or ""),
        })
    forms.sort(key=lambda form: (form["sort_at"], form["kind"] == "resubmission",
                                 int(form["id"].split(":")[1])), reverse=True)
    for form in forms:
        form["is_current"] = form["url"] == current_url
        form.pop("sort_at")
    latest_remark = db.execute(
        """SELECT id FROM registrant_remarks
           WHERE event_id = ? AND attestation_participant_id = ?
           ORDER BY created_at DESC, id DESC LIMIT 1""",
        (event_id, participant_id),
    ).fetchone()
    return {
        "pending_remark_count": db.execute(
            "SELECT COUNT(*) AS count FROM registrant_remarks "
            "WHERE event_id = ? AND attestation_participant_id = ? AND status = 'pending'",
            (event_id, participant_id),
        ).fetchone()["count"],
        "latest_remark": _remark_payload(
            _select_remark(db, event_id, participant_id, latest_remark["id"])
        ) if latest_remark else None,
        "registrant_id": registrant_id, "batch_id": registration["batch_id"],
        "current_url": current_url, "status": verification["status"] if verification else "pending",
        "forms": forms,
    }


def _remark_payload(row):
    return {
        "id": row["id"],
        "remark": row["remark"],
        "status": row["status"],
        "created_by": row["created_by"],
        "resolved_by": row["resolved_by"],
        "created_at": format_operational_datetime(row["created_at"]),
        "updated_at": format_operational_datetime(row["updated_at"]),
        "resolved_at": (
            format_operational_datetime(row["resolved_at"])
            if row["resolved_at"]
            else None
        ),
    }


def _select_remark(db, event_id, participant_id, remark_id):
    return db.execute(
        """
        SELECT remark.id, remark.remark, remark.status,
               creator.username AS created_by,
               resolver.username AS resolved_by,
               remark.created_at, remark.updated_at, remark.resolved_at
        FROM registrant_remarks remark
        LEFT JOIN users creator ON creator.id = remark.created_by_user_id
        LEFT JOIN users resolver ON resolver.id = remark.resolved_by_user_id
        WHERE remark.id = ? AND remark.event_id = ?
          AND remark.attestation_participant_id = ?
        """,
        (remark_id, event_id, participant_id),
    ).fetchone()


def list_registrant_remarks(
    db, event_id, active_batch_id, registrant_id, batch_argument
):
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    rows = db.execute(
        """
        SELECT remark.id, remark.remark, remark.status,
               creator.username AS created_by,
               resolver.username AS resolved_by,
               remark.created_at, remark.updated_at, remark.resolved_at
        FROM registrant_remarks remark
        LEFT JOIN users creator ON creator.id = remark.created_by_user_id
        LEFT JOIN users resolver ON resolver.id = remark.resolved_by_user_id
        WHERE remark.event_id = ?
          AND remark.attestation_participant_id = ?
        ORDER BY CASE remark.status WHEN 'pending' THEN 0 ELSE 1 END,
                 remark.created_at DESC, remark.id DESC
        """,
        (event_id, participant_id),
    ).fetchall()
    return {
        "batch_id": registration["batch_id"],
        "remarks": [_remark_payload(row) for row in rows],
    }


def create_registrant_remark(
    db,
    event_id,
    active_batch_id,
    registrant_id,
    batch_argument,
    remark_text,
    author_user_id,
):
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    if not isinstance(remark_text, str):
        raise AdminTableQueryError("Remark text is required.")
    remark_text = remark_text.strip()
    if not remark_text:
        raise AdminTableQueryError("Remark text cannot be blank.")
    if len(remark_text) > MAX_REMARK_LENGTH:
        raise AdminTableQueryError(
            "Remark text cannot exceed {} characters.".format(MAX_REMARK_LENGTH)
        )
    created_at = utc_now()
    remark_id = db.execute(
        """
        INSERT INTO registrant_remarks (
            event_id, attestation_participant_id, remark, status,
            created_by_user_id, created_at, updated_at
        ) VALUES (?, ?, ?, 'pending', ?, ?, ?)
        """,
        (
            event_id,
            participant_id,
            remark_text,
            author_user_id,
            created_at,
            created_at,
        ),
    ).lastrowid
    db.commit()
    row = _select_remark(db, event_id, participant_id, remark_id)
    return {
        "batch_id": registration["batch_id"],
        "remark": _remark_payload(row),
    }


def resolve_registrant_remark(
    db,
    event_id,
    active_batch_id,
    registrant_id,
    batch_argument,
    remark_id,
    status,
    resolver_user_id,
):
    ownership = _scoped_registration_participant(
        db, event_id, active_batch_id, registrant_id, batch_argument
    )
    if ownership is None:
        return None
    registration, participant_id = ownership
    if status != "resolved":
        raise AdminTableQueryError("Remark status must transition to resolved.")
    existing = _select_remark(db, event_id, participant_id, remark_id)
    if existing is None:
        return None
    if existing["status"] != "pending":
        raise AdminTableQueryError("Only Pending remarks can be resolved.")
    resolved_at = utc_now()
    db.execute(
        """
        UPDATE registrant_remarks
        SET status = 'resolved', resolved_by_user_id = ?, resolved_at = ?,
            updated_at = ?
        WHERE id = ? AND event_id = ? AND attestation_participant_id = ?
          AND status = 'pending'
        """,
        (
            resolver_user_id,
            resolved_at,
            resolved_at,
            remark_id,
            event_id,
            participant_id,
        ),
    )
    db.commit()
    row = _select_remark(db, event_id, participant_id, remark_id)
    return {
        "batch_id": registration["batch_id"],
        "remark": _remark_payload(row),
    }


__all__ = [
    "AdminTableQueryError",
    "ATTESTATION_STATUSES",
    "ATTESTATION_STATUS_LABELS",
    "MAX_REMARK_LENGTH",
    "PER_PAGE_OPTIONS",
    "SELECT_OPERATORS",
    "TEXT_OPERATORS",
    "registration_columns",
    "create_registrant_remark",
    "list_registrant_remarks",
    "registrations_data",
    "resolve_registrant_remark",
    "update_attestation_verification",
    "update_facebook_group_membership",
]
