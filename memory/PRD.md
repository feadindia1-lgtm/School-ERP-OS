# School OS — PRD & Build Log

## Original problem statement (Prompt 0)
Build the foundation of a production-ready multi-tenant SaaS platform called **School OS**. It combines Front Porch (CRM) with Main House (ERP). This prompt establishes the platform-level foundation only: project structure, database strategy, authentication foundation, tenant middleware/dependencies, RBAC foundation, API structure, error-handling pattern, logging, health endpoint, environment config, and tenant-isolation tests. No business modules are implemented yet.

## Architectural choices
- **Backend:** FastAPI + Motor + PyJWT + bcrypt (MongoDB).
- **Frontend:** React 19 + Tailwind + Shadcn UI + Framer Motion + Phosphor icons.
- **Auth:** JWT access (30 min) + refresh (7 d) in httpOnly Secure SameSite=None cookies. Bearer header fallback for API clients.
- **Multi-tenancy:** `tenant_id` on every school-owned document; tenant enforcement in service-layer deps, not the UI.
- **RBAC:** 11 roles → 24 granular permissions. Endpoints check permission strings, never role names.
- **Audit:** Central `audit_service.log_event()` writes actor, resource, IP, old/new value.
- **API:** Everything under `/api/v1/…` so `/api/v2` can coexist later.
- **Errors:** Central handler emits `{error: {code, message, details}}`.

## User personas
- **Platform Super Admin** — Emergent-side operator. Manages tenants across the entire SaaS.
- **School Owner / Management** — Runs their own school; full school-admin permissions.
- **Principal / School Admin / Admission Officer / Accountant / HR Officer / Teacher / Class Teacher** — Staff roles with tailored permission sets.
- **Student / Parent** — Read-only school view (future modules will unlock more).

## Core requirements (static)
- Tenant isolation enforced server-side.
- API-first — native apps consume the same endpoints.
- Auditable sensitive actions.
- Consistent error envelope, no raw stack traces.
- Configurable via environment variables only.

## Implemented (2026-02-09) — foundation
- Backend project restructured into `app/{core,models,services,api/v1}`.
- Config + Motor client + startup index creation.
- Bcrypt password hashing, PyJWT token helpers with JTI, refresh-token revocation on logout.
- Full RBAC catalogue (11 roles, 24 permissions) with role→permission map.
- Tenant-aware deps: `get_current_user`, `require_permission`, `require_platform_admin`, `require_tenant_user`, `enforce_tenant`.
- Central audit service and unified error envelope with FastAPI exception handlers.
- Auth endpoints: `register-school`, `login`, `refresh`, `logout`, `me` — brute-force lockout (5 fails / 15 min) using correctly parsed leftmost X-Forwarded-For.
- Platform routes: `/platform/tenants`, `/platform/tenants/{id}` (view/update), `/platform/audit-logs`, `/platform/stats`.
- School routes: `/school/`, `/school/users`, `/school/rbac`, `/school/audit-logs`.
- Meta routes: `/health`, `/meta`.
- Frontend: Landing (bento marketing), Login, Register-School, Platform Console (tenants + platform audit), School Console (8 module coming-soon cards, users CRUD, RBAC catalog, school audit).
- Docs: `/app/docs/ARCHITECTURE.md`, `/app/auth_testing.md`, `/app/memory/test_credentials.md`.
- Verified: 24/24 backend tests pass — tenant isolation, RBAC, audit, error envelope, brute-force lockout. Frontend flows 100%.

## Implemented (2026-02-09) — Prompt 1: SaaS onboarding
### Backend
- Extended `Tenant` model with `short_name, school_code, board, school_type, contact, academic, branding, modules, trial_ends_at, subscription_started_at`. Enum sets exposed (`BOARDS`, `SCHOOL_TYPES`, `SCHOOL_STATUSES`, `PLANS`) and `DEFAULT_MODULES / DEFAULT_BRANDING / DEFAULT_CONTACT / DEFAULT_ACADEMIC`.
- New `Alert` model + `alert_service.create_alert()`; pricing map in `services/pricing.py` (trial/starter/standard/premium/enterprise).
- Expanded `TenantOut` and `AuthResponse` (with `impersonation` block); added wizard DTOs (`WizardInstitution/Contact/Academic/Administrator/Branding/Modules`, `CreateSchoolRequest`, `CreateSchoolResponse`), `TenantStatusChange`, `TenantPlanChange`, `TenantEntitlementsUpdate`, `ImpersonateRequest`, `AlertOut`, `PlatformStats`.
- New / updated platform endpoints under `/api/v1/platform`:
  - `POST /schools` — wizard onboarding (creates tenant + `school_admin`, generates temp password if omitted, alerts + audits).
  - `GET  /tenants` — filtered by status/query.
  - `GET  /tenants/{id}` · `PATCH /tenants/{id}` — extended fields.
  - `POST /tenants/{id}/status` — activate / suspend / archive (audits, raises alert on suspend/archive).
  - `POST /tenants/{id}/plan` — change plan, records MRR delta and sets `subscription_started_at`.
  - `POST /tenants/{id}/entitlements` — merge module toggles (unknown keys ignored).
  - `GET  /tenants/{id}/usage` — users total + by-role, audit_events_30d, logins_30d.
  - `GET  /stats` — dashboard KPIs (`total/active/trial/suspended/archived`, students, teachers, users, MRR, audit_events_30d, subscription_status mix, recently_onboarded, open_alerts).
  - `GET  /alerts` · `POST /alerts/{id}/acknowledge`.
  - `POST /tenants/{id}/impersonate` · `POST /impersonate/exit` — full support mode with reason (>=4 chars), separate `impersonator_id` cookie, and `impersonation.start` / `impersonation.end` audit events.
- New `GET /api/v1/auth/session` — returns full session `{user, tenant, impersonation}`.
- Security: `create_access_token` accepts arbitrary claims; `get_current_user` surfaces `impersonated_by` + `impersonation_reason` on the user dict for downstream audit.
- New indexes: `tenants.school_code` (sparse), `tenants.status`, `alerts (tenant_id, acknowledged, created_at desc)`, TTL 24 h on `login_attempts.last_attempt`.

