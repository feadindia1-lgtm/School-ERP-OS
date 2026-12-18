"""Payroll API (Prompt 10): settings, pay groups, components, salary structures, attendance review, runs, payslips, payments."""
import csv
import io
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import (P_PAYROLL_APPROVE, P_PAYROLL_CONFIGURE, P_PAYROLL_PAY, P_PAYROLL_PREPARE, P_PAYROLL_VIEW,
                                  P_PAYSLIP_SELF)
from app.services import fees as F
from app.services import payroll as PR
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/payroll", tags=["payroll"])
PERIOD = r"^\d{4}-(0[1-9]|1[0-2])$"
LOCKED = ["submitted", "approved", "finalizing", "finalized"]


def _mask(acct: str | None) -> str | None:
    return f"••••{acct[-4:]}" if acct else None


async def _audit(action, rid, user, request, **kw):
    await log_event(action=action, resource="payroll", resource_id=str(rid), tenant_id=user["tenant_id"], actor=user, request=request, **kw)


# ---------------- settings ----------------
class LateRuleIn(BaseModel):
    enabled: bool = False
    grace: int = Field(3, ge=0, le=31)
    per: int = Field(3, ge=1, le=31)
    deduct_days: float = Field(0.5, ge=0, le=5)


class SettingsIn(BaseModel):
    currency: str | None = None
    period_start_day: int = Field(1, ge=1, le=28)
    pay_day: int = Field(1, ge=1, le=31)
    pay_in_next_month: bool = True
    attendance_cutoff_days: int = Field(3, ge=0, le=31)
    auto_lwp_unexplained: bool = False
    late_rule: LateRuleIn = LateRuleIn()


