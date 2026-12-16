"""Fees billing (Prompt 8, phases 2-3): demand generation, late fees, offline payments, allocation, receipts, reversal."""
import io
import uuid

from bson import ObjectId
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_FEES_COLLECT, P_FEES_DEMAND_GENERATE, P_FEES_PAYMENT_REVERSE, P_FEES_VIEW
from app.services import fee_posting as P
from app.services import fees as F
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/fees", tags=["fees"])
REF_REQUIRED = {"cheque", "demand_draft", "bank_transfer", "upi", "card_pos"}


# ---------------- demand generation ----------------
class GenerateIn(BaseModel):
    academic_year_id: str
    up_to_date: str | None = None
    class_id: str | None = None
    section_id: str | None = None
    student_ids: list[str] | None = None
    dry_run: bool = False
    preview_token: str | None = None


PREVIEW_TTL_MIN = 60


def _signature(payload: GenerateIn, rows: list) -> str:
    import hashlib, json
    f = {k: getattr(payload, k) for k in ("academic_year_id", "up_to_date", "class_id", "section_id")}
    f["student_ids"] = sorted(payload.student_ids) if payload.student_ids is not None else None
    lines = sorted((d["student_id"], d["fee_head_id"], d["period_key"], d["gross"], d["discount"], d["enrollment_id"]) for _, d, _ in rows)
    return hashlib.sha256(json.dumps([f, lines]).encode()).hexdigest()


def _ms_row(s: dict, head_name: str, p: dict, ms: dict, status: str) -> dict:
    return {"student_id": s.get("id"), "student_name": _name(s), "admission_number": s.get("admission_number"), "fee_head_name": head_name,
            "period_label": p["label"], "due_date": p["due_date"], "period_start": p["start"], "period_end": p["end"], "status": status,
            **{k: ms.get(k) for k in ("policy", "policy_label", "source", "source_label", "effective_date", "original", "reduction",
                                      "amount", "rule", "formula")}}


async def _students(db, tid, ids):
    return {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "_id": {"$in": [ObjectId(x) for x in ids]}}).to_list(50000)}


def _name(s: dict) -> str:
    return " ".join(x for x in [s.get("first_name"), s.get("last_name")] if x)