### Frontend
- Introduced sidebar shell `PlatformShell` (Dashboard / Schools / Alerts / Audit log) — foundation for future ERP module navigation.
- `PlatformDashboardPage` — 8 KPI tiles, recently-onboarded list, subscription-mix panel, open-alerts CTA.
- `PlatformSchoolsPage` — searchable + status-filtered tenants table.
- `PlatformSchoolNewPage` — 6-step wizard (Institution → Contact → Academic → Administrator → Branding → Modules); success screen displays generated temp password.
- `PlatformSchoolDetailPage` — Overview edit, plan change, entitlement toggles, usage KPIs, and support-mode dialog with mandatory reason.
- `PlatformAlertsPage` — open/all tabs, per-row acknowledge.
- `PlatformAuditPage` — action-prefix filter, dense table.
- `ImpersonationBanner` — global yellow support-mode banner with one-click exit.
- `AuthContext` upgraded to hydrate from `/auth/session` and expose `impersonation` + `exitImpersonation()`.
- `SchoolConsolePage` — module cards now reflect the tenant's `modules` toggles (enabled/disabled); impersonation banner rendered when applicable.
- `App.js` — nested routes under `/platform` via `PlatformShell`; catch-all `*` route.
- Verified: **41/41 backend tests pass** (24 foundation + 17 Prompt 1). Frontend flows 100% including wizard end-to-end, impersonation round-trip, alert acknowledgment.

## Prioritized backlog

### P0 (next prompts)
- **Front Porch (CRM):** Inquiry → Follow-up → Campus Visit → Application → Documents → Approval → Admission Fee → Student conversion.
- **Students module:** Registry, guardians, transfer, certificates.
- **Academic Years, Classes, Sections, Subjects.**

### P1
- Attendance (class-teacher + biometric hooks) with `attendance.override` audits.
- Timetable + proxy scheduling.
- Fee structures + collection + refunds.
- Communication (announcements, notifications).

### P2
- Payroll (salary components + statutory).
- Exams + marks + report cards.
- Curriculum syllabus + lesson plans + curriculum execution tracking.
- Analytics + reports.
- Subscriptions & billing for tenants.
- Integrations (SMS, email, payments).
- Expo/React Native mobile app on the same `/api/v1`.

## Not implemented (by design)
All business domains beyond auth/tenants/users/roles/audit are scaffolded via permissions only. Their endpoints will land in `/api/v1/{domain}` in subsequent prompts.

## Implemented (2026-02-09) — Prompt 2: CRM + Admissions
### Backend
- Extended RBAC with granular `crm.*` and `admission.*` permissions; ADMISSION_OFFICER role wired to the CRM-heavy subset.
- New models: `CrmLead`, `CrmActivity`, `Followup`, `CampusVisit`, `AdmissionApplication`, `AdmissionDocument`, `AdmissionDocumentType`, `AdmissionConversion`, `AdmissionSettings`, `StudentStub`, `GuardianStub`.
- New services: `numbering.py` (concurrency-safe `INQ/ADM/STU-YYYY-NNNNNN` via atomic counters), `storage.py` (`LocalFilesystemStorage` under `/app/storage/tenants/{tenant_id}/`), `conversion.py` (idempotent).
- New routers: `/school/crm/*` (leads, duplicate detection, activities, follow-ups today/overdue/upcoming, visits + double-booking guard, settings, dashboard), `/school/admissions/*` (applications with state machine, doc upload/verify/reject + secure download, idempotent convert with `admission.override` guardrail).
- New indexes on all Prompt-2 collections including uniqueness on `(tenant_id, inquiry_number)`, `(tenant_id, application_number)`, `(tenant_id, application_id)` for conversions.
- All sensitive actions audited via existing `audit_service`.

### Frontend
- Introduced `SchoolShell` sidebar (Overview + Front Porch group + Administration group). Inherits tenant `branding.primary_color` / `accent_color`.
- New pages: `AdmissionsDashboardPage` (10 KPIs + stage/source breakdown), `InquiriesPage` (kanban + list + filters + pagination), `CreateInquiryDialog` (live duplicate detection, force override), `KanbanBoard` (drag-drop stage moves), `InquiryDetailPage` (prospect profile — timeline + follow-ups + stage select + create-application), `ApplicationsPage`, `ApplicationDetailPage` (document checklist with progress bar, upload/verify/reject flow, state-machine status transitions, one-click Convert to Student), `CampusVisitsPage`, `CrmConfigPage` (stages, sources, doc types with required/optional/conditional selector, block-approval toggle).
- `App.js` — nested routes under `/school` via `SchoolShell`; preserves original overview at `/school`.

### Test results
- **72/72 backend tests pass** (24 foundation + 17 platform Prompt 1 + 31 new CRM+admissions). Frontend Prompt 2 flows verified 100% (iter 6).
- Prompt 0 and Prompt 1 remain fully green — no regressions.

## Implemented (2026-02-09) — Prompt 3: Student Master + Guardian/Family
### Backend
- Canonical `Student` model replaces the Prompt-2 `StudentStub` in place (same `students` collection, IDs preserved). Full identity, snapshot placement, provenance, and lifecycle state (8 states) columns.
- New collections/models: `guardians`, `student_guardians` (M:N with relationship flags), `student_enrollments` (per-year history), `families` (sibling/fee scope container).
- New service `services/conversion.py` runs idempotent Application→Student conversion (dedupe on `(tenant_id, application_id)` via `admission_conversions`).
- New router `/api/v1/school/students*`, `/guardians*`, `/families*` — 24 endpoints total, all RBAC-gated by 12 new granular permissions (`student.*`, `guardian.*`, `family.*`, `student.guardian.*`, `student.enrollment.*`).
- New aggregate endpoints: `GET /students/stats` (Total, Active, New-this-year, Missing-info); `GET /students/{id}/timeline` (audit stream); `GET /guardians/{id}/students` (reverse lookup).
- Indexes on all new collections; tenant isolation enforced at query level; all mutating actions audited.

### Frontend
- `StudentsPage`: 4 KPI cards, status/class/year filters, sort dropdown, search, paginated table with clickable rows.
- `StudentDetailPage`: header with initials/status pill, 6 tabs (Overview, Academic, Guardians, Documents inherited from admission, Enrollments, Timeline), status change with reason, link/unlink guardian dialog, new-enrollment dialog, cross-links to family/guardian pages.
- `GuardiansPage` + `GuardianDetailPage`: search/paginated list, create dialog, inline edit, linked-students panel.
- `FamiliesPage` + `FamilyDetailPage`: create dialog, siblings + guardians panels, inline edit.
- Routes registered under existing `SchoolShell`.

