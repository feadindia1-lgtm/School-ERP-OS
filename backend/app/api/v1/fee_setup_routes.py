"""Fees setup (Prompt 8, phase 1): settings, fee heads, structures, assignments, transport, concessions."""
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import (
    P_FEES_DISCOUNT_APPROVE, P_FEES_DISCOUNT_MANAGE, P_FEES_SETUP, P_FEES_VIEW,
)
from app.services import fee_posting as P
from app.services import fees as F
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/fees", tags=["fees"])


MID_POLICY = "^(full_year|next_period|prorate)$"


class LateFeeRule(BaseModel):
    enabled: bool = False
    type: str = Field("flat", pattern="^(flat|percent|per_day)$")
    value: float = Field(0, ge=0)
    grace_days: int = Field(0, ge=0, le=365)
    cap: int | None = Field(None, ge=0)


class SiblingRule(BaseModel):
    enabled: bool = False
    family_basis: str = Field("family_id", pattern="^(family_id|fee_guardian)$")
    require_active: bool = True
    same_academic_year: bool = True
    order: str = Field("eldest_first", pattern="^(eldest_first|youngest_first)$")
    eligible_from_rank: int = Field(2, ge=2, le=10)
    type: str = Field("percent", pattern="^(percent|flat)$")
    value: float = Field(0, ge=0)
    fee_head_ids: list[str] = Field(default_factory=list)
    stackable: bool = False


class MidSessionRule(BaseModel):
    default_policy: str = Field("full_year", pattern=MID_POLICY)
    proration_basis: str = Field("calendar_months", pattern="^(calendar_months|installments)$")
    joining_month: str = Field("full", pattern="^(full|days|skip)$")
    one_time: str = Field("charge", pattern="^(charge|skip)$")
    exceptions_enabled: bool = False
    exception_approval: str = Field("approver", pattern="^(approver|direct)$")


class SettingsIn(BaseModel):
    currency: str | None = None
    approval_threshold: int | None = Field(None, ge=0)
    approver_roles: list[str] = Field(default_factory=lambda: list(F.DEFAULT_APPROVER_ROLES))
    receipt_prefix: str = Field("RCPT", pattern="^[A-Z0-9]{2,8}$")
    default_late_fee: LateFeeRule | None = None
    sibling: SiblingRule = Field(default_factory=SiblingRule)
    mid_session: MidSessionRule | None = None


def _validate_rule(r: LateFeeRule | SiblingRule | None):
    if r is not None and getattr(r, "type", None) == "percent" and r.value > 100:
        F.err(422, "invalid_percent", "A percentage cannot be above 100")


@router.get("/settings")
async def get_settings(user: dict = Depends(require_permission(P_FEES_VIEW))):
    return {**await F.get_settings(get_db(), user["tenant_id"]), "currencies": F.CURRENCIES, "methods": F.METHODS,
            "refund_methods": F.REFUND_METHODS, "frequencies": F.FREQUENCIES}


