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

### Mid-session admissions

**Who counts:** only enrollments with a staff-entered **effective joining date** after the academic year's start
(Fee setup → Mid-session → *Set joining date*; reason required, audited). Enrollments without one follow the normal
schedule; if their record starts after the year began they are flagged "needs joining date" in the preview and the
Mid-session tab instead of being guessed.

**Setup (Fee setup → Settings → Mid-session admissions):** school default (initially *Full academic-year charge*),
proration basis, joining-month treatment, one-time fee rule, and whether student exceptions are allowed and how
they are approved. Optional overrides: per fee head (Heads form) and per structure item (chosen when the structure is
created; issued structures cannot be edited). **Precedence:** approved student exception (only when exceptions are
on) > structure-item override > fee-head override > school default.

**Rules** (E = joining date; each fee head's own schedule defines its periods: a month, a quarter / half-year, the
whole year for annual, and for custom installments from its due date to the day before the next one):

| Policy | Before E | Period in progress on E | After E |
|---|---|---|---|
| Full academic-year charge | full | full | full |
| Start from next billing period | excluded | excluded (unless it starts on E) | full |
| Prorate – remaining installments | excluded | full | full |
| Prorate – calendar months | excluded | amount × months left ÷ months in period | full |

For calendar months, the joining month counts as 1 (*full month*, default), 0 (*skip*) or days left ÷ days in that
month (*prorate by days*, so leap-year February uses 29). Custom schedules always use remaining installments. Amounts
are in the school currency's smallest unit, rounded half-up. The reduction stays on the period it belongs to, so each
remaining demand shows its own amount. **One-time fees** (e.g. admission) are never prorated: *charge once in full*
(default) or *do not bill mid-session joiners*.

**Worked examples** (year 1 Apr 2027 – 31 Mar 2028, joining date 15 Oct 2027):
- Monthly tuition ₹1,000, prorate, full month: Apr–Sep excluded; Oct ₹1,000; Nov–Mar ₹1,000 each.
- Same with prorate by days: Oct = ₹1,000 × 17/31 = ₹548.39.
- Annual fee ₹12,000, prorate, full month: ₹12,000 × 6/12 = ₹6,000 (Oct–Mar). With prorate by days: × (5 + 17/31)/12 = ₹5,548.39. With skip: ₹5,000.
- Quarterly ₹3,000, start from next period: Q3 (Oct–Dec) started 1 Oct, so billing starts at Q4 (Jan); joining 1 Oct instead bills Q3.
- Joining 15 Feb 2028, monthly ₹1,000, prorate by days: Feb = ₹1,000 × 15/29 = ₹517.24.

**Issuing:** Billing → *Preview* shows, per student and fee head: period dates, joining date, policy and where it came
from, original amount, change, final amount and the formula, plus excluded periods. *Issue previewed demands* only
works with that preview, and is refused with "preview again" if setup, joining dates or filters changed in between, so
the issued amounts are always the previewed ones. Re-running never duplicates a demand. Already-issued demands are never
recalculated; the preview lists any that differ from today's rules so you can correct them with an adjustment or waiver.

**Student exceptions** (when allowed): pick a policy for one student (all heads or one head) with a reason. With
*request + different approver*, an approver role (not the requester) must approve it before it applies; with *fee staff
set directly*, it applies at once. Exceptions can be revoked; every step is in the audit log.

**Not covered:** transport is billed from each subscription's own start date (unchanged). The policy affects demands
only; it does not change concessions already approved.


## Online fee payments (Razorpay)

Online payments extend the fee module; they do not create a second ledger. A gateway payment becomes an ordinary fee
payment (`channel: online`, method `online`) posted through the same posting service as offline payments: one payment,
one receipt from the school's receipt series, one ledger credit, linked to the student, demands, academic year,
payment order and the merchant account that processed it.