### Test results
- **91/91 backend tests pass** (24 foundation + 17 Prompt 1 + 31 Prompt 2 + 17 Prompt 3 + 2 new endpoint E2E). 0 regressions.
- Frontend Prompt 3 flows verified end-to-end (KPIs, tabs, dialogs, cross-navigation, tenant isolation).

### Architectural guarantees
- **Single Student Master** — `StudentStub` code path removed; conversion writes directly to `students`.
- **Idempotent admission conversion** — repeat calls return the same `student_id`.
- **No parallel collection** created for Prompt 3.

## Implemented (2026-02-11) — Prompt 4: Academic Structure & School Calendar
### Backend
- New models (`app/models/academic.py`): `AcademicYear`, `BoardConfig`, `AcademicClass`, `AcademicSection`, `Subject`, `SubjectGroup`, `Room`, `BellSchedule` (inline periods), `WorkingDayPolicy`, `Holiday`, `TeacherAssignment`. Preset dictionary `BOARD_PRESETS` for CBSE/ICSE/IB/IGCSE/STATE/CUSTOM (labels + term structure).
- New RBAC block `ACADEMIC_PERMISSIONS` (10 granular): academic.view, academic.year.manage, academic.class.manage, academic.section.manage, academic.subject.manage, academic.room.manage, academic.schedule.manage, academic.calendar.manage, academic.assignment.manage, academic.board.config. School admin/owner/principal receive full set; teachers/class_teachers receive read-only view; admission officers receive view.
- 24 endpoints under `/api/v1/school/academic/*` with full RBAC + tenant scoping + audit logging.
- Validation rules: unique class code per year, unique section name per class, unique subject/room code per tenant, bell-schedule period non-overlap + no duplicate period_no, working-day/weekly-off conflict, teacher-user role validation, class-teacher uniqueness per section, teacher-assignment duplicate detection, historical year read-only (409 year_archived).
- Student model extended with denormalized FKs (`academic_year_id`, `class_id`, `section_id`) alongside existing string snapshots — kept both maintained for backward compatibility (per user choice 1a).
- Indexes: 15 new indexes covering all uniqueness + query paths.

### Frontend
- 9 new pages under `pages/school/academic/*`: AcademicOverviewPage (8-tile dashboard), AcademicYearsPage (create/set-current/archive), ClassesSectionsPage (nested), SubjectsPage (tabbed subjects+groups), RoomsPage, BellScheduleEditorPage (period grid + save), WorkingDaysHolidaysPage (weekday toggles + holidays), TeacherAssignmentsPage (matrix), BoardConfigPage (preset+labels+terms).
- Shared helpers `useAcademicYears` / `useCurrentYear` (localStorage-backed year selector) in `academic/_shared.js`.
- `SchoolShell` sidebar extended with "Academics" group (9 links); 10 nested routes registered in `App.js`.

### Test results
- **127/127 backend pytest** (89 foundation/CRM/admissions/student + 2 endpoint E2E + 36 academic). Zero regressions.
- **Frontend E2E fully green** — every data-testid resolved, every mutation flow verified.

### Board terminology handling
Presets + admin override implemented per user choice 2c. GET /board-config seeds from tenant.board (falls back to CBSE) and always returns the presets dictionary for the UI to offer as radio buttons; PATCH applies user overrides that survive preset changes.

### Grading scale / marks
Deferred to Prompt 6 (Exams) per user choice 3b; `marking_style` field on BoardConfig captures the placeholder without affecting current behaviour.

### Teacher assignment source
Points to existing `users` collection filtered by role in {teacher, class_teacher} per user choice 4a; no separate Teacher/Staff model introduced.

## Implemented (2026-02-12) — Prompt 5 (Phase 2): Staff Master + Leave Foundation
### Backend
- New models (`app/models/staff.py`): `Department`, `Designation`, `Employee` (canonical), `EmployeeDocument`, `EmployeeQualification`, `LeaveType`, `LeaveBalance`, `LeaveApplication`, `LeaveAdjustment`.
- Employee gains attendance hooks (`biometric_id`, `attendance_number`, `default_working_days`) — Prompt-6 Attendance will consume directly.
- Auto EMP-YYYY-NNNN via existing `numbering` service; admin override supported with uniqueness enforcement (user choice 2c).
- Employment types (full_time/part_time/contract/visiting/intern/consultant) and 8 lifecycle statuses (active/probation/on_leave/suspended/resigned/terminated/retired/notice_period).
- Leave workflow with **per-type approval_steps (1 or 2)** — user choice 4c. Two-step routes pending → approved_l1 → approved; single-step goes straight to approved.
- Leave presets shipped (CL/SL/EL/CO/ML/PL/LWP) returned inline with GET /leave-types; admin can start from a preset, override every field, or create fully custom — user choice 3c.
- Balance auto-materialization on first leave application; approve debits, cancel restores, manual adjust writes to `leave_adjustments` audit trail.
- 15 new RBAC permissions (`staff.*`, `leave.*`) wired to owner/admin/HR/teacher roles.
- `TeacherAssignment` extended with optional `employee_id`; auto-resolved at write time from linked `users.employee_id` — no regression to Prompt-4 API (user choice 1a).
- 15 new DB indexes covering uniqueness + query paths.
- New endpoints: 30 under `/api/v1/school/staff/*` — departments, designations, employees (CRUD + status + overview), documents, qualifications, leave-types (CRUD), leave-balances (list + adjust), leave-applications (list/apply/approve/reject/cancel).

### Frontend
- 5 new pages under `pages/school/staff/*`: `StaffPage` (KPIs + filters + pagination + create), `StaffDetailPage` (4-tab profile — Overview / Qualifications / Documents / Leave), `DepartmentsDesignationsPage` (tabbed CRUD), `LeaveTypesPage` (with preset selector + toggles), `LeaveApplicationsPage` (approve/reject/cancel + status filter).
- Shared `useStaffMeta` hook centralises departments/designations/leaveTypes.
- `SchoolShell` sidebar extended with "Staff" group (4 links).

### Test results
- **150/150 backend pytest** (89 foundation + 2 endpoint + 36 academic + 23 staff). Zero regressions.
- Frontend E2E fully green — every data-testid resolved, flows verified (dept/desig/leave-type creation, employee auto-code, status change, tab navigation, leave-type preset auto-fill).