@router.post("/demands/generate")
async def generate_demands(payload: GenerateIn, request: Request, user: dict = Depends(require_permission(P_FEES_DEMAND_GENERATE))):
    db, tid, yid = get_db(), user["tenant_id"], payload.academic_year_id
    st = await F.get_settings(db, tid)
    if not st["currency"]:
        F.err(409, "currency_required", "Choose the school's currency in Fee settings before issuing demands")
    items, skipped = await F.expected_items(db, tid, yid, payload.student_ids)
    up_to = F.parse_date(payload.up_to_date).isoformat() if payload.up_to_date else None
    items = [i for i in items if (not up_to or i["period"]["due_date"] <= up_to)
             and (not payload.class_id or i["enrollment"].get("class_id") == payload.class_id)
             and (not payload.section_id or i["enrollment"].get("section_id") == payload.section_id)]
    sids = sorted({i["student_id"] for i in items})
    studs = await _students(db, tid, sids)
    ranks = await F.sibling_ranks(db, tid, yid, st["sibling"], sids)
    concs: dict[str, list] = {}
    for c in await db.fee_concessions.find({"tenant_id": tid, "academic_year_id": yid, "status": "approved", "student_id": {"$in": sids}}).to_list(20000):
        concs.setdefault(c["student_id"], []).append(F.out(c))
    run_id = str(uuid.uuid4())
    created, existing, repaired, total, preview, seen = 0, 0, 0, 0, [], set()
    excluded = [x for x in skipped if x["reason"] == "mid_session_excluded" and (not up_to or x["period"]["due_date"] <= up_to)]
    review = [x for x in skipped if x["reason"] == "joining_date_unconfirmed"]
    skipped = [x for x in skipped if x["reason"] not in ("mid_session_excluded", "joining_date_unconfirmed")]
    studs.update(await _students(db, tid, sorted({x["student_id"] for x in excluded + review} - set(studs))))
    for k, s in studs.items():
        s["id"] = k
    rows = []
    for it in items:
        head, enr, p, sid = it["head"], it["enrollment"], it["period"], it["student_id"]
        hid = str(head["_id"])
        key = (sid, hid, p["key"])
        if key in seen:
            skipped.append({"student_id": sid, "fee_head_id": hid, "period_key": p["key"], "reason": "fee_head_billed_twice_in_setup"}); continue
        seen.add(key)
        pool = list(concs.get(sid, []))
        sib = F.sibling_concession(st["sibling"], ranks.get(sid))
        if sib:
            pool.append(sib)
        discount, lines = F.compute_discount(it["gross"], hid, p["due_date"], pool)
        s = studs.get(sid, {})
        did = ObjectId()
        doc = {"_id": did, "tenant_id": tid, "academic_year_id": yid, "student_id": sid, "enrollment_id": str(enr["_id"]),
               "family_id": s.get("family_id"), "class_id": enr.get("class_id"), "section_id": enr.get("section_id"),
               "class_name": enr.get("class_name"), "section_name": enr.get("section"), "student_name": _name(s),
               "admission_number": s.get("admission_number"), "fee_head_id": hid, "fee_head_name": head["name"],
               "fee_head_code": head["code"], "category": head.get("category"), "source": it["source"], "source_id": it["source_id"],
               "service": it.get("service"), "period_key": p["key"], "period_label": p["label"], "due_date": p["due_date"],
               "gross": it["gross"], "discount": discount, "discount_lines": lines, "late_fee": 0, "adjustment_total": 0,
               "net": it["gross"] - discount, "paid": 0, "outstanding": it["gross"] - discount, "currency": st["currency"],
               "mid_session": it.get("mid_session"), "generation_run_id": run_id, "created_at": F.now(), "created_by": user["id"]}
        doc["status"] = F.demand_status(doc)
        base = {"student_id": sid, "academic_year_id": yid, "enrollment_id": doc["enrollment_id"], "family_id": doc["family_id"],
                "demand_id": str(did), "fee_head_id": hid, "entry_date": p["due_date"]}
        doc["posting_ops"] = [P.op(f"dem:{did}:charge", P.ledger_entry(user, **base, entry_type="demand", debit=doc["gross"],
                                                                     description=f"{head['name']} \u2014 {p['label']}"))]
        doc["posting_ops"] += [P.op(f"dem:{did}:conc:{i}", P.ledger_entry(user, **base, entry_type="concession", credit=ln["amount"], ref_id=ln.get("concession_id"),
                                                                         description=f"{ln['name']} on {head['name']} \u2014 {p['label']}"))
                               for i, ln in enumerate(lines)]
        ident = {"tenant_id": tid, "academic_year_id": yid, "student_id": sid, "fee_head_id": hid, "period_key": p["key"]}
        rows.append((it, doc, ident))
    sig = _signature(payload, rows)
    if not payload.dry_run:
        pv = await db.fee_generation_previews.find_one({"tenant_id": tid, "token": payload.preview_token or "-"})
        if not pv or F.now() - pv["created_at"].replace(tzinfo=F.now().tzinfo) > __import__("datetime").timedelta(minutes=PREVIEW_TTL_MIN):
            F.err(409, "preview_required", "Preview the demands first, review the calculation, then issue from that preview")
        if pv["signature"] != sig:
            F.err(409, "preview_outdated", "Fee setup, enrollments or filters changed since this preview. Preview again before issuing.")
        if rows and not st["currency_locked"]:
            await db.fee_settings.update_one({"tenant_id": tid}, {"$set": {"currency_locked": True}})
    mid_rows, differs = [], []
    for x in excluded:
        mid_rows.append(_ms_row(studs.get(x["student_id"], {}), x["fee_head_name"], x["period"], x["mid_session"], "excluded"))
    for it, doc, ident in rows:
        p = it["period"]
        if payload.dry_run:
            prior = await db.fee_demands.find_one(ident, {"gross": 1})
            if prior:
                existing += 1
                if prior["gross"] != doc["gross"]:
                    differs.append({"student_name": doc["student_name"], "admission_number": doc["admission_number"], "fee_head_name": doc["fee_head_name"],
                                    "period_label": doc["period_label"], "issued_gross": prior["gross"], "calculated_gross": doc["gross"],
                                    "demand_id": str(prior["_id"])})
            else:
                created += 1; total += doc["net"]
                if len(preview) < 200:
                    preview.append({k: doc[k] for k in ("student_name", "fee_head_name", "period_label", "due_date", "gross", "discount", "net")})
            if it.get("mid_session"):
                row = _ms_row(studs.get(doc["student_id"], {}), doc["fee_head_name"], p, it["mid_session"], "issued" if prior else "new")
                mid_rows.append({**row, "issued_amount": prior["gross"] if prior else None})
            continue
        did = doc["_id"]
        try:
            res = await db.fee_demands.update_one(ident, {"$setOnInsert": doc}, upsert=True)
        except DuplicateKeyError:
            res = None
        if not res or not res.upserted_id:
            existing += 1
            prior = await db.fee_demands.find_one({**ident, "posting_ops.posted": False}, {"_id": 1})
            if prior:
                repaired += await P.flush_ledger(db, "fee_demands", prior["_id"])
            continue
        created += 1; total += doc["net"]
        P.fault("demand.after_insert")
        await P.flush_ledger(db, "fee_demands", did)
    summary = {"run_id": run_id, "dry_run": payload.dry_run, "created": created, "already_issued": existing, "ledger_repaired": repaired, "skipped": skipped,
               "total_net": total, "currency": st["currency"], "students": len(sids)}
    if payload.dry_run:
        token = uuid.uuid4().hex
        await db.fee_generation_previews.insert_one({"tenant_id": tid, "token": token, "signature": sig, "academic_year_id": yid,
                                                     "filters": payload.model_dump(exclude={"preview_token"}), "created_by": user["id"], "created_at": F.now()})
        mid_rows.sort(key=lambda r: (r["student_name"], r["fee_head_name"], r["due_date"]))
        return {**summary, "preview": preview, "preview_token": token, "mid_session": mid_rows[:1000], "issued_differs": differs[:500],
                "review": [{"student_id": x["student_id"], "student_name": _name(studs.get(x["student_id"], {})), "enrollment_id": x["enrollment_id"],
                            "recorded_start": x["recorded_start"], "message": x["message"]} for x in review],
                "mid_session_settings": st["mid_session"]}
    if not payload.dry_run:
        await db.fee_generation_runs.insert_one({**summary, "tenant_id": tid, "academic_year_id": yid, "up_to_date": up_to,
                                                 "filters": payload.model_dump(), "created_at": F.now(), "created_by": user["id"]})
        await log_event(action="fees.demands.generate", resource="fee_generation_run", resource_id=run_id, tenant_id=tid, actor=user,
                        request=request, new_value=payload.model_dump(), metadata={k: summary[k] for k in ("created", "already_issued", "total_net")}
                        | {"mid_session_lines": sum(1 for it, _, _ in rows if it.get("mid_session"))})
    return {**summary, "preview": preview}


