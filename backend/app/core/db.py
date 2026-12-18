"""MongoDB client shared across the application."""
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.core.config import settings

_client: AsyncIOMotorClient | None = None


def get_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(settings.MONGO_URL)
    return _client


def get_db() -> AsyncIOMotorDatabase:
    return get_client()[settings.DB_NAME]


async def close_client() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None


async def ensure_indexes() -> None:
    db = get_db()
    # Users: unique per email within a tenant scope (platform users have tenant_id=None)
    await db.users.create_index(
        [("email", 1), ("tenant_id", 1)], unique=True, name="uniq_email_per_tenant"
    )
    await db.users.create_index("tenant_id")
    await db.tenants.create_index("slug", unique=True)
    await db.tenants.create_index("school_code", sparse=True)
    await db.tenants.create_index("status")
    await db.audit_logs.create_index([("tenant_id", 1), ("created_at", -1)])
    await db.audit_logs.create_index("actor_id")
    await db.alerts.create_index([("tenant_id", 1), ("acknowledged", 1), ("created_at", -1)])
    await db.alerts.create_index([("tenant_id", 1), ("user_id", 1), ("created_at", -1)])
    await db.alerts.create_index("dedupe_key", unique=True, partialFilterExpression={"dedupe_key": {"$type": "string"}})
    # Timetable generation / versions / daily proxy runs
    await db.timetable_generation_runs.create_index([("tenant_id", 1), ("academic_year_id", 1), ("created_at", -1)])
    await db.timetable_generator_settings.create_index([("tenant_id", 1), ("academic_year_id", 1)], unique=True)
    await db.timetable_versions.create_index([("tenant_id", 1), ("academic_year_id", 1), ("version_no", 1)], unique=True)
    await db.timetable_versions.create_index([("tenant_id", 1), ("academic_year_id", 1), ("is_current", 1)])
    await db.timetable_slots.create_index([("tenant_id", 1), ("academic_year_id", 1), ("section_id", 1), ("weekday", 1), ("period_no", 1)])
    await db.timetable_slots.create_index([("tenant_id", 1), ("academic_year_id", 1), ("weekday", 1), ("period_no", 1), ("teacher_user_id", 1)])
    await db.proxy_runs.create_index([("tenant_id", 1), ("date", 1)], unique=True)
    await db.substitutions.create_index([("tenant_id", 1), ("date", 1), ("section_id", 1), ("period_no", 1)])
    await db.substitutions.create_index([("tenant_id", 1), ("run_key", 1)], unique=True,
                                        partialFilterExpression={"run_key": {"$type": "string"}})
    await db.outbox_events.create_index([("tenant_id", 1), ("dedupe_key", 1)], unique=True)
    await db.outbox_events.create_index([("tenant_id", 1), ("created_at", -1)])
    await db.timetable_imports.create_index([("tenant_id", 1), ("academic_year_id", 1), ("created_at", -1)])
    await db.timetable_imports.create_index([("tenant_id", 1), ("academic_year_id", 1), ("file_sha256", 1), ("status", 1)])
    await db.timetable_slots.create_index([("tenant_id", 1), ("section_id", 1), ("import_id", 1)])
    # Fees & Billing (Prompt 8)
    await db.fee_heads.create_index([("tenant_id", 1), ("code", 1)], unique=True)
    await db.fee_transport_routes.create_index([("tenant_id", 1), ("code", 1)], unique=True)
    await db.fee_structures.create_index([("tenant_id", 1), ("academic_year_id", 1)])
    await db.fee_assignments.create_index([("tenant_id", 1), ("student_id", 1), ("structure_id", 1)], unique=True)
    await db.fee_assignments.create_index([("tenant_id", 1), ("academic_year_id", 1), ("status", 1)])
    await db.fee_transport_subscriptions.create_index([("tenant_id", 1), ("academic_year_id", 1), ("student_id", 1)])
    await db.fee_concessions.create_index([("tenant_id", 1), ("academic_year_id", 1), ("student_id", 1), ("status", 1)])
    await db.fee_demands.create_index([("tenant_id", 1), ("academic_year_id", 1), ("student_id", 1), ("fee_head_id", 1), ("period_key", 1)], unique=True)
    await db.fee_demands.create_index([("tenant_id", 1), ("academic_year_id", 1), ("status", 1), ("due_date", 1)])
    await db.fee_demands.create_index([("tenant_id", 1), ("family_id", 1)])
    await db.fee_payments.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True)
    await db.fee_payments.create_index([("tenant_id", 1), ("academic_year_id", 1), ("payment_date", 1)])
    await db.fee_payments.create_index([("tenant_id", 1), ("student_id", 1)])
    await db.fee_ledger.create_index([("tenant_id", 1), ("student_id", 1), ("academic_year_id", 1), ("entry_date", 1)])
    await db.fee_adjustments.create_index([("tenant_id", 1), ("academic_year_id", 1), ("status", 1)])
    await db.fee_refunds.create_index([("tenant_id", 1), ("payment_id", 1), ("status", 1)])
    await db.fee_settings.create_index("tenant_id", unique=True)
    _str = lambda f: {"partialFilterExpression": {f: {"$type": "string"}}}
    await db.fee_ledger.create_index([("tenant_id", 1), ("event_key", 1)], unique=True, **_str("event_key"))
    await db.fee_payments.create_index([("tenant_id", 1), ("receipt_no", 1)], unique=True, **_str("receipt_no"))
    await db.fee_payments.create_index([("tenant_id", 1), ("status", 1), ("created_at", 1)])
    await db.fee_adjustments.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True, **_str("idempotency_key"))
    await db.fee_refunds.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True, **_str("idempotency_key"))
    await db.fee_payment_batches.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True)
    await db.fee_payment_batches.create_index([("tenant_id", 1), ("academic_year_id", 1), ("status", 1)])
    await db.fee_mid_session_exceptions.create_index([("tenant_id", 1), ("academic_year_id", 1), ("student_id", 1), ("status", 1)])
    await db.fee_generation_previews.create_index([("tenant_id", 1), ("token", 1)], unique=True)
    await db.fee_generation_previews.create_index("created_at", expireAfterSeconds=86400)
    await db.payment_settings.create_index("tenant_id", unique=True)
    await db.payment_accounts.create_index([("tenant_id", 1), ("provider", 1), ("created_at", -1)])
    await db.payment_orders.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True)
    await db.payment_orders.create_index("pay_token", unique=True)
    await db.payment_orders.create_index([("tenant_id", 1), ("provider_order_id", 1)], unique=True, **_str("provider_order_id"))
    await db.payment_orders.create_index([("tenant_id", 1), ("status", 1), ("updated_at", -1)])
    await db.payment_orders.create_index([("tenant_id", 1), ("student_id", 1), ("created_at", -1)])
    await db.payment_webhook_events.create_index([("tenant_id", 1), ("account_id", 1), ("event_id", 1)], unique=True)
    if "tenant_id_1_provider_1_event_id_1" in await db.payment_webhook_events.index_information():
        await db.payment_webhook_events.drop_index("tenant_id_1_provider_1_event_id_1")
    await db.payment_demand_locks.create_index([("tenant_id", 1), ("demand_id", 1)], unique=True)
    await db.payment_demand_locks.create_index([("tenant_id", 1), ("order_id", 1)])
    await db.payment_reconciliation_runs.create_index([("tenant_id", 1), ("created_at", -1)])
    await db.fee_refunds.create_index([("tenant_id", 1), ("provider_refund_id", 1)], unique=True, **_str("provider_refund_id"))
    await db.payment_providers.create_index("code", unique=True)
    await db.payroll_settings.create_index("tenant_id", unique=True)
    await db.pay_groups.create_index([("tenant_id", 1), ("name", 1)], unique=True)
    await db.pay_components.create_index([("tenant_id", 1), ("code", 1)], unique=True)
    await db.salary_structures.create_index([("tenant_id", 1), ("employee_id", 1), ("effective_from", -1)], unique=True)
    await db.payroll_attendance_adjustments.create_index([("tenant_id", 1), ("period_key", 1), ("employee_id", 1)])
    await db.payroll_runs.create_index([("tenant_id", 1), ("idempotency_key", 1)], unique=True)
    await db.payroll_runs.create_index([("tenant_id", 1), ("slot", 1)], unique=True, **_str("slot"))
    await db.payslips.create_index([("tenant_id", 1), ("run_id", 1), ("employee_id", 1)], unique=True)
    await db.payslips.create_index([("tenant_id", 1), ("employee_id", 1), ("period_key", -1)])
    await db.payroll_payments.create_index([("tenant_id", 1), ("run_id", 1), ("employee_id", 1)], unique=True)

    await db.login_attempts.create_index("identifier")
    await db.login_attempts.create_index("last_attempt", expireAfterSeconds=86400)
    await db.password_reset_tokens.create_index(
        "expires_at", expireAfterSeconds=0
    )
    await db.refresh_tokens.create_index("expires_at", expireAfterSeconds=0)
    await db.refresh_tokens.create_index("jti", unique=True)

    # CRM
    await db.crm_leads.create_index([("tenant_id", 1), ("created_at", -1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("stage", 1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("assigned_to", 1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("parent_mobile", 1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("parent_email", 1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("inquiry_number", 1)], unique=True, sparse=True)
    await db.crm_leads.create_index([("tenant_id", 1), ("academic_year", 1)])
    await db.crm_leads.create_index([("tenant_id", 1), ("next_followup_at", 1)])
    await db.crm_activities.create_index([("tenant_id", 1), ("lead_id", 1), ("created_at", -1)])
    await db.followups.create_index([("tenant_id", 1), ("assigned_to", 1), ("due_at", 1)])
    await db.followups.create_index([("tenant_id", 1), ("status", 1), ("due_at", 1)])
    await db.campus_visits.create_index([("tenant_id", 1), ("scheduled_date", 1)])
    await db.campus_visits.create_index([("tenant_id", 1), ("assigned_staff_id", 1), ("scheduled_date", 1)])

    # Admissions
    await db.admission_applications.create_index([("tenant_id", 1), ("created_at", -1)])
    await db.admission_applications.create_index([("tenant_id", 1), ("status", 1)])
    await db.admission_applications.create_index([("tenant_id", 1), ("academic_year", 1)])
    await db.admission_applications.create_index([("tenant_id", 1), ("application_number", 1)], unique=True, sparse=True)
    await db.admission_applications.create_index([("tenant_id", 1), ("lead_id", 1)])
    await db.admission_documents.create_index([("tenant_id", 1), ("application_id", 1), ("type_code", 1)])
    await db.admission_conversions.create_index([("tenant_id", 1), ("application_id", 1)], unique=True)
    await db.admission_settings.create_index("tenant_id", unique=True)
    # Drop legacy Prompt-2 index if it exists (student_number no longer used by canonical Student).
    try:
        await db.students.drop_index("tenant_id_1_student_number_1")
    except Exception:
        pass
    # Only admission_number is authoritative on the canonical Student Master.
    await db.students.create_index(
        [("tenant_id", 1), ("admission_number", 1)],
        unique=True,
        partialFilterExpression={"admission_number": {"$exists": True, "$type": "string"}},
        name="uniq_admission_per_tenant",
    )
    await db.students.create_index([("tenant_id", 1), ("status", 1)])
    await db.students.create_index([("tenant_id", 1), ("academic_year", 1), ("class_name", 1)])
    await db.students.create_index([("tenant_id", 1), ("family_id", 1)])
    await db.students.create_index([("tenant_id", 1), ("application_id", 1)])
    await db.guardians.create_index([("tenant_id", 1), ("mobile_primary", 1)])
    await db.guardians.create_index([("tenant_id", 1), ("email", 1)])
    await db.guardians.create_index([("tenant_id", 1), ("family_id", 1)])
    await db.student_guardians.create_index([("tenant_id", 1), ("student_id", 1)])
    await db.student_guardians.create_index([("tenant_id", 1), ("guardian_id", 1)])
    await db.student_enrollments.create_index([("tenant_id", 1), ("student_id", 1), ("academic_year", 1)])
    await db.student_enrollments.create_index([("tenant_id", 1), ("academic_year", 1), ("class_name", 1)])
    await db.families.create_index([("tenant_id", 1), ("family_name", 1)])
    # Counters — single-doc per tenant/prefix/year, so plain _id is sufficient

    # --- Academic Structure (Prompt 4) ---
    await db.academic_years.create_index([("tenant_id", 1), ("name", 1)], unique=True, name="uniq_academic_year")
    await db.academic_years.create_index([("tenant_id", 1), ("is_current", 1)])
    await db.board_configs.create_index("tenant_id", unique=True)
    await db.academic_classes.create_index([("tenant_id", 1), ("academic_year_id", 1), ("code", 1)], unique=True, name="uniq_class_code")
    await db.academic_classes.create_index([("tenant_id", 1), ("academic_year_id", 1), ("order", 1)])
    await db.academic_sections.create_index(
        [("tenant_id", 1), ("class_id", 1), ("name", 1)],
        unique=True, name="uniq_section_per_class",
    )
    await db.academic_sections.create_index([("tenant_id", 1), ("academic_year_id", 1)])
    await db.subjects.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_subject_code")
    await db.subjects.create_index([("tenant_id", 1), ("name", 1)])
    await db.subject_groups.create_index([("tenant_id", 1), ("academic_year_id", 1), ("class_id", 1)])
    await db.rooms.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_room_code")
    await db.rooms.create_index([("tenant_id", 1), ("room_type", 1)])
    await db.bell_schedules.create_index([("tenant_id", 1), ("academic_year_id", 1), ("name", 1)], unique=True, name="uniq_bell_schedule")
    await db.working_day_policies.create_index([("tenant_id", 1), ("academic_year_id", 1)], unique=True, name="uniq_working_day_policy")
    await db.holidays.create_index([("tenant_id", 1), ("academic_year_id", 1), ("start_date", 1)])
    await db.teacher_assignments.create_index(
        [("tenant_id", 1), ("academic_year_id", 1), ("teacher_user_id", 1),
         ("class_id", 1), ("section_id", 1), ("subject_id", 1)],
        unique=True, name="uniq_teacher_assignment",
    )
    await db.teacher_assignments.create_index([("tenant_id", 1), ("class_id", 1), ("section_id", 1)])
    await db.teacher_assignments.create_index([("tenant_id", 1), ("employee_id", 1)])

    # --- Staff Master + Leave (Prompt 5) ---
    await db.employees.create_index([("tenant_id", 1), ("employee_code", 1)], unique=True, name="uniq_employee_code")
    await db.employees.create_index([("tenant_id", 1), ("status", 1)])
    await db.employees.create_index([("tenant_id", 1), ("department_id", 1)])
    await db.employees.create_index([("tenant_id", 1), ("designation_id", 1)])
    await db.employees.create_index([("tenant_id", 1), ("user_id", 1)], sparse=True)
    await db.employees.create_index([("tenant_id", 1), ("is_teaching_staff", 1)])
    await db.employee_documents.create_index([("tenant_id", 1), ("employee_id", 1)])
    await db.employee_qualifications.create_index([("tenant_id", 1), ("employee_id", 1)])
    await db.staff_departments.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_dept_code")
    await db.staff_designations.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_desig_code")
    await db.leave_types.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_leave_type_code")
    await db.leave_balances.create_index(
        [("tenant_id", 1), ("employee_id", 1), ("leave_type_id", 1), ("year", 1)],
        unique=True, name="uniq_leave_balance",
    )
    await db.leave_applications.create_index([("tenant_id", 1), ("employee_id", 1), ("status", 1)])
    await db.leave_applications.create_index([("tenant_id", 1), ("status", 1), ("created_at", -1)])
    await db.leave_adjustments.create_index([("tenant_id", 1), ("employee_id", 1), ("leave_type_id", 1)])

    # --- Attendance Engine (Prompt 6) ---
    await db.attendance_configs.create_index("tenant_id", unique=True)
    await db.staff_attendance.create_index([("tenant_id", 1), ("employee_id", 1), ("date", 1)], unique=True, name="uniq_staff_day")
    await db.staff_attendance.create_index([("tenant_id", 1), ("date", 1), ("status", 1)])
    await db.staff_attendance_sessions.create_index([("tenant_id", 1), ("employee_id", 1), ("date", 1)])
    await db.staff_attendance_sessions.create_index([("tenant_id", 1), ("date", 1)])
    await db.off_campus_exceptions.create_index([("tenant_id", 1), ("employee_id", 1), ("status", 1)])
    await db.student_qr_tokens.create_index([("tenant_id", 1), ("token", 1)], unique=True, name="uniq_qr_token")
    await db.student_qr_tokens.create_index([("tenant_id", 1), ("student_id", 1), ("status", 1)])
    await db.student_attendance.create_index([("tenant_id", 1), ("student_id", 1), ("date", 1)], unique=True, name="uniq_student_day")
    await db.student_attendance.create_index([("tenant_id", 1), ("date", 1), ("class_id", 1), ("section_id", 1)])
    await db.student_attendance_sessions.create_index([("tenant_id", 1), ("student_id", 1), ("date", 1)])
    await db.student_attendance_sessions.create_index([("tenant_id", 1), ("date", 1)])
    await db.attendance_corrections.create_index([("tenant_id", 1), ("status", 1), ("created_at", -1)])
    await db.attendance_corrections.create_index([("tenant_id", 1), ("subject_kind", 1), ("subject_id", 1)])