### Deliberately NOT built (per prompt scope)
- Payroll — deferred to a later prompt.
- Salary structure / components / bank details beyond the free-form `kyc` blob on Employee.

### Prioritized backlog after Prompt 5
- **P0 · Prompt 6 — Attendance**: student (class-teacher / period-wise / biometric) + staff daily register, override audits, monthly summary — consumes Prompt-4 bell schedule + working-days + Prompt-5 employee.attendance_number/biometric_id.
- **P0 · Prompt 7 — Fees**: fee heads/structures, invoicing, collection, refunds, family-scoped billing.
- **P1**: Timetable & proxy engine, Payroll (leverages LeaveBalance), Exams & report cards.

## Implemented (2026-02-13) — Prompt 6: Attendance Engine (Staff + Student)
### Backend
- 7 new models in `app/models/attendance.py`: `AttendanceConfig`, `StaffAttendance`, `StaffAttendanceSession`, `OffCampusException`, `StudentQRToken`, `StudentAttendance`, `StudentAttendanceSession`, `AttendanceCorrection`.
- `app/services/face_verification.py` — **pluggable** provider interface. `NoOpFaceProvider` ships: captures evidence, returns `NOT_VERIFIED`/`PENDING_REVIEW`, **never fabricates `VERIFIED`**. Future providers (AWS Rekognition / fal.ai) can be registered without touching attendance routes.
- Three-layer staff clock flow (`POST /school/attendance/staff/clock`):
  1. GPS accuracy must be ≤ `max_gps_accuracy_m`.
  2. Haversine geofence check vs configurable `geofence_radius_m`. Off-campus requires an **approved** `OffCampusException` that covers today.
  3. Face selfie stored via the existing storage service (filesystem backend behind `DocumentStorage` abstraction) — **storage_key only in Mongo, never base64**. Verifier returns status; manual review in `AttendanceCorrection` upgrades.
- Opaque student QR tokens — `secrets.token_urlsafe(24)`. No PII in payload. Static with revocation + rotation; a revoked card is rejected immediately with 403 `token_revoked`.
- Duplicate-scan debounce (`duplicate_scan_window_seconds`, default 60s) returns 409 `duplicate_scan`.
- Correction workflow preserves `old_status`/`new_status`/`actor`/`approver`/`reason`/`decision_at`/`applied_at`. Approving writes a reference back to the day record's `override_notes` — original value preserved on the correction doc.
- 11 new RBAC permissions (`attendance.*`), wired to teacher/HR/admin roles.
- 11 new DB indexes.
- 20 endpoints under `/api/v1/school/attendance/*`.

### Frontend
- 6 new pages under `pages/school/attendance/*`: StaffClockPage (3-step UI with camera + GPS tiles), StudentScannerPage (manual-entry + planned webcam), ClassAttendanceMarkerPage (bulk teacher mark), AttendanceRegisterPage (daily/5-tile rollup + staff/student tabs), CorrectionsPage (approve/reject/cancel inbox), AttendanceConfigPage (geofence/time/face toggles).
- `SchoolShell` sidebar extended with "Attendance" group (6 links).

### Test results
- **172/172 backend pytest** (89 foundation/CRM/admissions/student + 2 endpoint + 36 academic + 23 staff + 22 attendance). Zero regressions.
- 22 attendance tests cover every architecturally mandated failure case: poor GPS, outside geofence, missing face evidence, invalid/revoked/not-found QR, duplicate scan, cross-tenant isolation, correction preserves history, RBAC teacher cannot approve, audit event emission, token payload has no student id, face provider never fabricates VERIFIED.
- Frontend E2E green — every data-testid resolved across all 6 pages.

### Explicitly NOT built per prompt scope
- Timetable, Proxy Teacher, Fees, Payroll, Parent Portal, mobile apps.
- Commercial face-match provider — pluggable hook only.
- Period-wise attendance — placeholders in session model (`period_no`, `timetable_slot_id`) for Prompt-7 Timetable.