**Funds flow (bring your own merchant account).** Each school connects its *own* Razorpay account; every API call uses
that school's keys and Razorpay settles to that school's bank account. School OS never receives, holds, pools or splits
fee money (no Route/Transfers). Razorpay documents this per-merchant key model; if School OS itself onboards schools
or manages payments on their behalf commercially, get Razorpay's written Partner/Aggregator approval first.

### Setup (per school)
1. Platform: `PAYMENT_CREDENTIALS_KEY` must be set in the backend environment (Fernet key; comma-separate several to
   rotate, newest first). Generate one with
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. In production, keep it
   in the deployment's secret store, not in source control. Live mode stays off unless `PAYMENTS_LIVE_ENABLED=true`.
2. Platform console → Payment providers: only providers with a tested adapter are listed (Razorpay); a disabled
   provider blocks new payment links but keeps refunds and reconciliation working.
3. School owner/admin → Settings → Payments (also offered right after registration):
   - Razorpay Dashboard in **Test Mode** → Account & Settings → API Keys → Generate key. Paste the key id
     (`rzp_test_…`), key secret, and a webhook secret of 16+ random characters. **Save & test connection** must pass.
   - Razorpay Dashboard → Webhooks: add the URL shown on the page
     (`<backend>/api/v1/payments/webhooks/razorpay/<school id>`), the same webhook secret, and the events
     `payment.authorized, payment.captured, payment.failed, order.paid, refund.processed, refund.failed`.
   - Switch on **Accept online payments**; optionally allow part payments and set link validity (1–168 h, default 48).
4. Live: generate Live keys in the school's own activated account, choose Live, confirm activation, add the Live
   webhook. Never use production credentials while developing; development and tests use sandbox keys or mocks.

Secrets are encrypted at rest, shown only as `••••1234`, never sent to the browser, and never logged. Card numbers, CVV
and UPI details are entered only in Razorpay Checkout. Changing or rotating credentials creates a new account version
used for new orders only; older payments keep their account for refunds and reconciliation (if that key was
regenerated, the school's current account of the same mode is used).

### Flow and status lifecycle
Staff (fees.collect) open a student in Collect & accounts → **New payment link**. The server prices the order from the
student's open demands in the school currency (INR for Razorpay); the browser can't set the amount, currency, school or
status. Part payments are allowed only when the school enables them; they fill the oldest demands first. Advances are
not taken online. Only one open order may cover a demand: each demand is reserved atomically for one order (a unique
reservation per school and demand), so simultaneous requests with different keys get one link and `409
active_order_exists` for the rest. Closing, expiring or paying the order frees the reservation; a reservation is
taken over only if its order is closed, expired for more than 15 minutes, or was never saved (crash, after 30 s).

If Razorpay creates the order but the app stops before saving its id, the next retry (same key) or reconciliation
looks the order up at Razorpay by its receipt (the local order id) and adopts it instead of creating another.

`created → pending (checkout opened/authorised) → succeeded | failed (retryable) | cancelled | expired`,
`succeeded → partially_refunded → refunded`. Out-of-order events can never move an order backwards. A capture that
arrives after a link was cancelled or expired is still posted (the money was taken), and is flagged "late capture".

The family's browser return (`/pay/<token>`) is informational: its signature is verified and then the server asks
Razorpay for the payment status before posting. Otherwise payment is confirmed only by a webhook whose
`X-Razorpay-Signature` (HMAC-SHA256 of the raw body) verifies against the webhook secret of the exact saved account
that created the order (or, for refunds, processed the payment). Later versions that only rotated secrets of the same
key id are also accepted; another saved account of the same school is not. Each `X-Razorpay-Event-Id` is processed
once per school and account; a failed processing attempt returns HTTP 500 so Razorpay
retries. Failed, abandoned, cancelled and expired orders create no payment, receipt or ledger credit.

### Refunds
Refunds of online payments use the existing request → different-person approval flow with method `gateway`. On
approval the refund is sent to Razorpay with `X-Refund-Idempotency` (`gateway_pending`); the ledger debit and receipt
update happen only when Razorpay confirms (`refund.processed` webhook or reconciliation), then the refund is
`approved`. A provider failure becomes `gateway_failed` with nothing posted. Every provider refund result (webhook or
status check) must match the approved refund's provider payment id, amount and (once known) refund id; otherwise it is
recorded as a mismatch, audited, reported by reconciliation, and nothing is posted or failed. Pending gateway refunds
count against the refundable amount. Online payments cannot be reversed (use a refund).

### Reconciliation
Settings → Payments → **Check only** (dry run) or **Reconcile & repair**. It checks every unresolved record whatever
its age (open orders, cancelled/expired orders until a provider check at least 7 days after closing finds nothing,
paid orders whose posting is unfinished, orders with mismatches, pending gateway refunds) plus paid orders from the
last 7 days, least recently checked first, 200 per run (`orders_remaining` shows what is left). It posts captured payments that never arrived by
webhook, finishes interrupted postings, captures authorised payments, expires stale links, completes or fails gateway
refunds, and reports mismatches (wrong amount/currency, payment differs from receipt, authorised after close) without
changing them. Every step is idempotent. Staff can also press **Check status** on one order.

**Limitations:** Razorpay is the only adapter; INR only; reconciliation runs on demand (no schedule); Checkout needs
the family's browser to load `checkout.razorpay.com`; no parent login (families pay through the shared link); automated
tests use a mocked Razorpay API, so a real sandbox run still has to be done with the school's own test keys.


## Payroll (Staff Master + Attendance + Leave → Payroll)

Payroll is separate from fees: it never touches receipts, fee payments or the fee ledger. Everything is per school.

### Setup (Staff → Payroll → Setup / Salary)
1. **Periods, cutoffs, rules:** period start day (1 = calendar month; 26 = 26th–25th, named by the month it ends in),
   pay day (same or next month), attendance cutoff (days after period end before a run can be submitted), automatic LWP
   for absences without approved leave (**off by default**), and the late rule (off by default).
2. **Pay groups** choose how one day's pay is counted: *calendar* days in the period, *working* days (group's weekdays
   minus school holidays), or a *fixed* number of days (e.g. 30).
