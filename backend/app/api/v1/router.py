"""Aggregate v1 routers."""
from fastapi import APIRouter

from app.api.v1 import (
    academic_routes, admission_routes, applicant_routes, attendance_routes, auth_routes,
    crm_routes, fee_account_routes, fee_billing_routes, fee_integrity_routes, fee_midsession_routes, fee_setup_routes, meta_routes, payment_routes, payroll_routes, platform_routes, proxy_run_routes, school_routes, staff_account_routes,
    staff_routes, student_routes, timetable_gen_routes, timetable_review_routes, timetable_routes,
)

api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(meta_routes.router)
api_v1.include_router(auth_routes.router)
api_v1.include_router(platform_routes.router)
api_v1.include_router(school_routes.router)
api_v1.include_router(crm_routes.router)
api_v1.include_router(admission_routes.router)
api_v1.include_router(applicant_routes.staff_router)
api_v1.include_router(applicant_routes.public_router)
api_v1.include_router(student_routes.router)
api_v1.include_router(academic_routes.router)
api_v1.include_router(staff_account_routes.router)
api_v1.include_router(staff_routes.router)
api_v1.include_router(attendance_routes.router)
api_v1.include_router(timetable_routes.router)
api_v1.include_router(timetable_gen_routes.router)
api_v1.include_router(timetable_review_routes.router)
api_v1.include_router(proxy_run_routes.router)
api_v1.include_router(proxy_run_routes.cron_router)
api_v1.include_router(fee_setup_routes.router)
api_v1.include_router(fee_billing_routes.router)
api_v1.include_router(fee_account_routes.router)
api_v1.include_router(fee_integrity_routes.router)
api_v1.include_router(fee_midsession_routes.router)
api_v1.include_router(payment_routes.router)
api_v1.include_router(payment_routes.public_router)
api_v1.include_router(payment_routes.webhook_router)
api_v1.include_router(payment_routes.platform_router)
api_v1.include_router(payroll_routes.router)