## Implemented (2026-02-14) — Prompt 7: Timetable Engine + Proxy Scheduling
### Backend
- 4 new models in `app/models/timetable.py`: `TimetableSectionMeta` (publish/lock status per section), `TimetableSlot` (one weekday-period cell), `Substitution` (per-date override — snapshots the original slot so later master edits don't rewrite history), `ProxyConfig` (school-wide proxy rules).
- Reuses Prompt-4 academic framework exactly as directed: `BellSchedule` is the authoritative source for periods, `WorkingDayPolicy` gates weekday writes (break periods and weekly-off days are rejected with explicit error codes `period_is_break` / `weekly_off_day` / `non_working_day`). No duplicate teacher identity model — teacher is identified by `teacher_user_id` with the `TeacherAssignment`/`Employee` linkage carried along as `teacher_employee_id`.
- 7 new RBAC permissions: `timetable.view/manage/publish` and `proxy.view/manage/approve/config`. Wired to `_SCHOOL_ADMIN_BASE`, Principal and HR Officer; Teacher/Class-Teacher get read-only `timetable.view` + `proxy.view`.
- 17 new endpoints under `/api/v1/school/timetable/*` and `/api/v1/school/proxy/*`:
  - Slot CRUD + validate (dry-run conflict check) + `bulk-upsert` (atomic per-section grid replace with in-payload duplicate detection).
  - Grid, teacher weekly schedule, section publish/lock, `for-date` daily view with substitution overlay.
  - Proxy config get/put, `absences` (presumed-absent teachers for a date via leave + attendance-after-cutoff), `recommendations` (ranked candidates per affected period), substitution create/approve/reject/cancel.
- **Non-destructive master timetable**: approving a substitution writes a daily override only. The master `TimetableSlot` is untouched.
- Conflict engine detects: teacher double-book, room double-book, section-slot taken. All conflicts return structured `conflicts: [{code, message, slot_id, ...}]` payloads.
- Absence detection honours the admin-configured `cutoff_time`; attendance signal only applies when the cutoff has elapsed (today after cutoff or historical dates). Future dates do not raise false absences.
- Recommendation ranking is transparent: each candidate ships a `rank_score` and a `criteria` list (available, subject_match, same_grade, workload_penalty, max_proxy_reached) so the admin sees exactly why someone was ranked where. Candidates who are busy at that period or already absent are hard-filtered.
- Max-proxy-per-day cap is enforced server-side. Approval remains authoritative — `auto_approve=True` on substitution-create only takes effect when the caller has `proxy.approve`.
- In-app alerts fire for pending + approved substitutions via the existing `alert_service`. No SMS/Email providers wired this prompt.

### Frontend
- 3 new pages under `src/pages/school/timetable/`:
  - `TimetableGridPage` — year/class/section/bell pickers, weekday × period grid, click-to-edit cell dialog with inline conflict display, publish and lock controls.
  - `ProxyDashboardPage` — date + year pickers, "today's absences" list with affected periods, "Find substitute" opens a ranked candidate dialog showing each candidate's rank-score and reason breakdown. Pending substitutions can be approved/rejected; approved can be cancelled.
  - `ProxyConfigPage` — toggles for leave/attendance absence sources, cutoff, auto-run, subject-match requirement, same-grade preference, max-per-day cap and in-app notification recipients.
- Sidebar nav: new **Timetable** group (Master grid, Substitutes, Proxy rules).
- `_shared.js` with `useYearPicker`, `useSectionPicker`, `useDatePicker`, `SUB_STATUS_TONE` and `WEEKDAY_LABELS` to keep each page lean.

### Test results
- **201/201 backend pytest** (172 earlier + 29 new in `tests/test_timetable.py`). Zero regressions.
- 29 timetable tests cover: slot CRUD + the four conflict codes (`timetable_conflict`, `teacher_double_book`, `room_double_book`, `section_slot_taken`), break-period rejection, weekly-off rejection, bulk-upsert duplicate-cell detection, grid + teacher-weekly endpoints, publish + lock lifecycle, proxy config defaults + update, absence detection via approved leave, recommendation ranking (hard-filters busy and absent teachers), substitution lifecycle (create → approve → reject-after-approve-409 → cancel), same-teacher-substitute rejection, cross-tenant isolation, RBAC teacher cannot manage but can view.
- Frontend E2E smoke verified by the testing agent (iteration_15): all three new pages load for a fresh school owner, sidebar links work, proxy dashboard renders the empty state when no absences, and proxy-config inputs persist across reload.

### Explicitly NOT built per prompt scope
- Fees, Payments, Payroll, Exams, Curriculum, Parent Portal, Mobile Apps, Communication providers (SMS/Email/WhatsApp).
- Class/grade-specific multi-bell-schedule (data model supports it via `bell_schedule_id` on each `TimetableSlot` and `TimetableSectionMeta`, but only one school-wide bell is wired in UI).
- Scheduled background auto-detect runner — `auto_run_enabled` + `auto_run_time` fields exist for later wiring (platform-crons prompt).


## Implemented (2026-10-16) — Consolidated Integration Stabilization (Workstreams A–D)
User-approved plan: A → B → C → D, test after each. Choices: public school link AND private per-inquiry link; conversion blocked until fee marked received (no override).

### A — Master timetable
- Root cause of the empty grid: the grid only looked for a bell schedule with `is_default=true`. UMV's only bell ("Weekday") is not default, so no periods were rendered. `_resolve_bell` now tries, in order: the section meta bell, the requested bell, the year default, then the first bell of the year.
- Draft → Validate → Publish: `POST /timetable/sections/validate` returns errors and warnings. Errors: empty timetable, period not in bell, break period, non-working day, teacher/room double-book, teacher invalid or disabled/inactive, subject/room missing. Warnings: no Teacher Assignment for the slot, no teacher, empty cells, weekly-periods mismatch.
- Publish runs validation and returns 409 `validation_failed` with the issues. Each publish increments `version`; republishing with no changes is a no-op. Any edit sets the section back to draft (`has_unpublished_changes`).
- `POST /timetable/sections/bell` changes the section's bell (409 `bell_incompatible` if existing slots don't fit). `GET /timetable/teachers` is the canonical teacher picker (User joined to Employee).

### B — Employee ↔ User ↔ TeacherAssignment
- New `staff_account_routes.py`: `GET /employees/{id}/account` (linked user + name/email suggestions), `POST .../account/link`, `.../account/create`, `.../account/unlink`, and `GET /staff/account-links` (reconciliation view).
- Links are 1:1 (409 `user_already_linked` / `employee_already_linked`). Creating a login with an existing email returns 409 `email_in_use`. Parent/student logins can't be linked. Linking backfills `employee_id` on teacher_assignments and timetable_slots.
- UI: a Login column and reconciliation banner/dialog on the Staff page, a login account panel on Staff detail, Teacher Assignments uses the canonical list with an unlinked-staff banner.

### C — Front Porch CRM end to end
- `services/admission_flow.py`: lead stages move forward only, driven by events (contact activity → CONTACTED, visit → VISIT_SCHEDULED, application → FORM_FILLED/UNDER_REVIEW, approval → FEE_PENDING or APPROVED, reject/withdraw → LOST, conversion → ADMITTED). Application-driven stages can't be set by hand (409 `stage_managed_by_application`); LOST needs a reason.
- Follow-ups: completing one logs an activity and recalculates next_followup_at. New Follow-up queue page (overdue/today/upcoming). Visits show prospect names; completed/no-show/cancelled visits are logged.
- Fee-pending is status tracking only: `POST /applications/{id}/fee-status` (pending|received, a reference is required for received). Conversion returns 409 `fee_pending` until the fee is received; setting CONVERTED through `/status` is blocked. The `require_fee_before_conversion` setting defaults to on.

### D — Applicant-facing form
- `applicant_routes.py`. Staff side: `GET/PUT /school/admissions/form-config` (enabled, intro, classes/years, optional field toggles, custom questions with stable keys, link expiry) and `POST /school/admissions/applicant-links` (creates a DRAFT application from the lead if needed; revokes earlier links).
- Public side: `GET /public/admissions/schools/{slug}/form`, `POST .../apply` (honeypot, rate limit of 10/hour per real client IP using the right-most XFF hop) and the token endpoints `GET/PUT /t/{token}`, `POST /t/{token}/submit`, `POST /t/{token}/documents`.
- Tokens are stored as sha256 only and expire. The link closes once the application is approved, rejected or converted. Files go through `services/storage.py`; verified docs are locked.
- Frontend: `/apply/:slug`, `/apply/t/:token`, `/school/admissions/form`, `/school/admissions/followups`. Staff can view/download documents from the application page.

