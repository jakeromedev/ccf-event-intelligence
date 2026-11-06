"""Explicitly confirmed legacy satellite names; never fuzzy-match answers."""

CONFIRMED_ALIASES = {
    "b1g east ortigas": ("b1g east ortigas (cainta)", "metro east 2"),
}


def confirmed_alias_directory_id(db, normalized_name):
    target = CONFIRMED_ALIASES.get(normalized_name)
    if target is None:
        return None
    matches = db.execute(
        "SELECT s.id FROM satellite_directory s JOIN satellite_hubs h ON h.id = s.hub_id "
        "WHERE s.normalized_name = ? AND h.normalized_name = ?",
        target,
    ).fetchall()
    return matches[0]["id"] if len(matches) == 1 else None


def link_confirmed_satellite_aliases(db, batch_id, apply=False):
    changes = []
    for source, target in CONFIRMED_ALIASES.items():
        rows = db.execute(
            "SELECT s.id, s.directory_id, h.id AS hub_id FROM satellites s "
            "LEFT JOIN satellite_directory d ON d.id = s.directory_id "
            "LEFT JOIN satellite_hubs h ON h.id = d.hub_id "
            "WHERE s.batch_id = ? AND s.normalized_name = ?",
            (batch_id, source),
        ).fetchall()
        if not rows:
            continue
        directory_id = confirmed_alias_directory_id(db, source)
        if directory_id is None:
            raise ValueError("Confirmed alias target is missing or ambiguous: {} / {}".format(*target))
        for row in rows:
            if row["directory_id"] == directory_id:
                continue
            if row["hub_id"] is not None:
                raise ValueError("Satellite {} already has a different configured Hub; review it first.".format(row["id"]))
            changes.append({"satellite_id": row["id"], "directory_id": directory_id})
    if apply:
        for change in changes:
            db.execute("UPDATE satellites SET directory_id = ? WHERE id = ? AND batch_id = ?",
                       (change["directory_id"], change["satellite_id"], batch_id))
    return {"alias_links": len(changes), "applied": apply}
