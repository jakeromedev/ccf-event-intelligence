"""Read participant names and colors without retaining unrelated workbook fields."""
from collections import Counter
from io import BytesIO
import re
from zipfile import ZipFile

from openpyxl import load_workbook

from .pre_event_attendance import name_key


MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 20000

# These swatches describe the supplied roster's team labels, never workbook CSS.
COLOR_SWATCHES = {
    "brown": "#92400e", "gray": "#6b7280", "grey": "#6b7280",
    "green": "#15803d", "orange": "#ea580c", "pink": "#db2777",
    "purple": "#7e22ce", "red": "#dc2626", "yellow": "#ca8a04",
    "blue": "#2563eb",
}


def _text(value):
    return " ".join(str(value).split()) if value is not None else ""


def summarize_colors(content):
    """Count named roster entries, excluding lodge headings and pivot tables."""
    if len(content) > MAX_BYTES:
        raise ValueError("The color workbook must be 10 MB or smaller.")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError("The color workbook is too large when expanded.")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        candidates = []
        for sheet in workbook:
            sheet.reset_dimensions()
            header = next(sheet.iter_rows(max_row=1, max_col=100, values_only=True), ())
            keys = [re.sub(r"[^a-z0-9]", "", _text(value).casefold()) for value in header]
            required = ("teamcolor", "firstname", "lastname")
            if all(key in keys for key in required):
                if any(keys.count(key) != 1 for key in required):
                    raise ValueError("The participant sheet has duplicate required column names.")
                candidates.append((sheet, [keys.index(key) for key in required]))
        if len(candidates) != 1:
            raise ValueError('Include exactly one participant sheet with "Team Color", "First name", and "Last name" headers in row 1.')
        sheet, (color_index, first_index, last_index) = candidates[0]
        counts, labels, seen, participants = Counter(), {}, set(), []
        for number, row in enumerate(sheet.iter_rows(min_row=2, max_col=max(color_index, first_index, last_index) + 1,
                                                     values_only=True), 2):
            if number > MAX_ROWS + 1:
                raise ValueError("The participant sheet must have at most 20,000 data rows.")
            first, last = _text(row[first_index]), _text(row[last_index])
            if not first and not last:
                continue
            if not first or not last:
                raise ValueError(f"Participant row {number} needs both First name and Last name.")
            identity = name_key(first, last)
            if identity in seen:
                raise ValueError(f"Participant row {number} repeats a name. Resolve duplicate names before uploading.")
            seen.add(identity)
            label = _text(row[color_index]) or "Unassigned"
            if len(label) > 160:
                raise ValueError(f"Team Color in row {number} must be at most 160 characters.")
            key = label.casefold()
            labels.setdefault(key, label)
            counts[key] += 1
            participants.append(dict(identity=identity, color=key, name=f"{first} {last}"))
        if not counts:
            raise ValueError("The workbook has no named participants.")
        colors = [dict(label=labels[key], count=count,
                       swatch=COLOR_SWATCHES.get(key.split("/")[0].strip(), "#64748b"))
                  for key, count in sorted(counts.items())]
        return dict(sheet=sheet.title, total=sum(counts.values()), colors=colors, participants=participants)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Upload a valid, unencrypted Participant Color .xlsx workbook.") from exc
    finally:
        if workbook is not None:
            workbook.close()