### Tests
- Backend pytest 269/269 (new: test_stabilization_a_timetable, _b_staff, _ab_edgecases, _cd_admissions, _cd_edgecases, _cd_iter19). Testing agent iterations 17, 18, 19.
- Test tenants created on 2026-10-16 were deleted afterwards; umv-hajipur was untouched.

## Implemented (2026-11-18) — Whole-School Timetable Generation + Daily Proxy Scheduling
User choices: build order generator → versions/exports → daily runs → daily view/alerts; partial results shown with gaps, admin chooses (saved only as a labelled partial draft, never published); approval policy is per school, default approval required, auto-apply only when fully validated; unmarked attendance is flagged for admin confirmation (never auto-proxied); attendance unavailable → Needs review + safe retry; all three export formats.
- Generator (`services/timetable_solver.py`, `api/v1/timetable_gen_routes.py`): OR-Tools CP-SAT, single worker, fixed seed, deterministic time budget → same input, same result (input sha256 fingerprint stored). Hard: one lesson per section cell, no teacher double-book (including other/locked sections), teacher unavailability + max/day, subject max/day, room-type capacity (labs). Soft: spread a subject across days. Demands = TeacherAssignment.weekly_periods. Modes: replace / fill (keep existing cells). Explained deficiencies + static diagnostics. Apply = draft only; partial needs `accept_partial`; stale runs (data changed) are rejected with 409 `stale_run`. Settings at `/school/timetable/generator/settings`.
- Whole-school versions: `POST /school/timetable/school/validate|publish` (immutable `timetable_versions` snapshot, version_no unique, previous superseded; partial drafts block publish), `GET /versions`, `POST /versions/{id}/restore` (copies back to draft). Per tenant/year write lock for apply/restore/publish.
- Exports: `GET /school/timetable/export?format=pdf|xlsx|csv&view=section|teacher&source=current|draft|<version_id>`; every file names the school, academic year, version and status.
- Daily proxy runs (`api/v1/proxy_run_routes.py`): one `proxy_runs` doc per tenant/date (unique), retries update it in place with history. Uses the CURRENT PUBLISHED version. Leave + explicit absent records are confirmed; no record after the local cutoff → needs_confirmation; no attendance at all → `attendance_state=unavailable` → needs_review. Admin confirm absent/present with reason (who/when/why on the run + audit log `proxy.absence.confirm`), manual absence, override substitute (409 if busy), uncovered decisions (free period / merge / cancel), approve (creates approved Substitutions with idempotent `run_key`), reject, retry. Marking a teacher present after apply cancels that run's substitutions and alerts the people involved. Skips weekly off / non-working / holidays.
- Scheduler: `.emergent/crons.yml` `proxy-daily-tick` every 15 min → `POST /api/v1/cron/proxy-tick` (bearer `WEBHOOK_CRON_SECRET`, dedupe on X-Webhook-Id, background work). Runs once per school per local date after max(auto_run_time, cutoff) when `auto_run_enabled`. School timezone is set on Proxy rules (stored on tenant).
- Alerts/outbox: targeted in-app alerts (`alerts.user_id`, `dedupe_key`) for substitute, absent teacher, class teacher, approvers; `GET /school/my-alerts` + bell in the sidebar. `outbox_events` (dedupe per event) for a later SMS/WhatsApp/email module — NOT delivered.
- Daily view: `GET /school/timetable/daily` (published version + approved proxies + period decisions; `mine=true` for teachers).
- School audit log endpoint now supports `?action=` and returns `metadata`.
- Frontend: `/school/timetable/generate`, `/versions`, `/daily-runs`, `/today`, Proxy rules (approval mode, auto-run, timezone), AlertsBell. Admin-only nav links are permission-gated.
- Tests: `tests/test_whole_school_tt_proxy.py` (17) + `_edge.py` (9) + regression timetable suites green; testing agent iteration 20. Test tenants from 2026-11-18 deleted; umv-hajipur untouched.

## Implemented (2026-11-27) — Whole-school day-wise Excel review & re-upload
User choices: edit via dropdown in each cell; alerts to teachers + class teachers whose periods changed (class teacher alerted for any change in their section); blank = unchanged; FREE/UNASSIGNED explicit; stale workbooks rejected; external channels logged only.
- `services/timetable_workbook.py`: build/parse signed review workbook (day sheets: periods × class-sections, per-cell dropdowns from `_options`, teacher colours via conditional formatting, BREAK/— locked, frozen headers; About/Teachers/Lessons(filter) sheets; veryHidden `_meta` (HMAC-signed with key derived from JWT_SECRET), `_codes`, `_options`). Implicit empty cells export as FREE; UNASSIGNED only when explicitly marked.
- `api/v1/timetable_review_routes.py`: `GET /school/timetable/review-workbook` (timetable.manage; source draft|current|<version>), `GET /day-pdf` (timetable.view; colour-coded day matrix, A3 landscape), `POST /review-workbook/upload` (xlsx ≤5 MB, zip-bomb guard, signature/school/year/base checks, stale = draft fingerprint changed or a newer version published; diff + full-school validation; stored in `timetable_imports`, duplicate bytes reuse the preview), `GET imports`, `POST imports/{id}/apply` (confirm + accept_partial, year lock, idempotent, tagged writes for crash-safe re-apply, only changed sections rewritten, other previews superseded).
- Section meta `free_cells`/`unassigned_cells`; versions snapshot them; restore restores them; UNASSIGNED gaps block whole-school publish (`unassigned_gaps`).
- Publish → `_notify_publish`: targeted in-app alerts + `timetable.published.notice` outbox records (in_app delivered; sms/whatsapp/email `not_configured`). Response includes notification summary shown on Publish & versions.
- Audit: timetable.review.export, timetable.import.upload/rejected/apply, timetable.publish.notify.
- Frontend: `/school/timetable/review` (ReviewWorkbookPage + ReviewPreview), Day-wise matrix option in Download panel, publish notification summary. README documents the workflow.
- Tests: `tests/test_tt_review_workbook.py` (12) + `_edge.py` (12) run in-process on a throw-away DB (each file in its own pytest command); regressions 66 passed. Testing agent iteration 21. Test schools from 2026-11-18..27 deleted; umv-hajipur untouched. No migration needed.

