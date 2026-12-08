# School OS

Multi-tenant school management platform — React frontend, FastAPI backend (`/api/v1`), MongoDB.

## Whole-school timetable: generate → review in Excel → draft → publish

The database is always the source of truth. Excel is only a controlled review/import format; uploading a
workbook never changes the published timetable and never publishes.

1. **Generate** (Timetable → Generator, needs *timetable.manage*). Generate the whole school and choose
   *Save as draft*. Partial results can only be saved as a clearly labelled partial draft.
2. **Export** (Timetable → Excel review → *Review workbook (.xlsx)*). Pick the *Working draft* or a specific
   published version. The workbook has:
   - one sheet per working day — periods down, class-sections across, frozen headings;
   - each lesson cell shows `Subject · Teacher (Tnn) · Room [Lnn]` and is a dropdown of the lessons allowed
     for that class (from Teacher Assignments and room rules), plus `FREE` and `UNASSIGNED`;
   - cells are coloured by teacher (legend on the *Teachers* sheet); colours follow the dropdown choice;
   - `BREAK` and `—` (period not in that class's bell) cells are locked; FREE is green, UNASSIGNED is amber;
   - an *About* sheet (school, academic year, version, export time, draft/published status, instructions)
     and a filterable *Lessons* list;
   - hidden, signed sheets (`_meta`, `_codes`, `_options`) holding stable ids and the base version.
   A colour-coded **day-wise PDF** (one page per day, classes across) is available from the same page and
   from Publish & versions → Download → *Day-wise matrix*.
3. **Edit in Excel.** Change a lesson by picking from the cell's dropdown.
   - To remove a lesson pick `FREE` (intended free period) or `UNASSIGNED` (a gap still to fill).
   - A **blank cell means "unchanged"** — it never deletes a lesson.
   - Do not rename/delete sheets, insert or delete rows/columns, or edit hidden sheets: the upload will be
     rejected as changed/tampered. Pasting text that is not a dropdown value is reported with its cell
     address. Save as `.xlsx` (max 5 MB). Google Sheets/LibreOffice generally keep the dropdowns but may drop
     sheet protection or conditional colours; the upload still works if the cell values are intact.
4. **Upload & review** (Excel review → *Choose .xlsx*, needs *timetable.manage*). The upload is checked for
   school, academic year, signature and base version. It is **rejected as stale** if the timetable changed
   after export (Master Grid edit, generator, another upload) or a newer version was published. You then see:
   - a change summary (added / edited / removed / FREE-or-gap marks) with before → after per cell;
   - blocking errors (teacher/room clashes, lessons in breaks or outside the bell, inactive or unavailable
     teachers, explicit teacher daily limits, room-type mismatches, locked classes, unknown values);
   - warnings (missing/excess weekly periods, UNASSIGNED gaps, teachers without an assignment, subject daily
     limits, ignored blank cells). Missing periods or UNASSIGNED gaps mark the result **PARTIAL**.
5. **Apply as draft.** Tick the confirmation (and the partial acknowledgement if partial) and click
   *Apply as draft*. Only changed class-sections are rewritten. Repeated clicks or duplicate uploads are safe.
6. **Publish** (Timetable → Publish & versions, needs *timetable.publish*): *Validate whole school* then
   *Publish whole school*. Partial drafts and UNASSIGNED gaps block publishing. Every publish is a new
   immutable version; *Restore to draft* brings an older version back for re-publishing.
7. **Notifications.** On publish, teachers whose periods changed and class teachers of any changed class get
   an in-app alert (bell icon). Each recipient also gets an outbox record (`timetable.published.notice`)
   with delivery status `in_app: delivered` and `sms / whatsapp / email: not_configured`.
   **SMS, WhatsApp and email are not connected in this release — nothing is sent externally**; the records
   are kept for the planned communications module.

Every export, upload (accepted or rejected), apply and publish notification is written to the school audit
log with the user, time, base version, validation outcome and resulting draft.

## Half-days (e.g. Saturday)

- **Setup:** Academic → School calendar. Mark the day as a half-day and pick its **last teaching period**
  (from the year's bell schedules). Saving a half-day without a last period is rejected. No cutoff is guessed.
- **Missing setup** (older data marked half-day with no cutoff): the generator shows a setup banner and refuses to
  run (`half_day_setup_required`); lessons on that day can't be added or published.
- **Generation** only uses periods up to the cutoff on that day. Later periods are *unavailable*, not free. The
  run diagnostics list each affected section and day, and `stats.available_periods` counts only real periods.
- **Master Grid, whole-school validation and publish** reject lessons after the cutoff (`after_half_day_cutoff`).
- **Excel review:** cells after the cutoff read `CLOSED (HALF DAY)` and are locked; any other value there is a
  blocking error. A lesson left there from older data is listed as *removed* in the preview.
- **Exports** (section/teacher PDF and Excel, day-wise PDF) label the day "half day, ends after P3" and grey out
  closed cells. The daily timetable and proxy runs never treat after-cutoff periods as teaching.
- **Changing half-days or a cutoff** returns every section to draft (`needs_review_reason: half_day_policy_changed`),
  makes older review workbooks and generator runs stale, and the timetable must be revalidated before publishing.

## Fees & billing (offline collection)

Menu: **Fees → Fee setup / Billing / Collect & accounts / Approvals / Reports**. All amounts are stored as whole
minor units (e.g. paise). Online payment gateways are not part of this release.

1. **Settings** – pick the school's currency (locked once the first demand is issued), the approval limit
   (empty = every discount/waiver needs approval), approver roles, receipt prefix and the optional sibling discount
   (off by default; family basis, active/same-year rules, order, from which child, % or flat, fee heads, stacking).
2. **Fee heads** – name, code, category, billing (monthly, quarterly, half-yearly, annual, one-time, custom
   installments), due day, applicable classes/students, service (transport…), late-fee rule (flat, % or per day,
   grace days, cap). A head used in demands, transactions or setup cannot be deleted – deactivate it instead.
3. **Structures** – per academic year and class; assign to classes/sections/students with an active enrollment.
   Once demands exist a structure can only be archived (issued demands never change). **Transport** – routes with
   stop fares; assign a student from a start date; end it with a last date.
4. **Billing** – *Preview* then *Issue demands* up to a date. Re-running never duplicates a demand for the same
   student + fee head + period. Approved concessions and the sibling rule are applied when a demand is issued.
   *Apply late fees* is repeat-safe (only the difference is added). Dates use the school's timezone.
5. **Collect** – offline payment (cash, cheque, DD, bank transfer, UPI, card POS, other; reference required except
   cash), payment date, collector, allocation to one or more demands or oldest-first; any remainder is kept as an
   advance and can be applied later. Every payment gets a numbered PDF receipt. Family view shows siblings together
   and splits one collection into one receipt per child; student-level records stay the source of truth.
6. **Corrections** – increases apply at once; decreases/waivers and concessions above the limit wait for an
   approver (never the requester). Payment reversal (e.g. bounced cheque) keeps the receipt marked *reversed*.
   Refunds record amount, method, date, reason and original payment, and must be approved by a different person.
   Nothing issued or paid is deleted; every step is in the student ledger and the audit log.
7. **Reports** – dues and collections by year, class, section, student, family, fee head and status, with CSV.

The admission fee status on applications is only an admission-stage marker; it is shown on the student account
but is not a payment and is not part of the ledger.

### Fee bills vs receipts

A *demand* is an internal line (one student + fee head + period). The family-facing document is the **fee bill**:
*Collect & accounts → student → Fee bill (PDF)* (or *Bill: unpaid due today*). It shows school, student, admission
no., academic year, class/section, each fee head and period with due date, discounts, late fees, adjustments, net,
paid and balance, plus totals, overdue, next due date, advance held, and currency. Printing a bill changes nothing.
Payment **receipts** stay separate (one numbered receipt per payment).

### Recovery after an interruption (admins)

The database here runs without multi-document transactions, so every money movement is saved as a keyed step on
the record it changes, together with the ledger entry it implies. Ledger entries are written by that key, so a
step can never be applied or written twice.

- **Retry is always safe.** Resubmitting the same payment/collection/adjustment/refund request (same idempotency key,
  sent automatically by the screens) finishes an interrupted save instead of creating a second one. Re-running
  demand generation or late fees also writes any ledger entries an earlier run missed.
- **Fee setup → Data health → Run recovery** completes or safely rolls back anything left half-done for 2+
  minutes: payments still "posting", interrupted allocations / reversals / refunds, approved adjustments not yet
  applied, interrupted family collections, missing ledger entries and wrong demand statuses. Running it again
  is harmless. If a recovered payment can no longer be allocated to the demand it was meant for (because the
  demand was paid meanwhile), the money is kept as an **advance** on the student and flagged on the receipt row.
- While an allocation, reversal or refund is being saved, other changes to the *same payment* get a "still being
  saved" message — wait a moment or run recovery.
- **Family collections** keep a batch with each child's result. If only some children were recorded, the family
  view lists the collection with *Retry* (same allocations) or *Retry, keep as advance*; completed children are
  never recorded twice.
- Concurrent requests cannot over-allocate a demand, over-refund a payment or issue duplicate receipt numbers
  (receipt numbers and ledger event keys are unique per school).
- **Adjustments and refund requests require an `idempotency_key`** (8–80 characters; missing → `422` with a
  clear message). The key is unique per school and per operation type (adjustments and refunds are separate).
  Sending the same key again returns the *original* record with its current status (`duplicate: true`) and never
  creates another record, approval-queue item, ledger entry or audit event; simultaneous requests with one key
  produce one record. Reusing a key with different details (amount, reason, kind, demand / payment, method,
  date, reference) returns `409 idempotency_key_reused` and saves nothing. The screens create one key each time a
  dialog is opened and reuse it for every retry in that dialog; open a new dialog to submit something different.

### Older enrollments without a class link

Enrollments created before the academic class/section links are matched by name only when exactly one class (and
section) fits. Unmatched, ambiguous, duplicate-named, missing-section or doubly-enrolled students are **not billed**;
generation reports them as `enrollment_needs_mapping` with the reason. Fix them in **Fee setup → Data health**:
pick the class and section (the enrollment keeps its ID; the change is audited). Students with two active
enrollments must be corrected in the student record. Already-issued demands and payments are never changed.


## Tests

`backend/tests/test_tt_review_workbook.py` runs the app in-process against a throw-away database
(`schoolos_test_review_<random>`, dropped afterwards) — it never touches the preview/production database:

```
cd backend && python -m pytest tests/test_tt_review_workbook.py -n 0 -q
cd backend && python -m pytest tests/test_tt_review_workbook_edge.py -n 0 -q
cd backend && python -m pytest tests/test_tt_half_day.py -q
cd backend && python -m pytest tests/test_fees.py -q
cd backend && python -m pytest tests/test_fees_integrity.py -q
```

Run the two fee suites as separate commands (each pins its own throw-away database).

`test_tt_half_day.py` also refuses to start unless `MONGO_URL` points at a local MongoDB (`localhost`,
`127.0.0.1`, `::1`) or a host listed in `TEST_MONGO_ALLOWED_HOSTS`.

Run each isolated-DB file in its own pytest command (each binds the app to its own throw-away database at import).

No database migration is needed: new fields (`free_cells`, `unassigned_cells`, `import_id`) are optional and
new collections (`timetable_imports`) and indexes are created on startup. `half_day_last_period` on the
working-day policy is optional too; schools that already have half-days must pick a cutoff once in School calendar.
