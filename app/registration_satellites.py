"""Provider satellite columns. Internal spaces distinguish separate questions."""

METRO_SATELLITE_FIELDS = {
    "metro east 1": "Metro East  Hub",
    "metro east 2": "Metro East   Hub",
    "metro north 1": "Metro North  Hub",
    "metro north 2": "Metro North   Hub",
}


def regional_satellite_value(row, hub_columns, fallback=False):
    hub = " ".join(str(row.get("B1g Satellite Hub") or "").split()).casefold()
    column = hub_columns.get(hub)
    value = str(row.get(column) or "").strip()
    if value:
        return value
    # Older exports used the unnumbered Hub with the first Metro East
    # question. Only recover an answer when the source is unambiguous.
    columns = list(hub_columns.values()) if fallback else []
    if hub in ("metro east", "metro north"):
        columns = [v for k, v in hub_columns.items() if k == hub or k.startswith(hub + " ")]
    values = {str(row.get(key) or "").strip() for key in columns}
    values.discard("")
    return next(iter(values)) if len(values) == 1 else ""