@router.get("/settings")
async def get_settings(user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    await PR.ensure_templates(db, tid)
    return await PR.get_settings(db, tid)


@router.put("/settings")
async def put_settings(payload: SettingsIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    old = await PR.get_settings(db, tid)
    new = {**payload.model_dump(), "late_rule": payload.late_rule.model_dump(), "reviewed_at": None, "reviewed_by_name": None}
    await db.payroll_settings.update_one({"tenant_id": tid}, {"$set": {**new, "updated_at": F.now()}}, upsert=True)
    await _audit("payroll.settings.update", tid, user, request, old_value=old, new_value=new)
    return await PR.get_settings(db, tid)


@router.post("/settings/review")
async def review_settings(request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    await db.payroll_settings.update_one({"tenant_id": tid}, {"$set": {"reviewed_at": F.now(), "reviewed_by_name": user.get("full_name")}}, upsert=True)
    await _audit("payroll.settings.review", tid, user, request)
    return await PR.get_settings(db, tid)


# ---------------- pay groups ----------------
class GroupIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    lwp_basis: str = Field("calendar", pattern="^(calendar|working|fixed)$")
    fixed_days: float | None = Field(None, gt=0, le=31)
    working_days: list[str] = ["mon", "tue", "wed", "thu", "fri"]
    exclude_holidays: bool = True


@router.get("/pay-groups")
async def list_groups(user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return [F.out(g) for g in await get_db().pay_groups.find({"tenant_id": user["tenant_id"]}).sort("name", 1).to_list(100)]


async def _save(coll, tid, gid, doc, user, request, action):
    if gid:
        old = await coll.find_one({"_id": F.oid(gid), "tenant_id": tid})
        if not old:
            F.err(404, "not_found", "Not found")
        await coll.update_one({"_id": old["_id"]}, {"$set": {**doc, "reviewed_at": None, "updated_at": F.now()}})
        await _audit(f"{action}.update", gid, user, request, old_value={k: old.get(k) for k in doc}, new_value=doc)
        return F.out(await coll.find_one({"_id": old["_id"]}))
    full = {**doc, "tenant_id": tid, "reviewed_at": None, "active": True, "created_at": F.now(), "created_by_name": user.get("full_name")}
    try:
        full["_id"] = (await coll.insert_one(full)).inserted_id
    except DuplicateKeyError:
        F.err(409, "duplicate", "One with this name/code already exists")
    await _audit(f"{action}.create", full["_id"], user, request, new_value=doc)
    return F.out(full)


@router.post("/pay-groups", status_code=201)
async def create_group(payload: GroupIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    if payload.lwp_basis == "fixed" and not payload.fixed_days:
        F.err(422, "fixed_days_required", "Enter the fixed number of days")
    return await _save(get_db().pay_groups, user["tenant_id"], None, payload.model_dump(), user, request, "payroll.pay_group")


@router.put("/pay-groups/{gid}")
async def update_group(gid: str, payload: GroupIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    return await _save(get_db().pay_groups, user["tenant_id"], gid, payload.model_dump(), user, request, "payroll.pay_group")


async def _review(coll, tid, rid, user, request, action):
    r = await coll.find_one_and_update({"_id": F.oid(rid), "tenant_id": tid}, {"$set": {"reviewed_at": F.now(), "reviewed_by_name": user.get("full_name")}},
                                       return_document=ReturnDocument.AFTER)
    if not r:
        F.err(404, "not_found", "Not found")
    await _audit(action, rid, user, request)
    return F.out(r)


@router.post("/pay-groups/{gid}/review")
async def review_group(gid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    return await _review(get_db().pay_groups, user["tenant_id"], gid, user, request, "payroll.pay_group.review")


# ---------------- components ----------------
class RuleIn(BaseModel):
    effective_from: str
    effective_to: str | None = None
    base: str = Field("gross", pattern="^(gross|components)$")
    base_components: list[str] = []
    base_cap: int | None = Field(None, gt=0)
    employee_pct: float | None = Field(None, ge=0, le=100)
    employer_pct: float | None = Field(None, ge=0, le=100)
    min_gross: int | None = Field(None, ge=0)
    max_gross: int | None = Field(None, ge=0)
    slabs: list[dict] | None = None


class ComponentIn(BaseModel):
    code: str = Field(pattern="^[A-Z][A-Z0-9_]{1,15}$")
    name: str = Field(min_length=2, max_length=80)
    kind: str = Field(pattern="^(earning|deduction)$")
    calc_type: str = Field("fixed", pattern="^(fixed|statutory)$")
    prorate_lwp: bool = True
    is_statutory: bool = False
    rules: list[RuleIn] = []
    active: bool = True


@router.get("/components")
async def list_components(user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    await PR.ensure_templates(db, tid)
    return [F.out(c) for c in await db.pay_components.find({"tenant_id": tid}).sort([("kind", -1), ("code", 1)]).to_list(200)]


def _check_rules(rules: list[RuleIn]):
    for r in rules:
        try:
            if r.effective_to and date.fromisoformat(r.effective_to) < date.fromisoformat(r.effective_from):
                F.err(422, "invalid_dates", "A rule cannot end before it starts")
        except ValueError:
            F.err(422, "invalid_dates", "Use YYYY-MM-DD dates")
        if r.slabs is None and r.employee_pct is None and r.employer_pct is None:
            F.err(422, "rule_incomplete", "Enter a percentage or slabs for each rule")


@router.post("/components", status_code=201)
async def create_component(payload: ComponentIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    _check_rules(payload.rules)
    return await _save(get_db().pay_components, user["tenant_id"], None, payload.model_dump(), user, request, "payroll.component")


@router.put("/components/{cid}")
async def update_component(cid: str, payload: ComponentIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    _check_rules(payload.rules)
    old = await get_db().pay_components.find_one({"_id": F.oid(cid), "tenant_id": user["tenant_id"]})
    if old and old["code"] != payload.code:
        F.err(422, "code_locked", "A component's code cannot be changed")
    return await _save(get_db().pay_components, user["tenant_id"], cid, payload.model_dump(), user, request, "payroll.component")


@router.delete("/components/{cid}")
async def delete_component(cid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    c = await db.pay_components.find_one({"_id": F.oid(cid), "tenant_id": tid})
    if not c:
        F.err(404, "not_found", "Component not found")
    used = await db.salary_structures.count_documents({"tenant_id": tid, "$or": [{"lines.code": c["code"]}, {"statutory": c["code"]}]}) or \
        await db.payroll_runs.count_documents({"tenant_id": tid, "items.deductions.code": c["code"]}) or \
        await db.payroll_runs.count_documents({"tenant_id": tid, "items.earnings.code": c["code"]})
    if used:
        await db.pay_components.update_one({"_id": c["_id"]}, {"$set": {"active": False, "updated_at": F.now()}})
        await _audit("payroll.component.deactivate", cid, user, request)
        return {"deleted": False, "deactivated": True}
    await db.pay_components.delete_one({"_id": c["_id"]})
    await _audit("payroll.component.delete", cid, user, request, old_value={"code": c["code"]})
    return {"deleted": True}


@router.post("/components/{cid}/review")
async def review_component(cid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_CONFIGURE))):
    return await _review(get_db().pay_components, user["tenant_id"], cid, user, request, "payroll.component.review")


# ---------------- salary structures (effective-dated) ----------------
class LineIn(BaseModel):
    code: str
    amount: int | None = Field(None, ge=0)
    pct: float | None = Field(None, gt=0, le=100)
    of: str | None = None


class PaymentIn(BaseModel):
    method: str = Field("bank", pattern="^(bank|cash|cheque)$")
    account_name: str | None = None
    account_no: str | None = Field(None, max_length=34)
    ifsc: str | None = Field(None, max_length=15)
    bank_name: str | None = None


class StructureIn(BaseModel):
    employee_id: str
    effective_from: str
    pay_group_id: str
    lines: list[LineIn] = Field(min_length=1)
    statutory: list[str] = []
    payment: PaymentIn = PaymentIn()
    reason: str = Field(min_length=3, max_length=300)


def _struct_out(s: dict, full: bool = False) -> dict:
    o = F.out(s)
    if not full and o.get("payment"):
        o["payment"] = {**o["payment"], "account_no": _mask(o["payment"].get("account_no"))}
    return o


@router.get("/structures")
async def list_structures(employee_id: str | None = None, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    q = {"tenant_id": user["tenant_id"], **({"employee_id": employee_id} if employee_id else {})}
    return [_struct_out(s) for s in await get_db().salary_structures.find(q).sort([("employee_id", 1), ("effective_from", -1)]).to_list(2000)]


@router.post("/structures", status_code=201)
async def create_structure(payload: StructureIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db, tid = get_db(), user["tenant_id"]
    try:
        start = date.fromisoformat(payload.effective_from)
    except ValueError:
        F.err(422, "invalid_date", "Use YYYY-MM-DD")
    if not await db.employees.find_one({"_id": F.oid(payload.employee_id), "tenant_id": tid}):
        F.err(404, "not_found", "Employee not found")
    if not await db.pay_groups.find_one({"_id": F.oid(payload.pay_group_id), "tenant_id": tid}):
        F.err(404, "not_found", "Pay group not found")
    comps = {c["code"]: c for c in await db.pay_components.find({"tenant_id": tid, "active": True}).to_list(200)}
    seen = set()
    for ln in payload.lines:
        c = comps.get(ln.code)
        if not c or c["calc_type"] == "statutory":
            F.err(422, "invalid_component", f"{ln.code} is not an active fixed component")
        if (ln.amount is None) == (ln.pct is None) or (ln.pct is not None and ln.of not in seen):
            F.err(422, "invalid_line", f"{ln.code}: give an amount, or a % of an earlier line")
        seen.add(ln.code)
    for code in payload.statutory:
        if comps.get(code, {}).get("calc_type") != "statutory":
            F.err(422, "invalid_component", f"{code} is not an active statutory component")
    final = await db.payroll_runs.find_one({"tenant_id": tid, "status": {"$in": LOCKED}, "items.employee_id": payload.employee_id,
                                            "period_end": {"$gte": payload.effective_from}})
    if final:
        F.err(409, "period_locked", f"Payroll for {final['period_key']} already uses this employee's salary; choose a later date or use a supplemental run")
    cur = await db.salary_structures.find({"tenant_id": tid, "employee_id": payload.employee_id, "effective_to": None}).to_list(5)
    doc = {**payload.model_dump(exclude={"reason"}), "lines": [ln.model_dump() for ln in payload.lines], "payment": payload.payment.model_dump(),
           "tenant_id": tid, "effective_to": None, "reason": payload.reason, "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now()}
    for c in cur:
        if c["effective_from"] >= payload.effective_from:
            F.err(409, "overlap", "A structure already starts on or after this date")
    doc["_id"] = (await db.salary_structures.insert_one(doc)).inserted_id
    for c in cur:
        await db.salary_structures.update_one({"_id": c["_id"]}, {"$set": {"effective_to": (start.fromordinal(start.toordinal() - 1)).isoformat()}})
    await _audit("payroll.structure.create", doc["_id"], user, request, new_value={"employee_id": payload.employee_id, "effective_from": payload.effective_from,
                                                                                  "lines": doc["lines"], "statutory": payload.statutory, "reason": payload.reason})
    return _struct_out(doc)


# ---------------- attendance adjustments (reviewer decisions) ----------------
class AdjustIn(BaseModel):
    employee_id: str
    period_key: str = Field(pattern=PERIOD)
    lwp_days: float = Field(0, ge=0, le=31)
    excused_days: float = Field(0, ge=0, le=31)
    late_waived: int = Field(0, ge=0, le=31)
    reason: str = Field(min_length=3, max_length=300)


@router.post("/attendance-adjustments", status_code=201)
async def add_adjustment(payload: AdjustIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db, tid = get_db(), user["tenant_id"]
    if not await db.employees.find_one({"_id": F.oid(payload.employee_id), "tenant_id": tid}):
        F.err(404, "not_found", "Employee not found")
    if await db.payroll_runs.find_one({"tenant_id": tid, "period_key": payload.period_key, "kind": "regular", "status": {"$in": LOCKED}}):
        F.err(409, "period_locked", "This period's payroll is submitted or finalized; record the correction in a supplemental run")
    doc = {**payload.model_dump(), "tenant_id": tid, "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now(), "void": False}
    doc["_id"] = (await db.payroll_attendance_adjustments.insert_one(doc)).inserted_id
    await _audit("payroll.attendance_adjustment", doc["_id"], user, request, new_value=payload.model_dump())
    return F.out(doc)


@router.get("/attendance-adjustments")
async def list_adjustments(period_key: str, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return [F.out(a) for a in await get_db().payroll_attendance_adjustments.find({"tenant_id": user["tenant_id"], "period_key": period_key}).to_list(1000)]


# ---------------- runs ----------------
@router.get("/employees")
async def payroll_employees(user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    docs = await get_db().employees.find({"tenant_id": user["tenant_id"]}, {"first_name": 1, "last_name": 1, "employee_code": 1, "status": 1}).sort("first_name", 1).to_list(5000)
    return [F.out(e) for e in docs]


class RunIn(BaseModel):
    period_key: str = Field(pattern=PERIOD)
    kind: str = Field("regular", pattern="^(regular|supplemental)$")
    idempotency_key: str = Field(min_length=8, max_length=80)
    reason: str | None = Field(None, max_length=300)
    lines: list[dict] = []


def _run_out(r: dict, full: bool = False) -> dict:
    o = F.out(r)
    o.pop("slot", None)
    if not full:
        o["items_count"] = len(o.pop("items", []) or [])
    return o


async def _run(db, tid, rid) -> dict:
    r = await db.payroll_runs.find_one({"_id": F.oid(rid), "tenant_id": tid})
    if not r:
        F.err(404, "not_found", "Payroll run not found")
    return r


@router.post("/runs", status_code=201)
async def create_run(payload: RunIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db, tid = get_db(), user["tenant_id"]
    dup = await db.payroll_runs.find_one({"tenant_id": tid, "idempotency_key": payload.idempotency_key})
    if dup:
        return {**_run_out(dup), "duplicate": True}
    st = await PR.get_settings(db, tid)
    start, end = PR.period_bounds(st, payload.period_key)
    slot = f"regular:{payload.period_key}" if payload.kind == "regular" else None
    if payload.kind == "regular":
        cur = await db.payroll_runs.find_one({"tenant_id": tid, "slot": slot})
        if cur:
            return {**_run_out(cur), "duplicate": True}
    else:
        if not await db.payroll_runs.find_one({"tenant_id": tid, "slot": f"regular:{payload.period_key}", "status": "finalized"}):
            F.err(409, "regular_not_final", "A supplemental run corrects a finalized regular run; finalize this period first")
        if not payload.reason or not payload.lines:
            F.err(422, "lines_required", "Give a reason and at least one correction line")
    seq = 0 if payload.kind == "regular" else await db.payroll_runs.count_documents({"tenant_id": tid, "period_key": payload.period_key, "kind": "supplemental"}) + 1
    doc = {"tenant_id": tid, "period_key": payload.period_key, "kind": payload.kind, "seq": seq, "slot": slot, "idempotency_key": payload.idempotency_key,
           "period_start": start.isoformat(), "period_end": end.isoformat(), "pay_date": PR.pay_date(st, end).isoformat(),
           "cutoff_date": PR.cutoff_date(st, end).isoformat(), "currency": st["currency"], "status": "draft", "items": [], "reviews": {},
           "reason": payload.reason, "lines": payload.lines, "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now(), "history": []}
    try:
        doc["_id"] = (await db.payroll_runs.insert_one(doc)).inserted_id
    except DuplicateKeyError:
        cur = await db.payroll_runs.find_one({"tenant_id": tid, "$or": [{"idempotency_key": payload.idempotency_key}, *([{"slot": slot}] if slot else [])]})
        return {**_run_out(cur), "duplicate": True}
    await _audit("payroll.run.create", doc["_id"], user, request, new_value={"period_key": payload.period_key, "kind": payload.kind, "reason": payload.reason})
    return {**_run_out(doc), "duplicate": False}


@router.get("/runs")
async def list_runs(user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return [_run_out(r) for r in await get_db().payroll_runs.find({"tenant_id": user["tenant_id"]}).sort([("period_key", -1), ("seq", 1)]).to_list(200)]


@router.get("/runs/{rid}")
async def get_run(rid: str, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return _run_out(await _run(get_db(), user["tenant_id"], rid), full=True)


async def compute(db, run: dict) -> list[dict]:
    tid = run["tenant_id"]
    st = await PR.get_settings(db, tid)
    start, end = date.fromisoformat(run["period_start"]), date.fromisoformat(run["period_end"])
    comps = {c["code"]: c for c in await db.pay_components.find({"tenant_id": tid}).to_list(200)}
    if run["kind"] == "supplemental":
        return await _supplemental_items(db, run, comps)
    groups = {str(g["_id"]): g for g in await db.pay_groups.find({"tenant_id": tid}).to_list(100)}
    hol = set()
    for h in await db.holidays.find({"tenant_id": tid, "start_date": {"$lte": run["period_end"]}, "end_date": {"$gte": run["period_start"]}}).to_list(500):
        x = max(date.fromisoformat(h["start_date"]), start)
        while x <= min(date.fromisoformat(h["end_date"]), end):
            hol.add(x.isoformat()); x = x.fromordinal(x.toordinal() + 1)
    structs = await db.salary_structures.find({"tenant_id": tid, "effective_from": {"$lte": run["period_end"]},
                                               "$or": [{"effective_to": None}, {"effective_to": {"$gte": run["period_start"]}}]}).sort("effective_from", -1).to_list(5000)
    latest = {}
    for s in structs:
        latest.setdefault(s["employee_id"], s)
    adjs = {}
    for a in await db.payroll_attendance_adjustments.find({"tenant_id": tid, "period_key": run["period_key"], "void": False}).to_list(5000):
        t = adjs.setdefault(a["employee_id"], {"lwp_days": 0, "excused_days": 0, "late_waived": 0})
        for k in t:
            t[k] += a[k]
    items = []
    for emp in await db.employees.find({"tenant_id": tid, "_id": {"$in": [F.oid(e) for e in latest]}}).to_list(5000):
        if (emp.get("joining_date") and emp["joining_date"] > run["period_end"]) or (emp.get("exit_date") and emp["exit_date"] < run["period_start"]):
            continue
        s = latest[str(emp["_id"])]
        g = groups[s["pay_group_id"]]
        inp = await PR.period_inputs(db, tid, emp, g, start, end, hol)
        items.append(PR.compute_item(st, emp, g, s, comps, inp, adjs.get(str(emp["_id"]), {"lwp_days": 0, "excused_days": 0, "late_waived": 0}), end))
    return sorted(items, key=lambda i: i["employee_name"])


async def _supplemental_items(db, run, comps) -> list[dict]:
    by = {}
    for ln in run["lines"]:
        c = comps.get(ln.get("component_code"))
        emp = await db.employees.find_one({"_id": F.oid(ln.get("employee_id")), "tenant_id": run["tenant_id"]})
        if not c or not emp or not isinstance(ln.get("amount"), int) or ln["amount"] <= 0:
            F.err(422, "invalid_line", "Each line needs a valid employee, component and positive amount (minor units)")
        it = by.setdefault(str(emp["_id"]), {"employee_id": str(emp["_id"]), "employee_code": emp.get("employee_code"), "employee_name": " ".join(
            x for x in [emp.get("first_name"), emp.get("last_name")] if x), "inputs": {}, "earnings": [], "deductions": [], "employer_contributions": [],
            "flags": [], "formulas": [], "blocking": False})
        it["earnings" if c["kind"] == "earning" else "deductions"].append({"code": c["code"], "name": c["name"], "amount": ln["amount"], "note": ln.get("note")})
    for it in by.values():
        it["gross"] = sum(e["amount"] for e in it["earnings"]); it["total_deductions"] = sum(x["amount"] for x in it["deductions"])
        it["net"] = it["gross"] - it["total_deductions"]; it["formulas"] = [f"Supplemental correction: {run['reason']}"]
        it["input_hash"] = PR._hash({k: it[k] for k in ("earnings", "deductions", "net")})
    return list(by.values())


@router.post("/runs/{rid}/compute")
async def compute_run(rid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    if run["status"] != "draft":
        F.err(409, "invalid_state", f"A {run['status']} run cannot be recalculated")
    items = await compute(db, run)
    h = PR._hash([i["input_hash"] for i in items])
    res = await db.payroll_runs.find_one_and_update({"_id": run["_id"], "status": "draft"}, {"$set": {
        "items": items, "preview_hash": h, "computed_at": F.now(), "computed_by": user["id"], "computed_by_name": user.get("full_name")}},
        return_document=ReturnDocument.AFTER)
    if not res:
        F.err(409, "invalid_state", "The run changed while calculating")
    return _run_out(res, full=True)


class ReviewIn(BaseModel):
    employee_id: str
    note: str = Field(min_length=3, max_length=300)


@router.post("/runs/{rid}/review")
async def review_item(rid: str, payload: ReviewIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    it = next((i for i in run["items"] if i["employee_id"] == payload.employee_id), None)
    if run["status"] != "draft" or not it:
        F.err(409, "invalid_state", "Only flagged rows of a calculated draft run can be reviewed")
    rv = {"input_hash": it["input_hash"], "note": payload.note, "by": user["id"], "by_name": user.get("full_name"), "at": F.now()}
    await db.payroll_runs.update_one({"_id": run["_id"], "status": "draft"}, {"$set": {f"reviews.{payload.employee_id}": rv}})
    await _audit("payroll.run.review_row", rid, user, request, new_value={"employee_id": payload.employee_id, "note": payload.note, "flags": it["flags"]})
    return _run_out(await db.payroll_runs.find_one({"_id": run["_id"]}), full=True)


class SubmitIn(BaseModel):
    preview_hash: str


async def _transition(db, run, frm: list[str], to: str, user, extra: dict | None = None) -> dict:
    res = await db.payroll_runs.find_one_and_update({"_id": run["_id"], "status": {"$in": frm}}, {"$set": {"status": to, **(extra or {})},
        "$push": {"history": {"from": run["status"], "to": to, "by": user["id"], "by_name": user.get("full_name"), "at": F.now()}}}, return_document=ReturnDocument.AFTER)
    if not res:
        F.err(409, "invalid_state", "The run's status changed; refresh")
    return res


@router.post("/runs/{rid}/submit")
async def submit_run(rid: str, payload: SubmitIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    if run["status"] == "submitted" and run.get("preview_hash") == payload.preview_hash:
        return _run_out(run, full=True)
    if run["status"] != "draft" or not run.get("computed_at"):
        F.err(409, "invalid_state", "Calculate the run before submitting it")
    if run["kind"] == "regular" and F.now().date() < date.fromisoformat(run["cutoff_date"]):
        F.err(409, "cutoff_open", f"Attendance for this period can still change until {run['cutoff_date']}")
    fresh = await compute(db, run)
    if PR._hash([i["input_hash"] for i in fresh]) != run["preview_hash"] or payload.preview_hash != run["preview_hash"]:
        F.err(409, "stale_preview", "Attendance, leave or salary data changed since this preview; recalculate and review again")
    unreviewed = [i["employee_name"] for i in run["items"] if i["flags"] and (run["reviews"].get(i["employee_id"]) or {}).get("input_hash") != i["input_hash"]]
    if unreviewed:
        F.err(409, "review_required", f"Review the flagged rows first: {', '.join(unreviewed[:10])}")
    res = await _transition(db, run, ["draft"], "submitted", user, {"submitted_by": user["id"], "submitted_by_name": user.get("full_name"), "submitted_at": F.now()})
    await _audit("payroll.run.submit", rid, user, request, new_value={"preview_hash": run["preview_hash"], "employees": len(run["items"]),
                                                                       "net_total": sum(i["net"] for i in run["items"])})
    return _run_out(res, full=True)


class DecideIn(BaseModel):
    note: str | None = Field(None, max_length=300)


@router.post("/runs/{rid}/approve")
async def approve_run(rid: str, payload: DecideIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_APPROVE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    if user["id"] in (run.get("submitted_by"), run.get("computed_by")):
        F.err(403, "same_person", "A different person must approve the payroll they prepared")
    if run["status"] in ("approved", "finalizing", "finalized"):
        return _run_out(run, full=True)
    res = await _transition(db, run, ["submitted"], "approved", user, {"approved_by": user["id"], "approved_by_name": user.get("full_name"), "approved_at": F.now()})
    await _audit("payroll.run.approve", rid, user, request, new_value={"note": payload.note})
    return _run_out(res, full=True)


@router.post("/runs/{rid}/reject")
async def reject_run(rid: str, payload: DecideIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_APPROVE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    res = await _transition(db, run, ["submitted"], "draft", user, {"rejected_note": payload.note, "computed_at": None, "reviews": {}})
    await _audit("payroll.run.reject", rid, user, request, new_value={"note": payload.note})
    return _run_out(res, full=True)


async def _config_ready(db, run) -> list[str]:
    tid, issues = run["tenant_id"], []
    if not (await PR.get_settings(db, tid))["reviewed_at"]:
        issues.append("payroll settings")
    gids = {i.get("pay_group_id") for i in run["items"] if i.get("pay_group_id")}
    for g in await db.pay_groups.find({"tenant_id": tid, "_id": {"$in": [F.oid(x) for x in gids]}}).to_list(100):
        if not g.get("reviewed_at"):
            issues.append(f"pay group {g['name']}")
    codes = {x["code"] for i in run["items"] for x in i["earnings"] + i["deductions"]}
    for c in await db.pay_components.find({"tenant_id": tid, "code": {"$in": list(codes)}}).to_list(200):
        if not c.get("reviewed_at"):
            issues.append(f"component {c['code']}")
    return issues


@router.post("/runs/{rid}/finalize")
async def finalize_run(rid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_APPROVE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    if run["status"] == "finalized":
        return _run_out(run, full=True)
    if run["status"] not in ("approved", "finalizing"):
        F.err(409, "invalid_state", "Only an approved run can be finalized")
    if any(i.get("blocking") for i in run["items"]):
        F.err(409, "blocking_flags", "Some rows have blocking problems (unconfigured statutory rule, invalid component or negative net)")
    issues = await _config_ready(db, run)
    if issues:
        F.err(409, "settings_not_reviewed", f"Review these settings before finalizing: {', '.join(issues)}")
    if run["status"] == "approved":
        run = await db.payroll_runs.find_one_and_update({"_id": run["_id"], "status": "approved"}, {"$set": {"status": "finalizing"}},
                                                        return_document=ReturnDocument.AFTER) or await _run(db, run["tenant_id"], rid)
    suffix = "" if run["kind"] == "regular" else f"-S{run['seq']}"
    for it in run["items"]:
        try:
            await db.payslips.insert_one({"tenant_id": run["tenant_id"], "run_id": str(run["_id"]), "employee_id": it["employee_id"], "period_key": run["period_key"],
                                          "kind": run["kind"], "payslip_no": f"PS-{run['period_key']}{suffix}-{it['employee_code']}", "item": it,
                                          "currency": run["currency"], "pay_date": run["pay_date"], "period_start": run["period_start"],
                                          "period_end": run["period_end"], "created_at": F.now()})
        except DuplicateKeyError:
            pass
    res = await db.payroll_runs.find_one_and_update({"_id": run["_id"], "status": {"$in": ["finalizing", "finalized"]}}, {"$set": {
        "status": "finalized", "finalized_by": user["id"], "finalized_by_name": user.get("full_name"), "finalized_at": F.now()}}, return_document=ReturnDocument.AFTER)
    if run["status"] != "finalized":
        await _audit("payroll.run.finalize", rid, user, request, new_value={"payslips": len(run["items"]), "net_total": sum(i["net"] for i in run["items"])})
    return _run_out(res, full=True)


@router.post("/runs/{rid}/cancel")
async def cancel_run(rid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PREPARE))):
    db = get_db()
    run = await _run(db, user["tenant_id"], rid)
    res = await _transition(db, run, ["draft"], "cancelled", user, {"slot": None})
    await _audit("payroll.run.cancel", rid, user, request)
    return _run_out(res)


# ---------------- payslips ----------------
def _slip_out(p: dict) -> dict:
    o = F.out(p)
    o["item"] = {k: v for k, v in o["item"].items() if k not in ("input_hash", "blocking")}
    return o


@router.get("/payslips")
async def list_payslips(run_id: str | None = None, employee_id: str | None = None, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    q = {"tenant_id": user["tenant_id"], **({"run_id": run_id} if run_id else {}), **({"employee_id": employee_id} if employee_id else {})}
    return [_slip_out(p) for p in await get_db().payslips.find(q).sort([("period_key", -1), ("payslip_no", 1)]).to_list(5000)]


async def _me(db, user) -> dict:
    emp = await db.employees.find_one({"tenant_id": user["tenant_id"], "user_id": user["id"]})
    if not emp:
        F.err(404, "no_employee", "Your login is not linked to a staff record")
    return emp


@router.get("/my/payslips")
async def my_payslips(user: dict = Depends(require_permission(P_PAYSLIP_SELF))):
    db = get_db()
    emp = await _me(db, user)
    return [_slip_out(p) for p in await db.payslips.find({"tenant_id": user["tenant_id"], "employee_id": str(emp["_id"])}).sort("period_key", -1).to_list(500)]


def _pdf(p: dict, school: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
    it, cur, buf, ss = p["item"], p["currency"], io.BytesIO(), getSampleStyleSheet()
    m = lambda v: F.money(v, cur)
    rows = [["Earnings", "Amount"]] + [[e["name"], m(e["amount"])] for e in it["earnings"]] + [["Gross", m(it["gross"])], ["Deductions", ""]] + \
        [[x["name"], m(x["amount"])] for x in it["deductions"]] + [["Total deductions", m(it["total_deductions"])], ["Net pay", m(it["net"])]]
    inp = it.get("inputs") or {}
    story = [Paragraph(f"<b>{school}</b>", ss["Title"]), Paragraph(f"Payslip {p['payslip_no']} — {p['period_start']} to {p['period_end']} (pay date {p['pay_date']})", ss["Normal"]),
             Paragraph(f"{it['employee_name']} ({it['employee_code']})", ss["Heading3"])]
    if inp:
        story.append(Paragraph(f"Unpaid days {inp.get('unpaid_days', 0)} of {inp.get('basis_days')} ({inp.get('basis')}); paid leave {inp.get('paid_leave', 0)}; "
                               f"unpaid leave {inp.get('unpaid_leave', 0)}; lates {inp.get('lates', 0)}", ss["Normal"]))
    story += [Spacer(1, 8), Table(rows, colWidths=[300, 150]), Spacer(1, 8)] + [Paragraph(f, ss["Italic"]) for f in it["formulas"]]
    SimpleDocTemplate(buf, pagesize=A4).build(story)
    return buf.getvalue()


async def _slip_pdf(db, q: dict, tid: str):
    p = await db.payslips.find_one(q)
    if not p:
        F.err(404, "not_found", "Payslip not found")
    t = await db.tenants.find_one({"_id": F.oid(tid)}) or {}
    return StreamingResponse(io.BytesIO(_pdf(p, t.get("name") or "School")), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{p["payslip_no"]}.pdf"'})


@router.get("/payslips/{pid}/pdf")
async def payslip_pdf(pid: str, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return await _slip_pdf(get_db(), {"_id": F.oid(pid), "tenant_id": user["tenant_id"]}, user["tenant_id"])


@router.get("/my/payslips/{pid}/pdf")
async def my_payslip_pdf(pid: str, user: dict = Depends(require_permission(P_PAYSLIP_SELF))):
    db = get_db()
    emp = await _me(db, user)
    return await _slip_pdf(db, {"_id": F.oid(pid), "tenant_id": user["tenant_id"], "employee_id": str(emp["_id"])}, user["tenant_id"])


# ---------------- bank sheet + payment references ----------------
async def _final_run(db, tid, rid):
    run = await _run(db, tid, rid)
    if run["status"] != "finalized":
        F.err(409, "not_finalized", "Bank sheets and payments are available once the run is approved and finalized")
    return run


@router.get("/runs/{rid}/bank-sheet.csv")
async def bank_sheet(rid: str, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PAY))):
    db, tid = get_db(), user["tenant_id"]
    run = await _final_run(db, tid, rid)
    structs = {str(s["_id"]): s for s in await db.salary_structures.find({"tenant_id": tid, "_id": {"$in": [F.oid(i["structure_id"]) for i in run["items"] if i.get("structure_id")]}}).to_list(5000)}
    paid = {p["employee_id"]: p for p in await db.payroll_payments.find({"tenant_id": tid, "run_id": rid}).to_list(5000)}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["employee_code", "employee_name", "method", "account_name", "account_no", "ifsc", "bank_name", "amount", "currency", "narration", "payment_status"])
    for i in run["items"]:
        if paid.get(i["employee_id"], {}).get("status") == "paid" or i["net"] <= 0:
            continue
        s = structs.get(i.get("structure_id")) or await db.salary_structures.find_one({"tenant_id": tid, "employee_id": i["employee_id"], "effective_to": None}) or {}
        pm = s.get("payment") or {}
        w.writerow([i["employee_code"], i["employee_name"], pm.get("method", "bank"), pm.get("account_name") or i["employee_name"], pm.get("account_no") or "",
                    pm.get("ifsc") or "", pm.get("bank_name") or "", f"{i['net'] / 100:.2f}", run["currency"], f"Salary {run['period_key']}",
                    paid.get(i["employee_id"], {}).get("status", "pending")])
    await _audit("payroll.bank_sheet.download", rid, user, request)
    return StreamingResponse(io.BytesIO(out.getvalue().encode()), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="salary-{run["period_key"]}{"-S" + str(run["seq"]) if run["seq"] else ""}.csv"'})


class PayIn(BaseModel):
    employee_id: str
    status: str = Field(pattern="^(paid|failed)$")
    reference: str | None = Field(None, max_length=80)
    paid_on: str | None = None
    note: str | None = Field(None, max_length=300)
    idempotency_key: str = Field(min_length=8, max_length=80)


@router.post("/runs/{rid}/payments")
async def record_payment(rid: str, payload: PayIn, request: Request, user: dict = Depends(require_permission(P_PAYROLL_PAY))):
    db, tid = get_db(), user["tenant_id"]
    run = await _final_run(db, tid, rid)
    it = next((i for i in run["items"] if i["employee_id"] == payload.employee_id), None)
    if not it:
        F.err(404, "not_found", "This employee is not in the run")
    if payload.status == "paid" and not (payload.reference and payload.paid_on):
        F.err(422, "reference_required", "Enter the bank/UTR reference and payment date")
    key = {"tenant_id": tid, "run_id": rid, "employee_id": payload.employee_id}
    await db.payroll_payments.update_one(key, {"$setOnInsert": {**key, "amount": it["net"], "currency": run["currency"], "status": "pending", "attempts": [],
                                                                 "created_at": F.now()}}, upsert=True)
    cur = await db.payroll_payments.find_one(key)
    if any(a["idempotency_key"] == payload.idempotency_key for a in cur["attempts"]):
        return {**F.out(cur), "duplicate": True}
    attempt = {**payload.model_dump(exclude={"employee_id"}), "by": user["id"], "by_name": user.get("full_name"), "at": F.now()}
    if payload.status == "paid":
        res = await db.payroll_payments.find_one_and_update({**key, "status": {"$ne": "paid"}}, {"$set": {
            "status": "paid", "reference": payload.reference, "paid_on": payload.paid_on}, "$push": {"attempts": attempt}}, return_document=ReturnDocument.AFTER)
        if not res:
            cur = await db.payroll_payments.find_one(key)
            if cur["reference"] == payload.reference:
                return {**F.out(cur), "duplicate": True}
            F.err(409, "already_paid", f"Already recorded as paid with reference {cur['reference']}")
    else:
        res = await db.payroll_payments.find_one_and_update({**key, "status": {"$ne": "paid"}}, {"$set": {"status": "failed", "last_failure": payload.note},
                                                                                                 "$push": {"attempts": attempt}}, return_document=ReturnDocument.AFTER)
        if not res:
            F.err(409, "already_paid", "This salary is already recorded as paid")
    await _audit(f"payroll.payment.{payload.status}", rid, user, request, new_value={"employee_id": payload.employee_id, "reference": payload.reference,
                                                                                    "amount": it["net"], "note": payload.note})
    return {**F.out(res), "duplicate": False}


@router.get("/runs/{rid}/payments")
async def list_payments(rid: str, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    return [F.out(p) for p in await get_db().payroll_payments.find({"tenant_id": user["tenant_id"], "run_id": rid}).to_list(5000)]


# ---------------- reports ----------------
@router.get("/reports/summary")
async def summary(period_key: str, user: dict = Depends(require_permission(P_PAYROLL_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    runs = await db.payroll_runs.find({"tenant_id": tid, "period_key": period_key, "status": "finalized"}).to_list(50)
    comp, tot = {}, {"gross": 0, "deductions": 0, "net": 0, "employer": 0, "employees": set()}
    for r in runs:
        for i in r["items"]:
            tot["employees"].add(i["employee_id"])
            for k, arr in (("earning", i["earnings"]), ("deduction", i["deductions"]), ("employer", i["employer_contributions"])):
                for x in arr:
                    c = comp.setdefault(f"{k}:{x['code']}", {"kind": k, "code": x["code"], "name": x["name"], "amount": 0})
                    c["amount"] += x["amount"]
            tot["gross"] += i["gross"]; tot["deductions"] += i["total_deductions"]; tot["net"] += i["net"]
            tot["employer"] += sum(x["amount"] for x in i["employer_contributions"])
    pays = await db.payroll_payments.find({"tenant_id": tid, "run_id": {"$in": [str(r["_id"]) for r in runs]}}).to_list(5000)
    return {"period_key": period_key, "runs": [_run_out(r) for r in runs], "components": sorted(comp.values(), key=lambda c: (c["kind"], c["code"])),
            "totals": {**tot, "employees": len(tot["employees"])}, "paid": sum(1 for p in pays if p["status"] == "paid"),
            "failed": sum(1 for p in pays if p["status"] == "failed")}