## Implemented (2026-11-28) — Half-day (Saturday) cutoff everywhere
- Working-day policy `half_day_last_period: {weekday: last teaching period_no}`; PUT requires it for every half-day and checks it is a teaching period in a bell of the year; GET returns `half_day_setup_missing`. Changing half-days/cutoffs sets all section metas to draft with `needs_review_reason=half_day_policy_changed`.
- `services/half_day.py` shared helpers. Generator free cells exclude after-cutoff periods; diagnostics `half_day_cutoff` per section/day; `stats.available_periods`; missing cutoff gives 409 `half_day_setup_required` (generate and apply); cutoffs are in the problem hash (old runs go stale).
- Master Grid slot create/validate and section/whole-school validation reject `after_half_day_cutoff` / `half_day_not_configured`. Excel review: `CLOSED (HALF DAY)` locked cells, edits there rejected, legacy lesson there shown as removed, half-day signature in meta (stale on change). Exports/day PDF label the short day. `published_slots`, for-date and absences drop after-cutoff slots.
- UI: School calendar cutoff selects, generator setup banner (Generate disabled), Master Grid closed cells, generator preview closed cells, Today half-day note.
- Tests: `tests/test_tt_half_day.py` (10, isolated DB, refuses non-local MONGO_URL). Testing agent iteration 22: 7/7 UI flows passed; its polish notes (bell labels, preview closed cells, select width, day names) were applied afterwards.

## Implemented (2026-12-03) — Prompt 8 Fees & Billing (offline)
User choices: currency per school (locked after first demand); approval only above a school-set limit (empty = always), configurable approver roles, requester can't approve; sibling discount optional, off by default, fully configurable; refunds need a second person and record method/amount/reason/date/original payment; build order heads→demands→payments→corrections→reports, tested per phase.
- Backend: `services/fees.py` (money in minor units, schedules, concession stacking, sibling ranking, late fees, ledger, `year_enrollments` resolves older name-only enrollments, `school_today` uses tenant timezone); routes `fee_setup_routes.py` (settings, heads, structures, assignments, transport, concessions), `fee_billing_routes.py` (repeat-safe generation via unique index, late fees, payments with idempotency keys, allocation/advance, reversal, PDF receipt), `fee_account_routes.py` (student ledger/account, family view + per-child family collection, adjustments/waivers, two-person refunds, dues/collections reports + CSV). New permissions: fees.view/setup/demand.generate/payment.reverse/discount.manage/discount.approve/adjust/refund.approve/report.view (+ existing fees.collect, fees.refund). Accountant gets all except discount.approve; principal can approve but not request refunds.
- Frontend: `/school/fees/{setup,billing,collect,approvals,reports}` with Fees nav gated by permissions; dialogs for all corrections.
- Admission fee_status remains an admission bridge only (shown as a note on the account, never a payment).
- Tests: `tests/test_fees.py` 17 passed (isolated DB). Testing agent iterations 23 (all flows, 1 cancel bug) and 24 (all fixes pass); remaining low items from 24 fixed afterwards (transport end dialog, no-access state, failed pill, hide Reverse on refunded, currency in errors, category required).

## Implemented (2026-12-08) — Prompt 8 follow-up: financial integrity + fee bill
- Preview Mongo is standalone (no transactions), so one code path is used everywhere: `services/fee_posting.py`. Each balance change is a keyed op pushed onto the demand/payment in the same atomic update, with its ledger entry as an outbox. Ledger rows are upserted by unique `(tenant_id, event_key)`. Payments use states posting→recorded (or failing→failed). Allocate/reverse/refund take a durable `pending_op` lock with the stored plan. A receipt number is assigned only by the request holding the finalizer claim, and receipt numbers are unique per school.
- Retry is safe: the same idempotency key finishes an interrupted payment, adjustment, refund request or family batch, and re-running generation or late fees repairs missing ledger entries. `POST /school/fees/recovery/run` and `GET /recovery/status` (fees.setup) finish or roll back anything stuck for 120s or more. If a recovered allocation is blocked, the money is kept as advance (`kept_as_advance`).
- Family collections are stored in `fee_payment_batches`, with per-child status and the batch marked processing, completed, partial or failed. Endpoints: `GET /payment-batches`, `POST /payment-batches/{id}/retry {as_advance}`.
- Legacy enrollments: `year_enrollments` links by name only when exactly one class/section matches. Otherwise it sets `match_issues` (ambiguous year, class unmatched/ambiguous/not in year, section unmatched/ambiguous/missing/not in class, multiple enrollments). Generation skips these with `enrollment_needs_mapping`. `GET/POST /enrollment-mapping` maps them: the enrollment ID is kept, the change is audited, and the student is auto-added to structures already assigned to that class. Issued demands are never changed.
- Demands are internal lines. A new family-facing fee bill is at `GET /students/{sid}/bill.pdf` (optional `up_to_date`, `open_only`). Receipts stay separate.
- UI: Fee setup → Data health tab (recovery and mapping); Collect → Fee bill buttons; family "needing attention" panel with Retry; busy/disabled submit buttons; idempotency keys on refunds and adjustments.
- Tests: `tests/test_fees_integrity.py` 17 passed and `tests/test_fees.py` 17 passed, run as separate commands. Testing agent iterations 25 and 26: frontend 100% after fixes.
- Env note: the local mongod has a 1024 open-files soft limit and can abort when many test DBs pile up. Drop leftover `schoolos_test_*` DBs.

## Implemented (2026-12-08) — Idempotency enforced for adjustments + refund requests
- `AdjustmentIn` / `RefundIn.idempotency_key` are now required (8–80 chars). The 422 message names the key (`core/errors.py`). Uniqueness comes from the existing partial unique indexes `(tenant_id, idempotency_key)` on `fee_adjustments` and `fee_refunds`.
- `_original()` in `fee_account_routes.py` returns the original record on a retry, including after a duplicate-key race. Retrying an approved-but-unapplied adjustment finishes it idempotently. A key reused with different details returns 409 `idempotency_key_reused`. Audit events are only written by the request that created the record.
- Tests: `test_fees_integrity.py` 22 passed (new tests 80–84), and `test_fees.py` 17 passed after adding keys to its requests. UI unchanged (it already sent one key per dialog).