@router.put("/settings")
async def put_settings(payload: SettingsIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    old = await F.get_settings(db, tid)
    cur = (payload.currency or "").upper() or None
    if cur and cur not in F.CURRENCIES:
        F.err(422, "invalid_currency", f"Unsupported currency {cur}")
    if old["currency_locked"] and cur != old["currency"]:
        F.err(409, "currency_locked", f"Currency is locked to {old['currency']} because demands have already been issued")
    from app.core.permissions import ALL_ROLES as ROLES, P_FEES_DISCOUNT_APPROVE as APPROVE, permissions_for
    bad = [r for r in payload.approver_roles if r not in ROLES or APPROVE not in permissions_for(r) or r == "platform_superadmin"]
    if bad or not payload.approver_roles:
        F.err(422, "invalid_roles", f"These roles cannot approve discounts: {', '.join(bad) or 'none chosen'}")
    _validate_rule(payload.default_late_fee); _validate_rule(payload.sibling)
    doc = {"currency": cur, "approval_threshold": payload.approval_threshold, "approver_roles": payload.approver_roles,
           "receipt_prefix": payload.receipt_prefix, "default_late_fee": payload.default_late_fee.model_dump() if payload.default_late_fee else None,
           "sibling": payload.sibling.model_dump(), "updated_at": F.now(), "updated_by": user["id"],
           "mid_session": payload.mid_session.model_dump() if payload.mid_session else old["mid_session"]}
    await db.fee_settings.update_one({"tenant_id": tid}, {"$set": doc, "$setOnInsert": {"tenant_id": tid, "currency_locked": False}}, upsert=True)
    await log_event(action="fees.settings.update", resource="fee_settings", resource_id=tid, tenant_id=tid, actor=user, request=request,
                    old_value={k: old.get(k) for k in doc if k != "updated_at"}, new_value={k: v for k, v in doc.items() if k != "updated_at"})
    return await get_settings(user)


# ---------------- fee heads ----------------
class FeeHeadIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: str = Field(pattern="^[A-Za-z0-9_-]{1,16}$")
    category: str = Field(min_length=1, max_length=40)
    description: str | None = None
    applicable_class_ids: list[str] = Field(default_factory=list)
    applicable_student_ids: list[str] = Field(default_factory=list)
    frequency: str = "monthly"
    due_day: int = Field(10, ge=1, le=28)
    custom_schedule: list[dict] = Field(default_factory=list)
    service_type: str | None = Field(None, pattern="^(transport|hostel|meals|other)$")
    late_fee: LateFeeRule | None = None
    mid_session_policy: str | None = Field(None, pattern=MID_POLICY)


async def _check_head(db, tid, p: FeeHeadIn, exclude=None):
    if p.frequency not in F.FREQUENCIES:
        F.err(422, "invalid_frequency", f"Frequency must be one of {', '.join(F.FREQUENCIES)}")
    if p.frequency == "custom":
        F.schedule_periods("custom", "2000-01-01", "2100-12-31", custom=p.custom_schedule)
    _validate_rule(p.late_fee)
    q = {"tenant_id": tid, "code": p.code.upper()}
    if exclude:
        q["_id"] = {"$ne": exclude}
    if await db.fee_heads.find_one(q):
        F.err(409, "duplicate_code", f"A fee head with code {p.code.upper()} already exists")
    for cid in p.applicable_class_ids:
        if not await db.academic_classes.find_one({"_id": F.oid(cid), "tenant_id": tid}):
            F.err(422, "invalid_class", "Unknown class in applicable classes")
    for sid in p.applicable_student_ids:
        if not await db.students.find_one({"_id": F.oid(sid), "tenant_id": tid}):
            F.err(422, "invalid_student", "Unknown student in applicable students")


def _head_doc(p: FeeHeadIn) -> dict:
    d = p.model_dump()
    d["code"], d["category"] = p.code.upper(), p.category.strip().lower()
    d["late_fee"] = p.late_fee.model_dump() if p.late_fee else None
    return d


@router.get("/heads")
async def list_heads(include_inactive: bool = True, user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"]}
    if not include_inactive:
        q["is_active"] = True
    docs = await get_db().fee_heads.find(q).sort([("is_active", -1), ("category", 1), ("name", 1)]).to_list(2000)
    return [F.out(d) for d in docs]


@router.post("/heads", status_code=201)
async def create_head(payload: FeeHeadIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    await _check_head(db, tid, payload)
    doc = {**_head_doc(payload), "tenant_id": tid, "is_active": True, "created_at": F.now(), "created_by": user["id"]}
    doc["_id"] = (await db.fee_heads.insert_one(doc)).inserted_id
    await log_event(action="fees.head.create", resource="fee_head", resource_id=str(doc["_id"]), tenant_id=tid, actor=user,
                    request=request, new_value=_head_doc(payload))
    return F.out(doc)


async def _head(db, tid, hid):
    h = await db.fee_heads.find_one({"_id": F.oid(hid), "tenant_id": tid})
    if not h:
        F.err(404, "not_found", "Fee head not found")
    return h


@router.put("/heads/{hid}")
async def update_head(hid: str, payload: FeeHeadIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    old = await _head(db, tid, hid)
    await _check_head(db, tid, payload, exclude=old["_id"])
    used = await db.fee_demands.count_documents({"tenant_id": tid, "fee_head_id": hid}, limit=1)
    if used and payload.code.upper() != old["code"]:
        F.err(409, "head_in_use", "The code of a fee head with issued demands cannot change")
    new = _head_doc(payload)
    await db.fee_heads.update_one({"_id": old["_id"]}, {"$set": {**new, "updated_at": F.now()}})
    await log_event(action="fees.head.update", resource="fee_head", resource_id=hid, tenant_id=tid, actor=user, request=request,
                    old_value={k: old.get(k) for k in new}, new_value=new,
                    metadata={"note": "Issued demands keep their original amounts; changes apply to future generation"})
    return F.out(await db.fee_heads.find_one({"_id": old["_id"]}))


@router.post("/heads/{hid}/{action}")
async def toggle_head(hid: str, action: str, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    if action not in ("activate", "deactivate"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    h = await _head(db, tid, hid)
    await db.fee_heads.update_one({"_id": h["_id"]}, {"$set": {"is_active": action == "activate", "updated_at": F.now()}})
    await log_event(action=f"fees.head.{action}", resource="fee_head", resource_id=hid, tenant_id=tid, actor=user, request=request,
                    old_value={"is_active": h.get("is_active", True)}, new_value={"is_active": action == "activate"})
    return F.out(await db.fee_heads.find_one({"_id": h["_id"]}))


@router.delete("/heads/{hid}")
async def delete_head(hid: str, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    h = await _head(db, tid, hid)
    uses = {"demands": await db.fee_demands.count_documents({"tenant_id": tid, "fee_head_id": hid}),
            "ledger": await db.fee_ledger.count_documents({"tenant_id": tid, "fee_head_id": hid}),
            "structures": await db.fee_structures.count_documents({"tenant_id": tid, "items.fee_head_id": hid}),
            "transport": await db.fee_transport_routes.count_documents({"tenant_id": tid, "fee_head_id": hid})}
    if any(uses.values()):
        F.err(409, "head_in_use", "This fee head is used in demands, transactions, structures or transport routes. Deactivate it instead.", uses=uses)
    await db.fee_heads.delete_one({"_id": h["_id"]})
    await log_event(action="fees.head.delete", resource="fee_head", resource_id=hid, tenant_id=tid, actor=user, request=request,
                    old_value={"code": h["code"], "name": h["name"]})
    return {"ok": True}


# ---------------- structures ----------------
class StructureItem(BaseModel):
    fee_head_id: str
    amount: int = Field(ge=0)
    frequency: str | None = None
    due_day: int | None = Field(None, ge=1, le=28)
    custom_schedule: list[dict] = Field(default_factory=list)
    mid_session_policy: str | None = Field(None, pattern=MID_POLICY)


class StructureIn(BaseModel):
    academic_year_id: str
    name: str = Field(min_length=1, max_length=80)
    class_ids: list[str] = Field(default_factory=list)
    items: list[StructureItem] = Field(min_length=1)
    notes: str | None = None


async def _year(db, tid, yid):
    y = await db.academic_years.find_one({"_id": F.oid(yid), "tenant_id": tid})
    if not y:
        F.err(404, "not_found", "Academic year not found")
    return y


async def _check_structure(db, tid, p: StructureIn) -> dict:
    y = await _year(db, tid, p.academic_year_id)
    seen = set()
    for it in p.items:
        h = await db.fee_heads.find_one({"_id": F.oid(it.fee_head_id), "tenant_id": tid})
        if not h:
            F.err(422, "invalid_fee_head", "Unknown fee head in structure")
        if it.fee_head_id in seen:
            F.err(422, "duplicate_item", f"{h['name']} is listed twice")
        seen.add(it.fee_head_id)
        F.schedule_periods(it.frequency or h["frequency"], y["start_date"], y["end_date"], it.due_day or h.get("due_day") or 10,
                           it.custom_schedule or h.get("custom_schedule"))
    for cid in p.class_ids:
        if not await db.academic_classes.find_one({"_id": F.oid(cid), "tenant_id": tid, "academic_year_id": p.academic_year_id}):
            F.err(422, "invalid_class", "Class does not belong to this academic year")
    return y


@router.get("/structures")
async def list_structures(academic_year_id: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    docs = await db.fee_structures.find({"tenant_id": tid, "academic_year_id": academic_year_id}).sort("name", 1).to_list(500)
    out = []
    for d in docs:
        o = F.out(d)
        o["assigned_students"] = await db.fee_assignments.count_documents({"tenant_id": tid, "structure_id": o["id"], "status": "active"})
        out.append(o)
    return out


@router.post("/structures", status_code=201)
async def create_structure(payload: StructureIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    await _check_structure(db, tid, payload)
    doc = {**payload.model_dump(), "tenant_id": tid, "status": "active", "created_at": F.now(), "created_by": user["id"]}
    doc["_id"] = (await db.fee_structures.insert_one(doc)).inserted_id
    await log_event(action="fees.structure.create", resource="fee_structure", resource_id=str(doc["_id"]), tenant_id=tid,
                    actor=user, request=request, new_value=payload.model_dump())
    return F.out(doc)


async def _structure(db, tid, sid):
    doc = await db.fee_structures.find_one({"_id": F.oid(sid), "tenant_id": tid})
    if not doc:
        F.err(404, "not_found", "Fee structure not found")
    return doc


@router.put("/structures/{sid}")
async def update_structure(sid: str, payload: StructureIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    old = await _structure(db, tid, sid)
    if payload.academic_year_id != old["academic_year_id"]:
        F.err(422, "year_change", "A structure cannot move to another academic year")
    if await db.fee_demands.count_documents({"tenant_id": tid, "source_id": sid}, limit=1):
        F.err(409, "structure_in_use", "Demands were already issued from this structure. Archive it and create a new one; issued demands stay unchanged.")
    await _check_structure(db, tid, payload)
    await db.fee_structures.update_one({"_id": old["_id"]}, {"$set": {**payload.model_dump(), "updated_at": F.now()}})
    await log_event(action="fees.structure.update", resource="fee_structure", resource_id=sid, tenant_id=tid, actor=user,
                    request=request, old_value={"items": old["items"], "name": old["name"]}, new_value=payload.model_dump())
    return F.out(await db.fee_structures.find_one({"_id": old["_id"]}))


@router.post("/structures/{sid}/status/{action}")
async def structure_status(sid: str, action: str, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    if action not in ("archive", "activate"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    s = await _structure(db, tid, sid)
    status = "archived" if action == "archive" else "active"
    await db.fee_structures.update_one({"_id": s["_id"]}, {"$set": {"status": status, "updated_at": F.now()}})
    await log_event(action=f"fees.structure.{action}", resource="fee_structure", resource_id=sid, tenant_id=tid, actor=user,
                    request=request, old_value={"status": s["status"]}, new_value={"status": status})
    return F.out(await db.fee_structures.find_one({"_id": s["_id"]}))


@router.get("/structures/{sid}/preview")
async def preview_structure(sid: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    s = await _structure(db, tid, sid)
    y = await _year(db, tid, s["academic_year_id"])
    rows, total = [], 0
    for it in s["items"]:
        h = await db.fee_heads.find_one({"_id": F.oid(it["fee_head_id"]), "tenant_id": tid}) or {}
        ps = F.schedule_periods(it.get("frequency") or h.get("frequency", "annual"), y["start_date"], y["end_date"],
                                it.get("due_day") or h.get("due_day") or 10, it.get("custom_schedule") or h.get("custom_schedule"))
        for p in ps:
            p["amount"] = int(p.get("amount", it["amount"]))
        total += sum(p["amount"] for p in ps)
        rows.append({"fee_head_id": it["fee_head_id"], "fee_head": h.get("name"), "periods": ps, "annual_total": sum(p["amount"] for p in ps)})
    return {"structure": F.out(s), "items": rows, "annual_total": total}


class AssignIn(BaseModel):
    class_ids: list[str] = Field(default_factory=list)
    section_ids: list[str] = Field(default_factory=list)
    student_ids: list[str] = Field(default_factory=list)


@router.post("/structures/{sid}/assign")
async def assign_structure(sid: str, payload: AssignIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    s = await _structure(db, tid, sid)
    if s["status"] != "active":
        F.err(409, "structure_archived", "Archived structures cannot be assigned")
    if not (payload.class_ids or payload.section_ids or payload.student_ids):
        F.err(422, "nothing_selected", "Choose classes, sections or students")
    want_c, want_s, want_st = set(payload.class_ids), set(payload.section_ids), set(payload.student_ids)
    enrolls = [e for e in (await F.year_enrollments(db, tid, s["academic_year_id"])).values()
               if e.get("class_id") in want_c or e.get("section_id") in want_s or e["student_id"] in want_st]
    created, existing, skipped = 0, 0, []
    for e in enrolls:
        if s.get("class_ids") and e.get("class_id") not in s["class_ids"]:
            skipped.append({"student_id": e["student_id"], "reason": "class_not_in_structure"}); continue
        res = await db.fee_assignments.update_one(
            {"tenant_id": tid, "student_id": e["student_id"], "structure_id": sid},
            {"$setOnInsert": {"tenant_id": tid, "student_id": e["student_id"], "structure_id": sid, "enrollment_id": str(e["_id"]),
                              "academic_year_id": s["academic_year_id"], "class_id": e.get("class_id"), "section_id": e.get("section_id"),
                              "status": "active", "created_at": F.now(), "created_by": user["id"]}}, upsert=True)
        if res.upserted_id:
            created += 1
        else:
            existing += 1
    missing = set(payload.student_ids) - {e["student_id"] for e in enrolls}
    skipped += [{"student_id": m, "reason": "no_active_enrollment_this_year"} for m in missing]
    await log_event(action="fees.structure.assign", resource="fee_structure", resource_id=sid, tenant_id=tid, actor=user,
                    request=request, new_value=payload.model_dump(), metadata={"created": created, "existing": existing, "skipped": len(skipped)})
    return {"created": created, "already_assigned": existing, "skipped": skipped}


@router.get("/assignments")
async def list_assignments(academic_year_id: str, structure_id: str | None = None, student_id: str | None = None,
                           user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if structure_id: q["structure_id"] = structure_id
    if student_id: q["student_id"] = student_id
    return [F.out(a) for a in await get_db().fee_assignments.find(q).to_list(20000)]


@router.post("/assignments/{aid}/end")
async def end_assignment(aid: str, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    a = await db.fee_assignments.find_one({"_id": F.oid(aid), "tenant_id": tid})
    if not a:
        F.err(404, "not_found", "Assignment not found")
    await db.fee_assignments.update_one({"_id": a["_id"]}, {"$set": {"status": "ended", "ended_at": F.now(), "ended_by": user["id"]}})
    await log_event(action="fees.assignment.end", resource="fee_assignment", resource_id=aid, tenant_id=tid, actor=user, request=request,
                    metadata={"note": "Issued demands are kept; no further demands will be generated"})
    return {"ok": True}


# ---------------- transport ----------------
class StopIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount: int = Field(ge=0)


class RouteIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: str = Field(pattern="^[A-Za-z0-9_-]{1,16}$")
    fee_head_id: str
    stops: list[StopIn] = Field(min_length=1)
    vehicle: str | None = None
    is_active: bool = True


async def _check_route(db, tid, p: RouteIn, exclude=None):
    h = await db.fee_heads.find_one({"_id": F.oid(p.fee_head_id), "tenant_id": tid})
    if not h or h.get("service_type") != "transport":
        F.err(422, "invalid_fee_head", "Pick a fee head whose service type is Transport")
    if len({s.name for s in p.stops}) != len(p.stops):
        F.err(422, "duplicate_stop", "Stop names must be unique on a route")
    q = {"tenant_id": tid, "code": p.code.upper()}
    if exclude: q["_id"] = {"$ne": exclude}
    if await db.fee_transport_routes.find_one(q):
        F.err(409, "duplicate_code", "A route with this code already exists")


@router.get("/transport/routes")
async def list_routes(user: dict = Depends(require_permission(P_FEES_VIEW))):
    return [F.out(r) for r in await get_db().fee_transport_routes.find({"tenant_id": user["tenant_id"]}).sort("name", 1).to_list(500)]


@router.post("/transport/routes", status_code=201)
async def create_route(payload: RouteIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    await _check_route(db, tid, payload)
    doc = {**payload.model_dump(), "code": payload.code.upper(), "tenant_id": tid, "created_at": F.now(), "created_by": user["id"]}
    doc["_id"] = (await db.fee_transport_routes.insert_one(doc)).inserted_id
    await log_event(action="fees.transport.route.create", resource="fee_transport_route", resource_id=str(doc["_id"]),
                    tenant_id=tid, actor=user, request=request, new_value=payload.model_dump())
    return F.out(doc)


@router.put("/transport/routes/{rid}")
async def update_route(rid: str, payload: RouteIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    old = await db.fee_transport_routes.find_one({"_id": F.oid(rid), "tenant_id": tid})
    if not old:
        F.err(404, "not_found", "Route not found")
    await _check_route(db, tid, payload, exclude=old["_id"])
    await db.fee_transport_routes.update_one({"_id": old["_id"]}, {"$set": {**payload.model_dump(), "code": payload.code.upper(), "updated_at": F.now()}})
    await log_event(action="fees.transport.route.update", resource="fee_transport_route", resource_id=rid, tenant_id=tid, actor=user,
                    request=request, old_value={"stops": old["stops"]}, new_value=payload.model_dump(),
                    metadata={"note": "Existing subscriptions keep their fare; new subscriptions use the new fares"})
    return F.out(await db.fee_transport_routes.find_one({"_id": old["_id"]}))


class SubscriptionIn(BaseModel):
    student_id: str
    academic_year_id: str
    route_id: str
    stop_name: str
    start_date: str
    end_date: str | None = None


@router.get("/transport/subscriptions")
async def list_subscriptions(academic_year_id: str, student_id: str | None = None, user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if student_id: q["student_id"] = student_id
    return [F.out(s) for s in await get_db().fee_transport_subscriptions.find(q).to_list(20000)]


@router.post("/transport/subscriptions", status_code=201)
async def create_subscription(payload: SubscriptionIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    y = await _year(db, tid, payload.academic_year_id)
    r = await db.fee_transport_routes.find_one({"_id": F.oid(payload.route_id), "tenant_id": tid, "is_active": True})
    if not r:
        F.err(404, "not_found", "Active route not found")
    stop = next((s for s in r["stops"] if s["name"] == payload.stop_name), None)
    if not stop:
        F.err(422, "invalid_stop", "Stop is not on this route")
    enr = (await F.year_enrollments(db, tid, payload.academic_year_id, [payload.student_id])).get(payload.student_id)
    if not enr:
        F.err(422, "not_enrolled", "Student has no active enrollment in this academic year")
    stud = await db.students.find_one({"_id": F.oid(payload.student_id), "tenant_id": tid}) or {}
    sd = F.parse_date(payload.start_date).isoformat()
    ed = F.parse_date(payload.end_date).isoformat() if payload.end_date else None
    if not (y["start_date"] <= sd <= y["end_date"]) or (ed and ed < sd):
        F.err(422, "invalid_dates", "Start/end dates must fall within the academic year")
    if await db.fee_transport_subscriptions.find_one({"tenant_id": tid, "student_id": payload.student_id,
                                                      "academic_year_id": payload.academic_year_id, "status": "active"}):
        F.err(409, "already_subscribed", "Student already has an active transport subscription. End it first.")
    doc = {**payload.model_dump(), "start_date": sd, "end_date": ed, "tenant_id": tid, "enrollment_id": str(enr["_id"]),
           "student_name": " ".join(x for x in [stud.get("first_name"), stud.get("last_name")] if x),
           "route_name": r["name"], "fee_head_id": r["fee_head_id"], "amount": int(stop["amount"]), "status": "active",
           "created_at": F.now(), "created_by": user["id"]}
    doc["_id"] = (await db.fee_transport_subscriptions.insert_one(doc)).inserted_id
    await log_event(action="fees.transport.subscribe", resource="fee_transport_subscription", resource_id=str(doc["_id"]),
                    tenant_id=tid, actor=user, request=request, new_value={k: doc[k] for k in ("student_id", "route_name", "stop_name", "amount", "start_date", "end_date")})
    return F.out(doc)


class EndIn(BaseModel):
    end_date: str


@router.post("/transport/subscriptions/{sid}/end")
async def end_subscription(sid: str, payload: EndIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    s = await db.fee_transport_subscriptions.find_one({"_id": F.oid(sid), "tenant_id": tid, "status": "active"})
    if not s:
        F.err(404, "not_found", "Active subscription not found")
    ed = F.parse_date(payload.end_date).isoformat()
    if ed < s["start_date"]:
        F.err(422, "invalid_dates", "End date is before the start date")
    await db.fee_transport_subscriptions.update_one({"_id": s["_id"]}, {"$set": {"end_date": ed, "status": "ended", "ended_by": user["id"]}})
    await log_event(action="fees.transport.end", resource="fee_transport_subscription", resource_id=sid, tenant_id=tid, actor=user,
                    request=request, new_value={"end_date": ed})
    return {"ok": True}


# ---------------- concessions / scholarships ----------------
class ConcessionIn(BaseModel):
    student_id: str
    academic_year_id: str
    kind: str = Field("concession", pattern="^(scholarship|concession|staff_ward|other)$")
    name: str = Field(min_length=1, max_length=80)
    type: str = Field(pattern="^(percent|flat)$")
    value: float = Field(gt=0)
    fee_head_ids: list[str] = Field(default_factory=list)
    effective_from: str | None = None
    effective_to: str | None = None
    stackable: bool = False
    reason: str = Field(min_length=3, max_length=500)


class DecisionIn(BaseModel):
    note: str | None = Field(None, max_length=500)


async def estimate_concession(db, tid: str, c: dict) -> int:
    items, _ = await F.expected_items(db, tid, c["academic_year_id"], [c["student_id"]])
    c2 = {**c, "status": "approved"}
    return sum(F.concession_amount(c2, it["gross"]) for it in items if F.concession_applies(c2, str(it["head"]["_id"]), it["period"]["due_date"]))


async def apply_concession_to_open_demands(db, tid: str, user: dict, c: dict) -> int:
    """Recompute discount on this student's unpaid demands; only increases are posted (audited ledger credit)."""
    concs = [F.out(x) for x in await db.fee_concessions.find({"tenant_id": tid, "student_id": c["student_id"],
                                                              "academic_year_id": c["academic_year_id"], "status": "approved"}).to_list(200)]
    changed = 0
    for d in await db.fee_demands.find({"tenant_id": tid, "student_id": c["student_id"], "academic_year_id": c["academic_year_id"],
                                        "status": {"$in": ["due", "partially_paid"]}}).to_list(5000):
        rule_lines = [ln for ln in d.get("discount_lines", []) if ln["kind"] == "sibling"]
        pool = concs + [{"id": None, "kind": "sibling", "name": ln["name"], "type": "flat", "value": ln["amount"],
                         "stackable": ln["stackable"], "status": "approved", "fee_head_ids": []} for ln in rule_lines]
        new, lines = F.compute_discount(d["gross"], d["fee_head_id"], d["due_date"], pool)
        delta = min(new - d["discount"], d["outstanding"])
        if delta <= 0:
            continue
        led = P.ledger_entry(user, student_id=d["student_id"], academic_year_id=d["academic_year_id"], enrollment_id=d["enrollment_id"],
                             family_id=d.get("family_id"), entry_type="concession", credit=delta, demand_id=str(d["_id"]),
                             ref_id=c["id"], fee_head_id=d["fee_head_id"], description=f"{c['name']} applied to {d['fee_head_name']} {d['period_label']}")
        st = await P.apply_op(db, tid, d["_id"], f"conc:{c['id']}:{d['_id']}:{d['discount'] + delta}", net_delta=-delta, fields={"discount": delta},
                              require_outstanding=delta, match={"discount": d["discount"]}, ledger=led, set_fields={"discount_lines": lines})
        changed += st == "applied"
    return changed


@router.get("/concessions")
async def list_concessions(academic_year_id: str, status: str | None = None, student_id: str | None = None,
                           user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if status: q["status"] = status
    if student_id: q["student_id"] = student_id
    return [F.out(c) for c in await get_db().fee_concessions.find(q).sort("created_at", -1).to_list(5000)]


@router.post("/concessions", status_code=201)
async def create_concession(payload: ConcessionIn, request: Request, user: dict = Depends(require_permission(P_FEES_DISCOUNT_MANAGE))):
    db, tid = get_db(), user["tenant_id"]
    await _year(db, tid, payload.academic_year_id)
    if not await db.students.find_one({"_id": F.oid(payload.student_id), "tenant_id": tid}):
        F.err(404, "not_found", "Student not found")
    if payload.type == "percent" and payload.value > 100:
        F.err(422, "invalid_percent", "A percentage cannot be above 100")
    for hid in payload.fee_head_ids:
        await _head(db, tid, hid)
    ef = F.parse_date(payload.effective_from).isoformat() if payload.effective_from else None
    et = F.parse_date(payload.effective_to).isoformat() if payload.effective_to else None
    if ef and et and et < ef:
        F.err(422, "invalid_dates", "Effective-to is before effective-from")
    st = await F.get_settings(db, tid)
    c = {**payload.model_dump(), "effective_from": ef, "effective_to": et, "tenant_id": tid,
         "value": int(payload.value) if payload.type == "flat" else payload.value}
    est = await estimate_concession(db, tid, c)
    pending = F.needs_approval(st, est)
    c.update({"estimated_value": est, "status": "pending" if pending else "approved", "requested_by": user["id"],
              "requested_by_name": user.get("full_name"), "created_at": F.now(),
              "approved_by": None if pending else user["id"], "approved_at": None if pending else F.now(),
              "approval_basis": "needs_approval" if pending else "within_limit"})
    c["_id"] = (await db.fee_concessions.insert_one(c)).inserted_id
    applied = 0 if pending else await apply_concession_to_open_demands(db, tid, user, F.out(c))
    await log_event(action="fees.concession.request", resource="fee_concession", resource_id=str(c["_id"]), tenant_id=tid, actor=user,
                    request=request, new_value=payload.model_dump(), metadata={"estimated_value": est, "status": c["status"],
                                                                               "threshold": st["approval_threshold"], "open_demands_updated": applied})
    return {**F.out(c), "open_demands_updated": applied}


@router.post("/concessions/{cid}/{action}")
async def decide_concession(cid: str, action: str, payload: DecisionIn, request: Request,
                            user: dict = Depends(require_permission(P_FEES_DISCOUNT_APPROVE))):
    if action not in ("approve", "reject", "revoke"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    c = await db.fee_concessions.find_one({"_id": F.oid(cid), "tenant_id": tid})
    if not c:
        F.err(404, "not_found", "Concession not found")
    st = await F.get_settings(db, tid)
    want = "approved" if action == "revoke" else "pending"
    if c["status"] != want:
        F.err(409, "invalid_state", f"Only {want} concessions can be {action}d")
    if action != "revoke":
        F.assert_approver(st, user, c.get("requested_by"), "concession")
    elif user.get("role") not in st["approver_roles"]:
        F.err(403, "not_an_approver", "Your role cannot revoke concessions")
    new_status = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}[action]
    res = await db.fee_concessions.update_one({"_id": c["_id"], "status": want}, {"$set": {
        "status": new_status, f"{new_status}_by": user["id"], f"{new_status}_by_name": user.get("full_name"),
        f"{new_status}_at": F.now(), "decision_note": payload.note}})
    if not res.modified_count:
        F.err(409, "invalid_state", "This concession was already decided")
    applied = await apply_concession_to_open_demands(db, tid, user, F.out(await db.fee_concessions.find_one({"_id": c["_id"]}))) if action == "approve" else 0
    await log_event(action=f"fees.concession.{action}", resource="fee_concession", resource_id=cid, tenant_id=tid, actor=user, request=request,
                    old_value={"status": c["status"]}, new_value={"status": new_status, "note": payload.note},
                    metadata={"requested_by": c.get("requested_by"), "open_demands_updated": applied,
                              **({"note": "Already issued demands keep the discount; correct them with an adjustment"} if action == "revoke" else {})})
    return {**F.out(await db.fee_concessions.find_one({"_id": c["_id"]})), "open_demands_updated": applied}


@router.get("/students/search")
async def search_students(q: str = Query("", max_length=60), academic_year_id: str | None = None,
                          user: dict = Depends(require_permission(P_FEES_VIEW))):
    import re
    db, tid = get_db(), user["tenant_id"]
    rx = {"$regex": re.escape(q.strip()), "$options": "i"}
    flt = {"tenant_id": tid, **({"$or": [{"first_name": rx}, {"last_name": rx}, {"admission_number": rx}]} if q.strip() else {})}
    rows = await db.students.find(flt, {"first_name": 1, "last_name": 1, "admission_number": 1, "class_name": 1, "section": 1,
                                        "family_id": 1, "status": 1}).sort("first_name", 1).limit(25).to_list(25)
    return [F.out(r) for r in rows]