3. **Components:** BASIC, HRA and the statutory templates PF, ESI, PT and TDS are created without rates. Edit, delete
   (if never used; otherwise it is deactivated) or add components. Rule-based components hold effective-dated rules:
   `employee_pct`/`employer_pct` of `gross` or listed `base_components`, optional `base_cap`, eligibility `min_gross` /
   `max_gross`, or `slabs` of fixed amounts by gross. No rate is built in. TDS is a per-employee monthly amount.
4. **Salary structures** are effective-dated per employee (pay group, BASIC amount, % lines such as HRA 40% of BASIC,
   fixed deductions, statutory codes, bank details). A new structure closes the previous one the day before; dates inside
   an already submitted/finalized period are refused.
5. Settings, each pay group and each component used must be **marked reviewed** before a run can be finalized;
   any edit clears the review.

### Calculation rules
- Inputs are only approved leave and recorded staff attendance (including approved attendance corrections). Per working
  day in employment: approved paid leave → paid; approved unpaid leave → LWP; present/late/excused → paid;
  half-day → ½ paid + ½ unexplained; absent or on_leave without approved leave → unexplained; no record → missing.
  Pending leave and pending corrections are flagged, never deducted.
- Unexplained days are deducted only if automatic LWP is on, or a reviewer adds an audited **attendance adjustment**
  (`lwp_days`, `excused_days`, `late_waived`). Missing records are never auto-deducted.
- Late rule: `floor(max(0, lates − waived − grace) ÷ per) × deduct_days`.
- Unpaid days = unpaid leave + auto LWP + reviewer LWP + late rule + days not employed (joining/exit), capped at the basis.
- Each LWP-reducible earning = `amount − round(amount × unpaid ÷ basis)`; amounts are integer paise, rounded half-up.
- Statutory: base (gross or listed components after LWP) → cap → % for employee and employer; slabs by gross;
  skipped when gross is outside the eligibility range. A statutory code with no rule in effect on the period end blocks
  finalization.
