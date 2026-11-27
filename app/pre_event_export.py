"""Excel export of matched attendance, grouped by color or cluster then name."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def participant_colors_workbook(people, sheet_title="Participant Colors", group_header="Team Color"):
    rows = sorted(
        (person for person in people if person["status"] in ("checked_in", "not_checked_in")),
        key=lambda person: (person["color"].casefold(), person["name"].casefold(), person["ticket_code"]),
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title
    sheet.append((group_header, "Name", "Attendance", "Ticket Code"))
    for cell in sheet[1]:
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A5F")
        cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 28
    previous_color, group = None, -1
    labels = {"checked_in": "Checked in", "not_checked_in": "Not checked in"}
    for number, person in enumerate(rows, 2):
        if person["color"].casefold() != previous_color:
            group += 1
            previous_color = person["color"].casefold()
        values = (person["color"], person["name"], labels[person["status"]], person["ticket_code"])
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", str(value)) for value in values])
        for cell in sheet[number]:
            # Keep imported names and identifiers as literal text, never Excel formulas.
            cell.data_type = "s"
            cell.font = Font(name="Calibri", size=11, color="1E293B")
            cell.alignment = Alignment(vertical="center")
            if group % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="F1F5F9")
        sheet.row_dimensions[number].height = 22
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in enumerate((32, 42, 22, 32), 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.sheet_view.showGridLines = False
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    output.seek(0)
    return output
