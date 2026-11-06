"""Export the same event/batch/filter scope as the Registrations table."""
from io import BytesIO
import json

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .registrations import ATTESTATION_STATUS_LABELS, FACEBOOK_GROUP_STATUS_LABELS


EXPORT_COLUMNS = (
    ('last_name', 'Last Name'),
    ('first_name', 'First Name'),
    ('ticket_code', 'Ticket Code'),
    ('attestation_status', 'AF Status'),
    ('attestation_form', 'AF Form Link'),
    ('payment_status', 'Payment Status'),
    ('email_address', 'Email Address'),
    ('mobile_number', 'Mobile Number'),
    ('satellite', 'Satellite'),
    ('facebook_group_status', 'FB Group Status'),
    ('dgroup_leader_name', 'Dgroup Leader Name'),
    ('dgroup_status', 'Dgroup Status'),
    ('dgroup_leader_number', 'Dgroup Leader Number'),
    ('dgroup_leader_email', 'Dgroup Leader Email'),
    ('medical_condition', 'Medical Condition'),
    ('allergies', 'Allergies'),
    ('food_restrictions', 'Food Restrictions'),
    ('emergency_contact_name', 'Emergency Contact Name'),
    ('emergency_contact_number', 'Emergency Contact Number'),
    ('emergency_contact_relationship', 'Emergency Contact Relationship'),
    ('facebook_link_or_name', 'FB Link/Name'),
    ('ticket_reference_number', 'Ticket Reference Number'),
    ('gender', 'Gender'),
    ('birth_month', 'Birth Month'),
    ('birth_year', 'Birth Year'),
    ('life_stage', 'Life Stage'),
    ('shirt_size', 'Shirt Size'),
    ('transportation_to_mmrc', 'Transportation To MMRC'),
    ('transportation_from_mmrc', 'Transportation From MMRC'),
    ('plate_number', 'Plate Number'),
)


def registration_workbook(rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Registrations'
    sheet.append([label for _, label in EXPORT_COLUMNS])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='1E3A5F')
    for row_number, row in enumerate(rows, 2):
        values = dict(row)
        source = json.loads(values.get('export_source_json') or '{}')
        for key, header in {
            'dgroup_status': 'Dgroup Status',
            'dgroup_leader_number': 'Dgroup Leaders Contact Number',
            'dgroup_leader_email': 'Dgroup Leaders Email',
            'medical_condition': 'Medical Condition',
            'allergies': 'Allergies',
            'food_restrictions': 'Food Restrictions',
            'emergency_contact_name': 'Complete Name Of Emergency Contact Person',
            'emergency_contact_number': 'Emergency Contact Number',
            'emergency_contact_relationship': 'Relationship Of Contact Person',
        }.items():
            values[key] = source.get(header, '')
        values['attestation_status'] = ATTESTATION_STATUS_LABELS.get(values.get('attestation_status'), 'Pending')
        values['facebook_group_status'] = FACEBOOK_GROUP_STATUS_LABELS.get(values.get('facebook_group_status'), '')
        sheet.append([ILLEGAL_CHARACTERS_RE.sub('', str(values.get(key) if values.get(key) is not None else ''))
                      for key, _ in EXPORT_COLUMNS])
        # Preserve phone numbers, identifiers and imported text literally, never as formulas.
        for column in range(1, len(EXPORT_COLUMNS) + 1):
            sheet.cell(row_number, column).data_type = 's'
    sheet.freeze_panes = 'C2'
    sheet.auto_filter.ref = sheet.dimensions
    for index, (key, label) in enumerate(EXPORT_COLUMNS, 1):
        sheet.column_dimensions[get_column_letter(index)].width = 38 if key in (
            'attestation_form', 'email_address', 'transportation_to_mmrc', 'transportation_from_mmrc'
        ) else max(18, min(len(label) + 3, 30))
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    output.seek(0)
    return output