- The preview shows attendance inputs, the LWP formula, each earning/deduction formula, employer contributions and net.

**Worked example** (calendar basis, November = 30 days): BASIC ₹30,000, HRA 40% of BASIC, TDS ₹1,000, PF 12%/12% of
BASIC capped at ₹15,000, PT ₹200 for gross ≥ ₹15,000. Two days of approved unpaid leave, one absence and one missing
day not yet reviewed: unpaid = 2. BASIC = 30,000 × 28/30 = ₹28,000; HRA = 12,000 × 28/30 = ₹11,200; gross ₹39,200;
PF = 12% of ₹15,000 = ₹1,800 (employer ₹1,800); PT ₹200; net = 39,200 − 1,000 − 1,800 − 200 = **₹36,200**.
With the late rule (grace 3, per 1, 0.5 day) and 5 lates, one waived: (5 − 1 − 3) ÷ 1 × 0.5 = 0.5 day; adding a
reviewer LWP of 1 day for the missing day gives 3.5 unpaid days and BASIC = 30,000 − 3,500 = ₹26,500.
Working basis: a joiner on 16 Nov with 21 working days and 10 before joining gets BASIC 20,000 × 11/21 = ₹10,476.19.

### Run lifecycle
`draft` (Calculate/Recalculate; review every flagged row) → `submitted` (only after the attendance cutoff, and only if the
data still matches the preview) → `approved` (by a **different** user with payroll.approve) → `finalized` (payslips
issued; requires reviewed settings). One regular run per period; creating it again returns the same run. Finalizing is
repeat-safe (one payslip per employee per run, numbered `PS-<period>-<employee code>`). Finalized runs and payslips
are never recalculated; corrections go into a **supplemental run** (`PS-<period>-S<n>-<code>`) with its own approval.

### Payments
From a finalized run, download the bank transfer sheet (unpaid employees only), pay through the bank, then record each
confirmed reference. A failed transfer can be recorded and retried; a salary already paid cannot be paid again (same
reference = harmless retry, different reference = refused). No money moves from the app.

### Roles
Owner/school admin: everything. Principal: view + approve/finalize. HR officer: configure + prepare. Accountant: view +
bank sheet/payments. Teachers and staff: **My payslips** only, matched by the login linked to their staff record.

**Limitations:** monthly periods only; one salary structure per period (the one in effect at period end, no mid-period
split); no payroll tax computation (TDS amount is entered); bank sheet is a generic CSV (not a bank-specific format);
leave encashment, loans and arrears automation are not included (use supplemental runs).


## Tests

`backend/tests/test_tt_review_workbook.py` runs the app in-process against a throw-away database
(`schoolos_test_review_<random>`, dropped afterwards) — it never touches the preview/production database:

```
cd backend && python -m pytest tests/test_tt_review_workbook.py -n 0 -q
cd backend && python -m pytest tests/test_tt_review_workbook_edge.py -n 0 -q
cd backend && python -m pytest tests/test_tt_half_day.py -q
cd backend && python -m pytest tests/test_fees.py -q
cd backend && python -m pytest tests/test_fees_integrity.py -q
cd backend && python -m pytest tests/test_fees_midsession.py -q
cd backend && python -m pytest tests/test_payments.py -q
cd backend && python -m pytest tests/test_payroll.py -q
```

Run the two fee suites as separate commands (each pins its own throw-away database).

`test_tt_half_day.py` also refuses to start unless `MONGO_URL` points at a local MongoDB (`localhost`,
`127.0.0.1`, `::1`) or a host listed in `TEST_MONGO_ALLOWED_HOSTS`.

Run each isolated-DB file in its own pytest command (each binds the app to its own throw-away database at import).

No database migration is needed: new fields (`free_cells`, `unassigned_cells`, `import_id`) are optional and
new collections (`timetable_imports`) and indexes are created on startup. `half_day_last_period` on the
working-day policy is optional too; schools that already have half-days must pick a cutoff once in School calendar.
