"""Fees accounts (Prompt 8, phases 3-5): student ledger, family view + collection, adjustments/waivers, refunds, reports."""
import csv
import io

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.v1.fee_billing_routes import AllocIn, PaymentIn, record_payment
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import (
    P_FEES_ADJUST, P_FEES_COLLECT, P_FEES_DISCOUNT_APPROVE, P_FEES_REFUND, P_FEES_REFUND_APPROVE, P_FEES_REPORT_VIEW, P_FEES_VIEW,
)
from app.services import fees as F
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/fees", tags=["fees"])
OPEN = ["due", "partially_paid"]


def _totals(demands: list[dict]) -> dict:
    keys = ("gross", "discount", "late_fee", "adjustment_total", "net", "paid", "outstanding")
    return {k: sum(d.get(k, 0) for d in demands) for k in keys}


# ---------------- student account ----------------
@router.get("/students/{sid}/account")
async def student_account(sid: str, academic_year_id: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    s = await db.students.find_one({"_id": F.oid(sid), "tenant_id": tid})
    if not s:
        F.err(404, "not_found", "Student not found")
    q = {"tenant_id": tid, "student_id": sid, "academic_year_id": academic_year_id}
    demands = [F.out(d) for d in await db.fee_demands.find(q).sort([("due_date", 1), ("fee_head_name", 1)]).to_list(5000)]
    payments = [F.out(p) for p in await db.fee_payments.find({**q, "status": {"$in": ["recorded", "reversed"]}}).sort("created_at", -1).to_list(2000)]
    ledger = [F.out(e) for e in await db.fee_ledger.find(q).sort([("entry_date", 1), ("created_at", 1)]).to_list(20000)]
    bal = 0
    for e in ledger:
        bal += e["debit"] - e["credit"]; e["balance"] = bal
    enr = (await F.year_enrollments(db, tid, academic_year_id, [sid], active_only=False)).get(sid)
    app = await db.admission_applications.find_one({"tenant_id": tid, "_id": F.oid(s["application_id"])}) if s.get("application_id") else None
    st = await F.get_settings(db, tid)
    advance = sum(p["unallocated"] for p in payments if p["status"] == "recorded")
    today = await F.school_today(db, tid)
    return {
        "student": {"id": sid, "name": " ".join(x for x in [s.get("first_name"), s.get("last_name")] if x), "admission_number": s.get("admission_number"),
                    "family_id": s.get("family_id"), "status": s.get("status")},
        "enrollment": F.out(enr) if enr else None, "currency": st["currency"],
        "demands": demands, "payments": payments, "ledger": ledger,
        "concessions": [F.out(c) for c in await db.fee_concessions.find(q).sort("created_at", -1).to_list(500)],
        "adjustments": [F.out(a) for a in await db.fee_adjustments.find(q).sort("created_at", -1).to_list(2000)],
        "refunds": [F.out(r) for r in await db.fee_refunds.find(q).sort("created_at", -1).to_list(2000)],
        "transport": [F.out(t) for t in await db.fee_transport_subscriptions.find(q).to_list(50)],
        "totals": {**_totals(demands), "advance": advance, "ledger_balance": bal,
                   "overdue": sum(d["outstanding"] for d in demands if d["status"] in OPEN and d["due_date"] < today)},
        "admission_fee_note": ({"fee_status": app.get("fee_status"), "reference": app.get("fee_reference"),
                                "note": "Admission-stage status only \u2014 not a recorded payment and not part of this ledger"} if app else None),
    }


# ---------------- family view ----------------
@router.get("/families/{fid}/account")
async def family_account(fid: str, academic_year_id: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    fam = await db.families.find_one({"_id": F.oid(fid), "tenant_id": tid})
    if not fam:
        F.err(404, "not_found", "Family not found")
    kids = await db.students.find({"tenant_id": tid, "family_id": fid}).sort("date_of_birth", 1).to_list(50)
    rows = []
    for k in kids:
        sid = str(k["_id"])
        ds = await db.fee_demands.find({"tenant_id": tid, "student_id": sid, "academic_year_id": academic_year_id}).sort("due_date", 1).to_list(5000)
        pays = await db.fee_payments.find({"tenant_id": tid, "student_id": sid, "academic_year_id": academic_year_id, "status": "recorded"}).to_list(2000)
        rows.append({"student_id": sid, "name": " ".join(x for x in [k.get("first_name"), k.get("last_name")] if x),
                     "admission_number": k.get("admission_number"), "class_name": k.get("class_name"), "section": k.get("section"),
                     "status": k.get("status"), "totals": {**_totals(ds), "advance": sum(p["unallocated"] for p in pays)},
                     "open_demands": [F.out(d) for d in ds if d["status"] in OPEN]})
    st = await F.get_settings(db, tid)
    combined = {k: sum(r["totals"][k] for r in rows) for k in ("net", "paid", "outstanding", "advance")}
    return {"family": {"id": fid, "family_name": fam.get("family_name")}, "currency": st["currency"], "students": rows, "totals": combined,
            "note": "Each payment is recorded against one student; family collection splits it into one receipt per student."}


class FamilyShare(BaseModel):
    student_id: str
    amount: int = Field(gt=0)
    allocations: list[AllocIn] = Field(default_factory=list)
    auto_allocate: bool = True


class FamilyPaymentIn(BaseModel):
    academic_year_id: str
    method: str
    payment_date: str
    reference_no: str | None = None
    payer_name: str | None = None
    notes: str | None = None
    shares: list[FamilyShare] = Field(min_length=1)
    idempotency_key: str = Field(min_length=8, max_length=60)


@router.post("/families/{fid}/payments", status_code=201)
async def family_payment(fid: str, payload: FamilyPaymentIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db, tid = get_db(), user["tenant_id"]
    if not await db.families.find_one({"_id": F.oid(fid), "tenant_id": tid}):
        F.err(404, "not_found", "Family not found")
    members = {str(s["_id"]) for s in await db.students.find({"tenant_id": tid, "family_id": fid}, {"_id": 1}).to_list(50)}
    if any(sh.student_id not in members for sh in payload.shares) or len({sh.student_id for sh in payload.shares}) != len(payload.shares):
        F.err(422, "invalid_share", "Each share must be a different student of this family")
    group = f"FAM-{payload.idempotency_key}"
    from app.api.v1.fee_billing_routes import REF_REQUIRED, _plan_allocations
    if payload.method in REF_REQUIRED and not (payload.reference_no or "").strip():
        F.err(422, "reference_required", "A reference number is required for this payment method")
    for sh in payload.shares:
        if not await db.fee_payments.find_one({"tenant_id": tid, "idempotency_key": f"{payload.idempotency_key}:{sh.student_id}"}):
            await _plan_allocations(db, tid, sh.student_id, payload.academic_year_id, sh.amount, sh.allocations, sh.auto_allocate and not sh.allocations)
    results = []
    for sh in payload.shares:
        p = PaymentIn(student_id=sh.student_id, academic_year_id=payload.academic_year_id, amount=sh.amount, method=payload.method,
                      payment_date=payload.payment_date, reference_no=payload.reference_no, payer_name=payload.payer_name, notes=payload.notes,
                      allocations=sh.allocations, auto_allocate=sh.auto_allocate and not sh.allocations,
                      idempotency_key=f"{payload.idempotency_key}:{sh.student_id}")
        results.append(await record_payment(db, user, p, group_id=group, request=request))
    return {"group_id": group, "payments": results, "total": sum(r["amount"] for r in results)}


# ---------------- adjustments / waivers ----------------
class AdjustmentIn(BaseModel):
    demand_id: str
    kind: str = Field(pattern="^(increase|decrease|waiver)$")
    amount: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=500)


class DecisionIn(BaseModel):
    note: str | None = Field(None, max_length=500)


async def _apply_adjustment(db, tid, user, adj: dict) -> None:
    sign = 1 if adj["kind"] == "increase" else -1
    d = await F.bump_demand(db, tid, F.oid(adj["demand_id"]), net_delta=sign * adj["amount"], fields={"adjustment_total": sign * adj["amount"]},
                            require_outstanding=None if sign > 0 else adj["amount"])
    if not d:
        await db.fee_adjustments.update_one({"_id": adj["_id"]}, {"$set": {"status": "failed", "failure": "outstanding_changed"}})
        F.err(409, "demand_changed", "The demand's outstanding amount is now lower than this adjustment. Nothing was changed.")
    await db.fee_adjustments.update_one({"_id": adj["_id"]}, {"$set": {"status": "applied", "applied_at": F.now()}})
    await F.post_ledger(db, tid, user, student_id=d["student_id"], academic_year_id=d["academic_year_id"], enrollment_id=d["enrollment_id"],
                        family_id=d.get("family_id"), entry_type="waiver" if adj["kind"] == "waiver" else "adjustment",
                        debit=adj["amount"] if sign > 0 else 0, credit=adj["amount"] if sign < 0 else 0, demand_id=adj["demand_id"],
                        ref_id=str(adj["_id"]), fee_head_id=d["fee_head_id"],
                        description=f"{adj['kind'].title()} on {d['fee_head_name']} \u2014 {d['period_label']}: {adj['reason']}")


@router.post("/adjustments", status_code=201)
async def create_adjustment(payload: AdjustmentIn, request: Request, user: dict = Depends(require_permission(P_FEES_ADJUST))):
    db, tid = get_db(), user["tenant_id"]
    d = await db.fee_demands.find_one({"_id": F.oid(payload.demand_id), "tenant_id": tid})
    if not d:
        F.err(404, "not_found", "Demand not found")
    if payload.kind != "increase" and payload.amount > d["outstanding"]:
        F.err(422, "exceeds_outstanding", "A decrease or waiver cannot exceed the outstanding amount. Refund paid money instead.")
    st = await F.get_settings(db, tid)
    pending = payload.kind != "increase" and F.needs_approval(st, payload.amount)
    adj = {**payload.model_dump(), "tenant_id": tid, "student_id": d["student_id"], "academic_year_id": d["academic_year_id"],
           "enrollment_id": d["enrollment_id"], "fee_head_name": d["fee_head_name"], "period_label": d["period_label"],
           "status": "pending" if pending else "approved", "requested_by": user["id"], "requested_by_name": user.get("full_name"),
           "approved_by": None if pending else user["id"], "approval_basis": "needs_approval" if pending else
           ("increase" if payload.kind == "increase" else "within_limit"), "created_at": F.now()}
    adj["_id"] = (await db.fee_adjustments.insert_one(adj)).inserted_id
    if not pending:
        await _apply_adjustment(db, tid, user, adj)
    await log_event(action=f"fees.{payload.kind}.request", resource="fee_adjustment", resource_id=str(adj["_id"]), tenant_id=tid, actor=user,
                    request=request, new_value=payload.model_dump(), metadata={"status": adj["status"] if pending else "applied",
                                                                               "threshold": st["approval_threshold"]})
    return F.out(await db.fee_adjustments.find_one({"_id": adj["_id"]}))


@router.get("/adjustments")
async def list_adjustments(academic_year_id: str, status: str | None = None, user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if status: q["status"] = status
    return [F.out(a) for a in await get_db().fee_adjustments.find(q).sort("created_at", -1).to_list(5000)]


@router.post("/adjustments/{aid}/{action}")
async def decide_adjustment(aid: str, action: str, payload: DecisionIn, request: Request,
                            user: dict = Depends(require_permission(P_FEES_DISCOUNT_APPROVE))):
    if action not in ("approve", "reject"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    adj = await db.fee_adjustments.find_one({"_id": F.oid(aid), "tenant_id": tid})
    if not adj:
        F.err(404, "not_found", "Adjustment not found")
    if adj["status"] != "pending":
        F.err(409, "invalid_state", "Only pending requests can be decided")
    F.assert_approver(await F.get_settings(db, tid), user, adj["requested_by"], adj["kind"])
    new = "approved" if action == "approve" else "rejected"
    res = await db.fee_adjustments.update_one({"_id": adj["_id"], "status": "pending"}, {"$set": {
        "status": new, "approved_by" if new == "approved" else "rejected_by": user["id"], "decided_by_name": user.get("full_name"),
        "decided_at": F.now(), "decision_note": payload.note}})
    if not res.modified_count:
        F.err(409, "invalid_state", "Already decided")
    if new == "approved":
        await _apply_adjustment(db, tid, user, adj)
    await log_event(action=f"fees.{adj['kind']}.{action}", resource="fee_adjustment", resource_id=aid, tenant_id=tid, actor=user, request=request,
                    old_value={"status": "pending"}, new_value={"status": new, "note": payload.note}, metadata={"requested_by": adj["requested_by"]})
    return F.out(await db.fee_adjustments.find_one({"_id": adj["_id"]}))


# ---------------- refunds ----------------
class RefundIn(BaseModel):
    payment_id: str
    amount: int = Field(gt=0)
    method: str
    reason: str = Field(min_length=5, max_length=500)
    refund_date: str
    reference_no: str | None = Field(None, max_length=60)


@router.post("/refunds", status_code=201)
async def request_refund(payload: RefundIn, request: Request, user: dict = Depends(require_permission(P_FEES_REFUND))):
    db, tid = get_db(), user["tenant_id"]
    pay = await db.fee_payments.find_one({"_id": F.oid(payload.payment_id), "tenant_id": tid})
    if not pay:
        F.err(404, "not_found", "Payment not found")
    if pay["status"] != "recorded":
        F.err(409, "invalid_state", "Only recorded (not reversed) payments can be refunded")
    if payload.method not in F.REFUND_METHODS:
        F.err(422, "invalid_method", f"Refund method must be one of {', '.join(F.REFUND_METHODS)}")
    F.parse_date(payload.refund_date)
    pending = sum(r["amount"] for r in await db.fee_refunds.find({"tenant_id": tid, "payment_id": payload.payment_id, "status": "requested"}).to_list(100))
    available = pay["amount"] - pay.get("refunded_total", 0) - pending
    if payload.amount > available:
        F.err(422, "exceeds_refundable", f"At most {F.money(available, pay['currency'])} can still be refunded from this payment")
    doc = {**payload.model_dump(), "refund_date": F.parse_date(payload.refund_date).isoformat(), "tenant_id": tid,
           "student_id": pay["student_id"], "academic_year_id": pay["academic_year_id"], "enrollment_id": pay["enrollment_id"],
           "receipt_no": pay["receipt_no"], "currency": pay["currency"], "status": "requested", "requested_by": user["id"],
           "requested_by_name": user.get("full_name"), "created_at": F.now()}
    doc["_id"] = (await db.fee_refunds.insert_one(doc)).inserted_id
    await log_event(action="fees.refund.request", resource="fee_refund", resource_id=str(doc["_id"]), tenant_id=tid, actor=user, request=request,
                    new_value=payload.model_dump(), metadata={"receipt_no": pay["receipt_no"]})
    return F.out(doc)


@router.get("/refunds")
async def list_refunds(academic_year_id: str, status: str | None = None, user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if status: q["status"] = status
    return [F.out(r) for r in await get_db().fee_refunds.find(q).sort("created_at", -1).to_list(5000)]


@router.post("/refunds/{rid}/{action}")
async def decide_refund(rid: str, action: str, payload: DecisionIn, request: Request, user: dict = Depends(require_permission(P_FEES_REFUND_APPROVE))):
    if action not in ("approve", "reject"):
        F.err(404, "not_found", "Unknown action")
    db, tid = get_db(), user["tenant_id"]
    r = await db.fee_refunds.find_one({"_id": F.oid(rid), "tenant_id": tid})
    if not r:
        F.err(404, "not_found", "Refund not found")
    if r["status"] != "requested":
        F.err(409, "invalid_state", "Only requested refunds can be decided")
    if r["requested_by"] == user["id"]:
        F.err(403, "same_person", "The person who requested this refund cannot approve it")
    if action == "reject":
        await db.fee_refunds.update_one({"_id": r["_id"], "status": "requested"}, {"$set": {
            "status": "rejected", "decided_by": user["id"], "decided_by_name": user.get("full_name"), "decided_at": F.now(), "decision_note": payload.note}})
        await log_event(action="fees.refund.reject", resource="fee_refund", resource_id=rid, tenant_id=tid, actor=user, request=request,
                        new_value={"note": payload.note})
        return F.out(await db.fee_refunds.find_one({"_id": r["_id"]}))
    claim = await db.fee_refunds.update_one({"_id": r["_id"], "status": "requested"}, {"$set": {"status": "processing"}})
    if not claim.modified_count:
        F.err(409, "invalid_state", "Already decided")
    pay = await db.fee_payments.find_one({"_id": F.oid(r["payment_id"]), "tenant_id": tid})
    if pay["status"] != "recorded" or r["amount"] > pay["amount"] - pay.get("refunded_total", 0):
        await db.fee_refunds.update_one({"_id": r["_id"]}, {"$set": {"status": "requested"}})
        F.err(409, "payment_changed", "The payment was reversed or already refunded")
    from_adv = min(r["amount"], pay["unallocated"])
    left, released, allocs = r["amount"] - from_adv, [], list(pay["allocations"])
    for a in reversed(allocs):
        if left <= 0: break
        take = min(left, a["amount"])
        if take <= 0: continue
        await F.bump_demand(db, tid, F.oid(a["demand_id"]), paid_delta=-take)
        a["amount"] -= take; left -= take
        released.append({"demand_id": a["demand_id"], "amount": take, "fee_head_name": a["fee_head_name"], "period_label": a["period_label"]})
    await db.fee_payments.update_one({"_id": pay["_id"]}, {"$set": {"allocations": allocs},
                                                          "$inc": {"unallocated": -from_adv, "refunded_total": r["amount"]}})
    await db.fee_refunds.update_one({"_id": r["_id"]}, {"$set": {"status": "approved", "approved_by": user["id"], "approved_by_name": user.get("full_name"),
                                                                "approved_at": F.now(), "decision_note": payload.note, "from_advance": from_adv,
                                                                "released_allocations": released}})
    await F.post_ledger(db, tid, user, student_id=r["student_id"], academic_year_id=r["academic_year_id"], enrollment_id=r["enrollment_id"],
                        family_id=pay.get("family_id"), entry_type="refund", debit=r["amount"], payment_id=r["payment_id"], ref_id=rid,
                        entry_date=r["refund_date"], description=f"Refund from {r['receipt_no']} by {r['method']}: {r['reason']}")
    await log_event(action="fees.refund.approve", resource="fee_refund", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    new_value={"amount": r["amount"], "method": r["method"], "refund_date": r["refund_date"], "note": payload.note},
                    metadata={"requested_by": r["requested_by"], "payment_id": r["payment_id"], "from_advance": from_adv, "released": released})
    return F.out(await db.fee_refunds.find_one({"_id": r["_id"]}))


# ---------------- reports ----------------
def _csv(rows: list[dict], cols: list[str], name: str):
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, "") for c in cols])
    return StreamingResponse(io.BytesIO(buf.getvalue().encode()), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.get("/reports/dues")
async def dues_report(academic_year_id: str, class_id: str | None = None, section_id: str | None = None, student_id: str | None = None,
                      family_id: str | None = None, fee_head_id: str | None = None, status: str | None = None, format: str = "json",
                      user: dict = Depends(require_permission(P_FEES_REPORT_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    for k, v in (("class_id", class_id), ("section_id", section_id), ("student_id", student_id), ("family_id", family_id), ("fee_head_id", fee_head_id)):
        if v: q[k] = v
    today = await F.school_today(get_db(), user["tenant_id"])
    if status == "open": q["status"] = {"$in": OPEN}
    elif status == "overdue": q.update({"status": {"$in": OPEN}, "due_date": {"$lt": today}})
    elif status: q["status"] = status
    rows = [F.out(d) for d in await get_db().fee_demands.find(q).sort([("class_name", 1), ("student_name", 1), ("due_date", 1)]).to_list(50000)]
    for r in rows:
        r["overdue"] = r["status"] in OPEN and r["due_date"] < today
    if format == "csv":
        return _csv(rows, ["student_name", "admission_number", "class_name", "section_name", "fee_head_name", "period_label", "due_date",
                           "gross", "discount", "late_fee", "adjustment_total", "net", "paid", "outstanding", "status"], "dues")
    by_head, by_class = {}, {}
    for r in rows:
        for bucket, key in ((by_head, r["fee_head_name"]), (by_class, f"{r.get('class_name') or '-'} {r.get('section_name') or ''}".strip())):
            b = bucket.setdefault(key, {"net": 0, "paid": 0, "outstanding": 0})
            for k in b: b[k] += r[k]
    st = await F.get_settings(get_db(), user["tenant_id"])
    return {"currency": st["currency"], "rows": rows, "totals": _totals(rows), "by_fee_head": by_head, "by_class": by_class,
            "students_with_dues": len({r["student_id"] for r in rows if r["outstanding"] > 0})}


@router.get("/reports/collections")
async def collections_report(academic_year_id: str, from_date: str | None = None, to_date: str | None = None, method: str | None = None,
                             class_id: str | None = None, section_id: str | None = None, student_id: str | None = None, family_id: str | None = None,
                             fee_head_id: str | None = None, status: str | None = None, format: str = "json",
                             user: dict = Depends(require_permission(P_FEES_REPORT_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    q = {"tenant_id": tid, "academic_year_id": academic_year_id, "status": status if status in ("recorded", "reversed") else {"$in": ["recorded", "reversed"]}}
    if from_date or to_date:
        q["payment_date"] = {**({"$gte": F.parse_date(from_date).isoformat()} if from_date else {}), **({"$lte": F.parse_date(to_date).isoformat()} if to_date else {})}
    for k, v in (("method", method), ("student_id", student_id), ("family_id", family_id)):
        if v: q[k] = v
    if class_id or section_id:
        q["enrollment_id"] = {"$in": [str(e["_id"]) for e in (await F.year_enrollments(db, tid, academic_year_id, active_only=False)).values()
                                         if (not class_id or e.get("class_id") == class_id) and (not section_id or e.get("section_id") == section_id)]}
    if fee_head_id:
        q["allocations.fee_head_id"] = fee_head_id
    rows = [F.out(p) for p in await db.fee_payments.find(q).sort([("payment_date", 1), ("receipt_no", 1)]).to_list(50000)]
    by_method, by_head, total, unalloc, refunded = {}, {}, 0, 0, 0
    for r in rows:
        r["allocated"] = sum(a["amount"] for a in r["allocations"])
        if r["status"] != "recorded":
            continue
        total += r["amount"]; unalloc += r["unallocated"]; refunded += r.get("refunded_total", 0)
        by_method[r["method"]] = by_method.get(r["method"], 0) + r["amount"]
        for a in r["allocations"]:
            if not fee_head_id or a["fee_head_id"] == fee_head_id:
                by_head[a["fee_head_name"]] = by_head.get(a["fee_head_name"], 0) + a["amount"]
    if format == "csv":
        return _csv(rows, ["receipt_no", "payment_date", "student_name", "admission_number", "class_name", "section_name", "method", "reference_no",
                           "amount", "allocated", "unallocated", "refunded_total", "status", "collected_by_name"], "collections")
    st = await F.get_settings(db, tid)
    return {"currency": st["currency"], "rows": rows, "totals": {"received": total, "advance": unalloc, "refunded": refunded,
                                                                  "reversed": sum(r["amount"] for r in rows if r["status"] == "reversed")},
            "by_method": by_method, "by_fee_head": by_head}
