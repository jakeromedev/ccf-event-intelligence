# Volunteers Excel review

Open an Event, then **Volunteers**. Approved administrators and standard users
with the existing Imports permissions can review and upload the workbook.
Registration-only accounts do not have access to this module.

Upload an `.xlsx` file containing **Volunteers Database**, with headers in row 1.
Only that sheet is read. The page preserves column order, source row numbers,
blank fields, and source values. Entirely blank rows are ignored. Search covers
every field; the roster displays 25 rows per page. The compact view shows last name, first name,
cluster, committee, role, contact number, email, and shirt size when available.
Use **Show all columns** to reveal the remaining source columns. The workbook
upload sits under **Replace workbook** after the first upload. Field-analysis
results remain in the snapshot but are not displayed on the page.
Cluster, Committee, Role, and Shirt size filters use values from the uploaded
sheet and appear when their source columns are present. Dropdown changes apply
immediately and retain search and sorting. **Apply** submits search text (and
also works without JavaScript); **Clear all** resets the view. Pagination
preserves the applied filters, and applying a new selection starts at page 1.
Click any column heading to toggle ascending/descending sorting. The default
is Last Name A–Z, with First Name as a tie-breaker. Sorting applies before
pagination and keeps blank values last. Filters and pagination retain the sort.
The table omits source row numbers and replaces Complete Name with the source
Last name and First name fields. Older sheets without both separate name fields
retain Complete Name rather than guessing how a person's name should split.
Formula cells use saved Excel results and are not recalculated. Numeric phone
cells cannot recover leading zeroes that were already lost in the source.

Uploads are limited to 10 MB, 100 MB expanded, 100 columns, and 20,000 data rows.
Invalid uploads leave the previous snapshot intact. Successful uploads replace
the Event's roster payload transactionally in `volunteer_snapshots`.
The original column order, source values, analysis, and upload metadata are
preserved as JSON text. SQL backups include these records. No raw workbook is
saved; retain the source workbook for future updates. Snapshots and backups
contain personal information. Responses use `private, no-store`.

There are no volunteer create, edit, or delete controls. Uploads do not change
registration batches or deduplicate people. The dashboard's Registered Volunteers
card counts roster identities verified as Registered against the current paired
registration exports. It excludes pending, uncertain, and unmatched records and
is independent of the shirt-size and transportation toggles.

## Registration verification

Under **Verify registrations**, upload the Generated Tickets and Registrants
CSVs together. The importer validates headers, unique registration/ticket codes,
the selected Event name, matching export slugs, volunteer ticket names, and
registrant-to-ticket links. It does not require a Buyers file or replace the
Event's active registration batch. Each CSV is limited to 10 MB and 20,000 rows.
A rejected pair preserves the previous verification snapshot.

Exports are joined by Ticket Code. A roster identity is confirmed only when one
unique candidate agrees on normalized name and email or phone. Whitespace and
case are normalized; Philippine mobile numbers in +63, 09, and 9 formats are
compared consistently. Name-only, conflicting contact matches, duplicate roster
identities, or multiple registrations for one volunteer require review. There
is no fuzzy matching or automatic identity merge.

- **Registered:** confirmed roster identity, Assigned in both exports, and
  Payment Validated on the generated ticket.
- **Pending validation:** confirmed identity, Pre-Assigned in both exports, and
  For Payment Validation on the ticket.
- **Needs review:** uncertain identity or other/inconsistent ticket states.
- **Not found:** no candidate registrant in the uploaded files; this is not proof
  that a person has never registered.

The compact roster includes a sortable Registration status column and an
immediately applied status filter. Expand a status for matching evidence and
source codes. Additional columns include registration code, ticket code, and
payment status. Registrants missing from the Excel roster are listed separately.
Generated tickets without registrants never count as registered volunteers.

The dashboard's T-shirt Size Distribution includes verified Registered volunteers
by default. Turn off **Include registered volunteers** to restore the existing
active-batch distribution. Volunteer sizes come from the original Excel roster's
`Shirt Size` field, falling back to `Shirt Sizes` when empty or absent. Registration
exports determine eligibility only. Pending and uncertain matches are excluded.
Missing roster sizes count as unreported; registration CSVs need no re-upload.

Transportation Plan has its own default-on **Include registered volunteers**
toggle. It uses outbound and return transportation answers from verified
Registered volunteers' registration CSVs, never roster travel answers. Both
toggles update only their own section without a page reload. Older verification
imports need the paired CSVs re-uploaded to retain transportation fields; until
then those trips count as unreported and the dashboard shows a reminder.

The validated pair is stored transactionally in `volunteer_snapshots` with kind
`registrations`, including filenames, import
timestamp/operator, counts, and the minimal registrant identity/ticket fields
needed for verification. Raw CSVs and unrelated medical/household fields are not
retained. Verification is recomputed from the current Excel roster on each view,
so replacing the workbook does not retain stale row-based matches. Both snapshot
kinds are event-scoped database records and are included in SQL backup/restore.
Deleting an event cascades to its snapshots. See [Database backups](DATABASE_BACKUPS.md)
for the one-time transfer of older JSON snapshots.

The supplied November 3, 2026, 2:34 PM exports contain 105 tickets and 6
registrants. All 6 match the 94-person B1G20 roster: 2 Registered, 4 Pending
validation, 0 Needs review, and 88 Not found. There are 99 generated tickets
without registrants. Four identities matched by name/email; two by name/phone.

## Initial B1G20 source review

The supplied workbook's Volunteers Database sheet has 94 populated rows and
49 columns. Row 1 is the header; the nonempty data occupies rows 2–95.

- Assignment/status: plantilla, signup, checking, cluster, committee, role.
- Identity/contact: complete and component names, nickname, phone, email,
  Facebook link, gender, birth month/year, civil status, workplace, profession.
- Event logistics: travel in each direction, two shirt-size fields, medical
  conditions/allergies, food restrictions.
- DGroup: status, members led, capacity, tenure, leader name and contacts.
- Church/ministry: affiliation, retreat/GLC/conference history, ministry
  service, requested cluster and committee responses.
- Submission: timestamp, privacy agreement, volunteer signup acknowledgment.

Items to resolve before CRUD design:

- `Column 49` (column H) is empty in every record.
- `Shirt Sizes` and `Shirt Size` agree across all 94 rows; both are preserved.
- Volunteer and DGroup leader phone fields each contain 92 text cells and two
  numeric cells. Future phone fields should preserve text and leading zeroes.
- Observed roles are CORE (58), FTV (33), ARC (2), and RC (1). The role header
  mentions Core, FTV, PTV, so a fixed role list needs review.
- The five requested committee fields are conditionally populated according
  to cluster; blanks should not automatically become required-field errors.
- No stable volunteer identifier has been defined. Excel row numbers are
  source references only, not durable person identifiers.

These observations do not impose a final schema or validation policy.