## Implemented (2026-12-08) — Mid-session admission billing
- Enrollment `fee_joining_date` (staff-entered, reason, audited; endpoint `PUT /enrollments/{eid}/joining-date`). Only a date after the year start makes a student mid-session. Late records without one are flagged `joining_date_unconfirmed` and billed normally.
- Settings `mid_session` controls: default policy (full_year by default, next_period, prorate), proration basis (calendar_months or installments), joining month (full by default, days, skip), one-time fees (charge by default, or skip), exceptions_enabled (off by default) and exception_approval (approver by default, or direct). Overrides exist per fee head and per structure item (`mid_session_policy`). Precedence: approved exception > structure item > fee head > school default.
- `services/fee_midsession.py` holds the math. `schedule_periods` now returns the start and end of the span each period covers. `expected_items` applies the policy and stores `mid_session` on new demands.
- Generation now requires a `preview_token` from a dry run with the same filters and calculation signature (409 `preview_required` or `preview_outdated`). The preview returns `mid_session` rows, `review` and `issued_differs`. Issued demands are never recalculated.
- Exceptions live in `fee_mid_session_exceptions`: `/mid-session/exceptions` CRUD plus approve, reject and revoke, using approver roles with a different person, or direct mode.
- UI: Settings mid-session panel; head and structure-item selects; Fee setup → Mid-session tab (joining dates, review list, exceptions); Billing shows a full-width mid-session calculation panel and "Issue previewed demands" is enabled only after a preview.
- Tests: `test_fees_midsession.py` 15 passed. test_fees 17 and test_fees_integrity 22 pass with an auto-preview helper. Testing agent iteration 27: all flows pass; mobile overflow and small UX items fixed afterwards.
- Known limits: transport is not covered (it is billed from the subscription start). A requester cannot reject their own pending exception; they can revoke it.

## Implemented (2026-12-16) — Prompt 9 online payments (Razorpay, per-school merchant account)
- `services/payment_gateway.py`: provider interface + registry (Razorpay only), Fernet/MultiFernet credential encryption (`PAYMENT_CREDENTIALS_KEY`), `PAYMENTS_LIVE_ENABLED` gate. `services/online_payments.py`: orders, status lifecycle (compare-and-set transitions), settle → `fee_posting.post_payment` (one payment `channel=online`, one receipt, one ledger credit, key `gw:{order}`), webhooks (HMAC raw body, unique event id per tenant, retry on failure), gateway refunds, reconciliation, key-rotation fallback.
- Routes `payment_routes.py`: `/school/payments/{status,config,config/account,config/test,config/settings,orders,orders/{id}/check|cancel,reconcile,reconcile/runs,webhook-events}`, public `/public/pay/{token}` (+attempt, return), `POST /payments/webhooks/razorpay/{tenant_id}`, platform `/platform/payment-providers`.
- Refunds of online payments: method `gateway`; approval → provider refund (`gateway_pending`) → ledger posted only on provider `processed` (`approved`); `gateway_failed` posts nothing. Online payments cannot be reversed. `fee_posting.post_refund` shared with offline refunds.
- New permission `payments.configure` (school_owner, school_admin). UI: Settings → Payments (onboarding redirect after registration), Collect → Online payment links panel, public `/pay/:token` with Razorpay Checkout, Platform → Payment providers.
- Tests: `tests/test_payments.py` 12 passed (mocked Razorpay); fees 17, integrity 22, mid-session 15 still pass. Testing agent iteration 28: 10/10 frontend flows.
- Limits: INR only; reconciliation on demand; no parent login (shared link); real sandbox E2E needs the school's own test keys.

## Implemented (2026-12-16) — Prompt 9 hardening
- Atomic per-demand reservations (`payment_demand_locks`, unique tenant+demand) replace the racy active-order check; released on close/expiry/success; stale/orphan takeover rules.
- Webhooks are verified only against the order's (or refunded payment's) own saved account plus same-key-id secret rotations; dedupe index is now (tenant_id, account_id, event_id) (old index dropped at startup).
- Gateway refund results are validated (provider payment id, amount, refund id) before posting or failing; mismatches recorded, audited, reported.
- Provider order created but id unsaved: retry or reconciliation adopts it by receipt (`orders_by_receipt`), never re-creates.
- Reconciliation covers all unresolved records regardless of age, oldest-checked first, 200 per run with `orders_remaining`; closed orders retire after a final check ≥7 days after closing.
- Tests: test_payments 17 passed (5 new); fees 17, integrity 22, mid-session 15 pass. Razorpay sandbox checkout NOT exercised (no school test keys).

## Implemented (2026-12-18) — Prompt 10 Leave + Payroll
- `services/payroll.py` (periods, day classification from approved leave + staff attendance, LWP bases calendar/working/fixed, auto-LWP flag (off by default), late rule, statutory effective-dated rules with eligibility/base/cap/employee+employer %/slabs, formulas) and `api/v1/payroll_routes.py` (`/school/payroll/...` settings+review, pay-groups, components (templates PF/ESI/PT/TDS without rates; edit/delete/create), effective-dated structures, attendance adjustments, runs draft→submitted→approved→finalized, row reviews, supplemental runs, payslips (+ my payslips, PDFs), bank-sheet CSV, payment references, summary report, employees list).
- New permissions payroll.configure/prepare/approve/view/pay/payslip.self; principal approves, HR prepares, accountant pays, staff see own payslips.
- UI: Staff → Payroll (Runs/Salary/Setup/Reports), My payslips.
- Tests: tests/test_payroll.py 10 passed; testing agent iteration 29 ~92% frontend; its medium issues fixed (accountant permission toasts, Setup mobile overflow, admin payslip list, preparer approve hint, structure form reset).
- Limits: monthly periods only; structure in effect at period end (no mid-period split); TDS amount entered (no tax computation); generic CSV bank sheet.

## Backlog
- P1: Scheduled payment reconciliation (cron) and parent portal for online fee payment.
- P1: Platform audit-log `action` filter plus showing the `reason` (from earlier).
- P2: Communications module to deliver `outbox_events` by SMS/WhatsApp/email; email/SMS of applicant links (Prompt 15).
- P2: Separate half-day bell timings (different period times on half-days); teacher consecutive-period limits; drag-to-swap on the generated preview.
- Note: new schools default to UTC until a timezone is set on Proxy rules.
- Note: each school's public form is enabled by default. Disable it in Admissions → Online Form if it isn't wanted yet.

