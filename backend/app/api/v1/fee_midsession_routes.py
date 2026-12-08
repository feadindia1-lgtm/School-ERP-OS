"""Mid-session admissions: staff-entered joining dates, review list, and student-level billing exceptions."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.v1.fee_setup_routes import MID_POLICY
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_FEES_DISCOUNT_APPROVE, P_FEES_SETUP, P_FEES_VIEW
from app.services import fee_midsession as M
from app.services import fees as F
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/fees", tags=["fees"])


async def _year(db, tid, yid):
    y = await db.academic_years.find_one({"_id": F.oid(yid), "tenant_id": tid})
    if not y:
        F.err(404, "not_found", "Academic year not found")
    return y


def _name(s: dict) -> str:
    return " ".join(x for x in [s.get("first_name"), s.get("last_name")] if x)


@router.get("/mid-session/students")
async def mid_session_students(academic_year_id: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    """Enrollments with a joining date after the year start, plus ones flagged for review (no joining date, late record)."""
    db, tid = get_db(), user["tenant_id"]
    year = await _year(db, tid, academic_year_id)
    enrolls = await F.year_enrollments(db, tid, academic_year_id)
    studs = {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "_id": {"$in": [F.oid(x) for x in enrolls]}}).to_list(50000)}
    rows = []
    for sid, e in enrolls.items():
        eff, review = M.effective_date(e, year), M.needs_review(e, year)
        if not (eff or review or e.get("fee_joining_date")):
            continue
        s = studs.get(sid, {})
        rows.append({"student_id": sid, "enrollment_id": str(e["_id"]), "student_name": _name(s), "admission_number": s.get("admission_number"),
                     "class_name": e.get("class_name"), "section": e.get("section"), "fee_joining_date": e.get("fee_joining_date"),
                     "recorded_start": str(e.get("start_date") or "")[:10] or None, "mid_session": bool(eff),
                     "status": "mid_session" if eff else ("needs_joining_date" if review else "regular"),
                     "set_by_name": e.get("fee_joining_date_set_by_name"), "set_at": e.get("fee_joining_date_set_at")})
    rows.sort(key=lambda r: (r["status"] != "needs_joining_date", r["student_name"]))
    return {"rows": rows, "year_start": year["start_date"], "year_end": year["end_date"], "settings": (await F.get_settings(db, tid))["mid_session"]}


class JoiningDateIn(BaseModel):
    academic_year_id: str
    joining_date: str | None = None
    reason: str = Field(min_length=5, max_length=300)


@router.put("/enrollments/{eid}/joining-date")
async def set_joining_date(eid: str, payload: JoiningDateIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    year = await _year(db, tid, payload.academic_year_id)
    e = await db.student_enrollments.find_one({"_id": F.oid(eid), "tenant_id": tid})
    if not e:
        F.err(404, "not_found", "Enrollment not found")
    if e.get("academic_year_id") not in (None, payload.academic_year_id) or (not e.get("academic_year_id") and e.get("academic_year") != year["name"]):
        F.err(422, "wrong_year", "This enrollment does not belong to the selected academic year")
    new = None
    if payload.joining_date:
        d = F.parse_date(payload.joining_date)
        if not (F.parse_date(year["start_date"]) <= d <= F.parse_date(year["end_date"])):
            F.err(422, "outside_year", f"The joining date must be within the academic year ({year['start_date']} to {year['end_date']})")
        new = d.isoformat()
    old = e.get("fee_joining_date")
    await db.student_enrollments.update_one({"_id": e["_id"]}, {"$set": {
        "fee_joining_date": new, "fee_joining_date_reason": payload.reason, "fee_joining_date_set_by": user["id"],
        "fee_joining_date_set_by_name": user.get("full_name"), "fee_joining_date_set_at": F.now()}})
    await log_event(action="fees.enrollment.joining_date", resource="student_enrollment", resource_id=eid, tenant_id=tid, actor=user, request=request,
                    old_value={"fee_joining_date": old}, new_value={"fee_joining_date": new}, metadata={"student_id": e["student_id"], "reason": payload.reason})
    return {"enrollment_id": eid, "fee_joining_date": new, "mid_session": bool(new and new > year["start_date"]),
            "note": "Applies to demands issued from now on. Already-issued demands are unchanged; correct them with an adjustment or waiver."}


# ---------------- student-level exceptions ----------------
class ExceptionIn(BaseModel):
    student_id: str
    academic_year_id: str
    fee_head_id: str | None = None
    policy: str = Field(pattern=MID_POLICY)
    reason: str = Field(min_length=5, max_length=500)


@router.get("/mid-session/exceptions")
async def list_exceptions(academic_year_id: str, status: str | None = None, user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id, **({"status": status} if status else {})}
    return [F.out(x) for x in await get_db().fee_mid_session_exceptions.find(q).sort("created_at", -1).to_list(2000)]


@router.post("/mid-session/exceptions", status_code=201)
async def create_exception(payload: ExceptionIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    st = await F.get_settings(db, tid)
    cfg = st["mid_session"]
    if not cfg["exceptions_enabled"]:
        F.err(409, "exceptions_disabled", "Student-level mid-session exceptions are turned off in Fee settings")
    await _year(db, tid, payload.academic_year_id)
    s = await db.students.find_one({"_id": F.oid(payload.student_id), "tenant_id": tid})
    if not s:
        F.err(404, "not_found", "Student not found")
    head = None
    if payload.fee_head_id:
        head = await db.fee_heads.find_one({"_id": F.oid(payload.fee_head_id), "tenant_id": tid})
        if not head:
            F.err(404, "not_found", "Fee head not found")
    key = {"tenant_id": tid, "student_id": payload.student_id, "academic_year_id": payload.academic_year_id, "fee_head_id": payload.fee_head_id}
    if await db.fee_mid_session_exceptions.find_one({**key, "status": {"$in": ["pending", "approved"]}}):
        F.err(409, "exception_exists", "This student already has an active or pending exception for this fee head. Revoke it first.")
    direct = cfg["exception_approval"] == "direct"
    doc = {**payload.model_dump(), "tenant_id": tid, "student_name": _name(s), "admission_number": s.get("admission_number"),
           "fee_head_name": head["name"] if head else None, "status": "approved" if direct else "pending", "approval_mode": cfg["exception_approval"],
           "requested_by": user["id"], "requested_by_name": user.get("full_name"), "created_at": F.now()}
    if direct:
        doc.update({"approved_by": user["id"], "approved_by_name": user.get("full_name"), "approved_at": F.now()})
    doc["_id"] = (await db.fee_mid_session_exceptions.insert_one(doc)).inserted_id
    await log_event(action="fees.mid_session_exception.create", resource="fee_mid_session_exception", resource_id=str(doc["_id"]), tenant_id=tid,
                    actor=user, request=request, new_value={k: doc[k] for k in ("student_id", "fee_head_id", "policy", "reason", "status", "approval_mode")})
    return F.out(doc)


class DecideIn(BaseModel):
    note: str | None = Field(None, max_length=300)


@router.post("/mid-session/exceptions/{xid}/{action}")
async def decide_exception(xid: str, action: str, payload: DecideIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    if action not in ("approve", "reject", "revoke"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    x = await db.fee_mid_session_exceptions.find_one({"_id": F.oid(xid), "tenant_id": tid})
    if not x:
        F.err(404, "not_found", "Exception not found")
    st = await F.get_settings(db, tid)
    want = "pending" if action != "revoke" else {"$in": ["pending", "approved"]}
    if action != "revoke":
        from app.core.permissions import permissions_for
        if P_FEES_DISCOUNT_APPROVE not in permissions_for(user.get("role")):
            F.err(403, "forbidden", "Missing permission to approve exceptions")
        F.assert_approver(st, user, x.get("requested_by"), "mid-session exception")
    new = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}[action]
    res = await db.fee_mid_session_exceptions.update_one({"_id": x["_id"], "status": want}, {"$set": {
        "status": new, f"{new}_by": user["id"], f"{new}_by_name": user.get("full_name"), f"{new}_at": F.now(), "decision_note": payload.note}})
    if not res.modified_count:
        F.err(409, "invalid_state", f"This exception cannot be {action}d in its current state ({x['status']})")
    await log_event(action=f"fees.mid_session_exception.{action}", resource="fee_mid_session_exception", resource_id=xid, tenant_id=tid, actor=user,
                    request=request, old_value={"status": x["status"]}, new_value={"status": new, "note": payload.note})
    return F.out(await db.fee_mid_session_exceptions.find_one({"_id": x["_id"]}))