@router.get("/demands")
async def list_demands(academic_year_id: str, student_id: str | None = None, family_id: str | None = None, status: str | None = None,
                       user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if student_id: q["student_id"] = student_id
    if family_id: q["family_id"] = family_id
    if status == "open": q["status"] = {"$in": ["due", "partially_paid"]}
    elif status: q["status"] = status
    return [F.out(d) for d in await get_db().fee_demands.find(q).sort([("due_date", 1), ("fee_head_name", 1)]).to_list(20000)]


@router.get("/generation-runs")
async def list_runs(academic_year_id: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    return [F.out(r) for r in await get_db().fee_generation_runs.find(
        {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}).sort("created_at", -1).to_list(50)]


# ---------------- late fees ----------------
class LateIn(BaseModel):
    academic_year_id: str
    as_of: str


@router.post("/late-fees/apply")
async def apply_late_fees(payload: LateIn, request: Request, user: dict = Depends(require_permission(P_FEES_DEMAND_GENERATE))):
    db, tid = get_db(), user["tenant_id"]
    as_of = F.parse_date(payload.as_of).isoformat()
    if as_of > await F.school_today(db, tid):
        F.err(422, "future_date", "Late fees cannot be charged for a future date")
    st = await F.get_settings(db, tid)
    heads = {str(h["_id"]): h for h in await db.fee_heads.find({"tenant_id": tid}).to_list(2000)}
    charged, total = 0, 0
    for d in await db.fee_demands.find({"tenant_id": tid, "academic_year_id": payload.academic_year_id,
                                        "status": {"$in": ["due", "partially_paid"]}, "due_date": {"$lt": as_of}}).to_list(50000):
        rule = (heads.get(d["fee_head_id"]) or {}).get("late_fee") or st["default_late_fee"]
        delta = F.late_fee_target(rule, d, as_of) - d["late_fee"]
        if delta <= 0:
            continue
        led = P.ledger_entry(user, student_id=d["student_id"], academic_year_id=d["academic_year_id"], enrollment_id=d["enrollment_id"],
                             family_id=d.get("family_id"), entry_type="late_fee", debit=delta, demand_id=str(d["_id"]), fee_head_id=d["fee_head_id"],
                             entry_date=as_of, description=f"Late fee on {d['fee_head_name']} \u2014 {d['period_label']} (as of {as_of})")
        st_ = await P.apply_op(db, tid, d["_id"], f"late:{d['_id']}:{d['late_fee'] + delta}", net_delta=delta, fields={"late_fee": delta},
                               match={"late_fee": d["late_fee"]}, ledger=led)
        if st_ != "applied":
            continue
        charged += 1; total += delta
        P.fault("late_fee.after_item")
    await log_event(action="fees.late_fees.apply", resource="fee_demand", resource_id=payload.academic_year_id, tenant_id=tid, actor=user,
                    request=request, new_value=payload.model_dump(), metadata={"demands_charged": charged, "total": total})
    return {"demands_charged": charged, "total_late_fee": total, "as_of": as_of}


# ---------------- payments ----------------
class AllocIn(BaseModel):
    demand_id: str
    amount: int = Field(gt=0)


class PaymentIn(BaseModel):
    student_id: str
    academic_year_id: str
    amount: int = Field(gt=0)
    method: str
    payment_date: str
    reference_no: str | None = Field(None, max_length=60)
    payer_name: str | None = Field(None, max_length=120)
    notes: str | None = Field(None, max_length=500)
    collected_by_user_id: str | None = None
    allocations: list[AllocIn] = Field(default_factory=list)
    auto_allocate: bool = False
    idempotency_key: str = Field(min_length=8, max_length=80)


async def _plan_allocations(db, tid, student_id, yid, amount, allocations: list[AllocIn], auto: bool) -> list[dict]:
    if allocations and auto:
        F.err(422, "allocation_conflict", "Choose demands or auto-allocate, not both")
    open_ds = await db.fee_demands.find({"tenant_id": tid, "student_id": student_id, "academic_year_id": yid,
                                         "status": {"$in": ["due", "partially_paid"]}}).sort([("due_date", 1), ("fee_head_name", 1)]).to_list(5000)
    by_id = {str(d["_id"]): d for d in open_ds}
    plan, left = [], amount
    if auto:
        for d in open_ds:
            if left <= 0: break
            a = min(left, d["outstanding"])
            plan.append({"demand": d, "amount": a}); left -= a
        return plan
    seen = set()
    for a in allocations:
        d = by_id.get(a.demand_id)
        if not d or a.demand_id in seen:
            F.err(422, "invalid_allocation", "Each allocation must be an open demand of this student, listed once")
        if a.amount > d["outstanding"]:
            F.err(422, "over_allocation", f"{d['fee_head_name']} {d['period_label']}: only {F.money(d['outstanding'], d.get('currency'))} is outstanding")
        seen.add(a.demand_id); plan.append({"demand": d, "amount": a.amount})
    if sum(p["amount"] for p in plan) > amount:
        F.err(422, "over_allocation", "Allocations add up to more than the amount received")
    return plan


def _plan_items(plan: list[dict]) -> list[dict]:
    return [{"demand_id": str(p["demand"]["_id"]), "amount": p["amount"], "fee_head_id": p["demand"]["fee_head_id"],
             "fee_head_name": p["demand"]["fee_head_name"], "period_label": p["demand"]["period_label"]} for p in plan if p["amount"] > 0]


async def record_payment(db, user: dict, p: PaymentIn, group_id: str | None = None, request: Request | None = None) -> dict:
    tid = user["tenant_id"]
    dup = await db.fee_payments.find_one({"tenant_id": tid, "idempotency_key": p.idempotency_key})
    if dup:
        return {**F.out(await P.post_payment(db, tid, dup, on_conflict="advance")), "duplicate": True}
    st = await F.get_settings(db, tid)
    if not st["currency"]:
        F.err(409, "currency_required", "Choose the school's currency in Fee settings first")
    if p.method not in F.METHODS:
        F.err(422, "invalid_method", f"Method must be one of {', '.join(F.METHODS)}")
    if p.method in REF_REQUIRED and not (p.reference_no or "").strip():
        F.err(422, "reference_required", "A reference number is required for this payment method")
    pdate = F.parse_date(p.payment_date).isoformat()
    if pdate > await F.school_today(db, tid):
        F.err(422, "future_date", "Payment date cannot be in the future")
    stud = await db.students.find_one({"_id": F.oid(p.student_id), "tenant_id": tid})
    if not stud:
        F.err(404, "not_found", "Student not found")
    enr = (await F.year_enrollments(db, tid, p.academic_year_id, [p.student_id], active_only=False)).get(p.student_id)
    if not enr:
        F.err(422, "not_enrolled", "Student has no enrollment in this academic year")
    collector = user
    if p.collected_by_user_id and p.collected_by_user_id != user["id"]:
        collector = await db.users.find_one({"_id": F.oid(p.collected_by_user_id), "tenant_id": tid, "status": "active"})
        if not collector:
            F.err(422, "invalid_collector", "Collector must be an active staff user of this school")
        collector = {"id": str(collector["_id"]), "full_name": collector.get("full_name")}
    plan = await _plan_allocations(db, tid, p.student_id, p.academic_year_id, p.amount, p.allocations, p.auto_allocate)
    doc = {"tenant_id": tid, "academic_year_id": p.academic_year_id, "student_id": p.student_id, "enrollment_id": str(enr["_id"]),
           "family_id": stud.get("family_id"), "student_name": _name(stud), "admission_number": stud.get("admission_number"),
           "class_name": enr.get("class_name"), "section_name": enr.get("section"), "amount": p.amount, "currency": st["currency"],
           "method": p.method, "payment_date": pdate, "reference_no": (p.reference_no or "").strip() or None, "payer_name": p.payer_name,
           "notes": p.notes, "collected_by": collector["id"], "collected_by_name": collector.get("full_name"),
           "recorded_by": user["id"], "recorded_by_name": user.get("full_name"), "allocations": [], "unallocated": p.amount,
           "refunded_total": 0, "status": "posting", "plan": _plan_items(plan), "posting_ops": [], "receipt_no": None,
           "idempotency_key": p.idempotency_key, "group_id": group_id, "channel": "offline", "created_at": F.now()}
    try:
        doc["_id"] = (await db.fee_payments.insert_one(doc)).inserted_id
    except DuplicateKeyError:
        dup = await db.fee_payments.find_one({"tenant_id": tid, "idempotency_key": p.idempotency_key})
        return {**F.out(await P.post_payment(db, tid, dup, on_conflict="advance")), "duplicate": True}
    P.fault("payment.after_insert")
    final = await P.post_payment(db, tid, doc, on_conflict="fail")
    receipt, allocs = final["receipt_no"], final["allocations"]
    await log_event(action="fees.payment.record", resource="fee_payment", resource_id=str(doc["_id"]), tenant_id=tid, actor=user, request=request,
                    new_value={"receipt_no": receipt, "amount": p.amount, "method": p.method, "reference_no": doc["reference_no"],
                               "payment_date": pdate, "allocations": [{k: a[k] for k in ("demand_id", "amount")} for a in allocs]},
                    metadata={"student_id": p.student_id, "collected_by": collector["id"], "group_id": group_id})
    return {**F.out(final), "duplicate": False}


@router.post("/payments", status_code=201)
async def create_payment(payload: PaymentIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    return await record_payment(get_db(), user, payload, request=request)


@router.get("/payments")
async def list_payments(academic_year_id: str, student_id: str | None = None, family_id: str | None = None,
                        user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id, "status": {"$in": ["recorded", "reversed"]}}
    if student_id: q["student_id"] = student_id
    if family_id: q["family_id"] = family_id
    return [F.out(x) for x in await get_db().fee_payments.find(q).sort("created_at", -1).to_list(20000)]


async def _payment(db, tid, pid):
    doc = await db.fee_payments.find_one({"_id": F.oid(pid), "tenant_id": tid})
    if not doc:
        F.err(404, "not_found", "Payment not found")
    return doc


@router.get("/payments/{pid}")
async def get_payment(pid: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    return F.out(await _payment(get_db(), user["tenant_id"], pid))


class AllocateIn(BaseModel):
    allocations: list[AllocIn] = Field(default_factory=list)
    auto_allocate: bool = False


@router.post("/payments/{pid}/allocate")
async def allocate_advance(pid: str, payload: AllocateIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db, tid = get_db(), user["tenant_id"]
    pay = await _payment(db, tid, pid)
    key = f"adv:{uuid.uuid4().hex}"
    pay = await P.lock_payment(db, tid, pay["_id"], "allocate", key, user, guard={"unallocated": {"$gt": 0}})
    if not pay:
        F.err(409, "no_advance", "This payment has no unallocated advance, or another change to it is still being saved")
    try:
        plan = _plan_items(await _plan_allocations(db, tid, pay["student_id"], pay["academic_year_id"], pay["unallocated"],
                                                   payload.allocations, payload.auto_allocate))
        if not plan:
            F.err(422, "nothing_to_allocate", "No open demands to allocate to")
    except Exception:
        await P.release(db, pay["_id"], key)
        raise
    await P.set_plan(db, pay["_id"], key, {"items": plan})
    done = await P.run_payment_op(db, tid, await db.fee_payments.find_one({"_id": pay["_id"]}))
    await log_event(action="fees.payment.allocate", resource="fee_payment", resource_id=pid, tenant_id=tid, actor=user, request=request,
                    new_value={"allocations": [{k: a[k] for k in ("demand_id", "amount")} for a in plan]})
    return F.out(done)


class ReverseIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("/payments/{pid}/reverse")
async def reverse_payment(pid: str, payload: ReverseIn, request: Request, user: dict = Depends(require_permission(P_FEES_PAYMENT_REVERSE))):
    db, tid = get_db(), user["tenant_id"]
    pay = await _payment(db, tid, pid)
    if pay["status"] != "recorded":
        F.err(409, "invalid_state", "Only recorded payments can be reversed")
    if pay.get("channel") == "online":
        F.err(409, "online_payment", "Online payments were confirmed by the gateway and cannot be reversed; use a gateway refund instead")
    if await db.fee_refunds.count_documents({"tenant_id": tid, "payment_id": pid, "status": {"$in": ["requested", "approved", "processing", "gateway_pending"]}}):
        F.err(409, "has_refunds", "This payment has refunds; it cannot also be reversed")
    key = f"rev:{pid}"
    pay = await P.lock_payment(db, tid, pay["_id"], "reverse", key, user, guard={"refunded_total": 0})
    if not pay:
        F.err(409, "invalid_state", "This payment was already reversed or refunded, or another change to it is still being saved")
    items = [{k: a[k] for k in ("demand_id", "amount", "fee_head_name", "period_label")} for a in pay["allocations"] if a["amount"] > 0]
    await P.set_plan(db, pay["_id"], key, {"items": items, "reason": payload.reason})
    await P.run_payment_op(db, tid, await db.fee_payments.find_one({"_id": pay["_id"]}))
    await log_event(action="fees.payment.reverse", resource="fee_payment", resource_id=pid, tenant_id=tid, actor=user, request=request,
                    old_value={"status": "recorded"}, new_value={"status": "reversed", "reason": payload.reason},
                    metadata={"receipt_no": pay["receipt_no"], "amount": pay["amount"]})
    return F.out(await db.fee_payments.find_one({"_id": pay["_id"]}))


@router.get("/payments/{pid}/receipt.pdf")
async def receipt_pdf(pid: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    db, tid = get_db(), user["tenant_id"]
    pay = await _payment(db, tid, pid)
    if pay["status"] not in ("recorded", "reversed"):
        F.err(409, "invalid_state", "No receipt for this payment")
    tenant = await db.tenants.find_one({"_id": F.oid(tid)}) or {}
    cur = pay["currency"]; m = lambda v: F.money(v, cur)
    ss = getSampleStyleSheet(); buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A5, leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28, title=f"Receipt {pay['receipt_no']}")
    story = [Paragraph(f"<b>{tenant.get('name', 'School')}</b>", ss["Title"]),
             Paragraph(f"FEE RECEIPT \u2014 <b>{pay['receipt_no']}</b>" + (" &nbsp; <font color='red'><b>REVERSED</b></font>" if pay["status"] == "reversed" else ""), ss["Heading3"])]
    labels = {"upi": "UPI", "card_pos": "Card (POS)", "demand_draft": "Demand draft", "bank_transfer": "Bank transfer",
              "online": f"Online ({str(pay.get('provider') or '').title()})"}
    info = [["Student", f"{pay['student_name']} ({pay.get('admission_number') or '-'})"], ["Class", f"{pay.get('class_name') or '-'} {pay.get('section_name') or ''}"],
            ["Payment date", pay["payment_date"]], ["Method", labels.get(pay["method"], pay["method"].title()) + (f" \u2014 ref {pay['reference_no']}" if pay.get("reference_no") else "")],
            ["Paid by", pay.get("payer_name") or "-"], ["Collected by", pay.get("collected_by_name") or "-"]]
    story += [Table(info, colWidths=[90, 270], style=[("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 0), (0, -1), colors.grey)]), Spacer(1, 10)]
    rows = [["Fee", "Period", "Amount"]] + [[a["fee_head_name"], a["period_label"], m(a["amount"])] for a in pay["allocations"] if a["amount"] > 0]
    if pay["unallocated"] > 0:
        rows.append(["Advance (kept on account)", "", m(pay["unallocated"])])
    if pay.get("refunded_total"):
        rows.append(["Refunded later", "", "-" + m(pay["refunded_total"])])
    rows.append(["Total received", "", m(pay["amount"])])
    story.append(Table(rows, colWidths=[170, 100, 90], style=TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (2, 0), (2, -1), "RIGHT"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")])))
    if pay["status"] == "reversed":
        story += [Spacer(1, 8), Paragraph(f"Reversed on {pay['reversed_at'].date().isoformat()}: {pay.get('reversal_reason')}", ss["BodyText"])]
    how = ("Online payment confirmed by the payment gateway" if pay.get("channel") == "online" else "Offline payment recorded by the school")
    story += [Spacer(1, 14), Paragraph(f"{how}. This is a computer-generated receipt.", ss["Italic"])]
    doc.build(story)
    return StreamingResponse(io.BytesIO(buf.getvalue()), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{pay["receipt_no"]}.pdf"'})
