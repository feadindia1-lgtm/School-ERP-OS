"""Fees accounts (Prompt 8, phases 3-5): student ledger, family view + collection, adjustments/waivers, refunds, reports."""
import csv
import io

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.api.v1.fee_billing_routes import REF_REQUIRED, AllocIn, PaymentIn, _plan_allocations, record_payment
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import (
    P_FEES_ADJUST, P_FEES_COLLECT, P_FEES_DISCOUNT_APPROVE, P_FEES_REFUND, P_FEES_REFUND_APPROVE, P_FEES_REPORT_VIEW, P_FEES_VIEW,
)
from app.services import fee_posting as P
from app.services import fees as F
from app.services import online_payments as OP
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
    if enr and enr.get("class_id"):
        c = await db.academic_classes.find_one({"_id": F.oid(enr["class_id"]), "tenant_id": tid}, {"name": 1})
        sec = await db.academic_sections.find_one({"_id": F.oid(enr["section_id"]), "tenant_id": tid}, {"name": 1}) if enr.get("section_id") else None
        enr["class_label"] = " ".join(x for x in [(c or {}).get("name"), (sec or {}).get("name")] if x)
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


def _share_payment_in(batch: dict, sh: dict, as_advance: bool) -> PaymentIn:
    return PaymentIn(student_id=sh["student_id"], academic_year_id=batch["academic_year_id"], amount=sh["amount"], method=batch["method"],
                     payment_date=batch["payment_date"], reference_no=batch.get("reference_no"), payer_name=batch.get("payer_name"),
                     notes=batch.get("notes"), allocations=[] if as_advance else [AllocIn(**a) for a in sh["allocations"]],
                     auto_allocate=False if as_advance else sh["auto_allocate"], idempotency_key=sh["payment_key"])


async def process_batch(db, user: dict, batch: dict, request: Request | None = None, as_advance: bool = False) -> dict:
    """Record every not-yet-completed child payment of a family collection; each child's result is kept on the batch."""
    for i, sh in enumerate(batch["shares"]):
        if sh["status"] == "completed":
            continue
        upd = {"attempts": sh.get("attempts", 0) + 1, "updated_at": F.now()}
        try:
            r = await record_payment(db, user, _share_payment_in(batch, sh, as_advance), group_id=batch["group_id"], request=request)
            ok = r["status"] == "recorded"
            upd.update({"status": "completed" if ok else "failed", "payment_id": r["id"], "receipt_no": r.get("receipt_no"),
                        "error": None if ok else f"Payment is {r['status']}", "recorded_as_advance": as_advance})
        except HTTPException as e:
            d = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
            upd.update({"status": "failed", "error": d.get("message"), "error_code": d.get("code")})
        await db.fee_payment_batches.update_one({"_id": batch["_id"]}, {"$set": {f"shares.{i}.{k}": v for k, v in upd.items()}})
        P.fault("family.after_share")
    b = await db.fee_payment_batches.find_one({"_id": batch["_id"]})
    n = sum(s["status"] == "completed" for s in b["shares"])
    status = "completed" if n == len(b["shares"]) else ("partial" if n else "failed")
    await db.fee_payment_batches.update_one({"_id": b["_id"]}, {"$set": {"status": status, "completed_count": n, "updated_at": F.now()}})
    return {**b, "status": status, "completed_count": n}


async def batch_out(db, b: dict, fresh: set[str] = frozenset()) -> dict:
    ids = [F.oid(s["payment_id"]) for s in b["shares"] if s["status"] == "completed"]
    pays = {str(p["_id"]): p for p in await db.fee_payments.find({"_id": {"$in": ids}}).to_list(100)}
    payments = [{**F.out(pays[s["payment_id"]]), "duplicate": s["payment_id"] not in fresh} for s in b["shares"] if s.get("payment_id") in pays]
    return {**F.out(b), "batch_id": str(b["_id"]), "payments": payments, "total": sum(p["amount"] for p in payments),
            "failed": [{k: s.get(k) for k in ("student_id", "student_name", "amount", "error")} for s in b["shares"] if s["status"] != "completed"]}


@router.post("/families/{fid}/payments", status_code=201)
async def family_payment(fid: str, payload: FamilyPaymentIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db, tid = get_db(), user["tenant_id"]
    if not await db.families.find_one({"_id": F.oid(fid), "tenant_id": tid}):
        F.err(404, "not_found", "Family not found")
    batch = await db.fee_payment_batches.find_one({"tenant_id": tid, "idempotency_key": payload.idempotency_key})
    if batch:
        if batch["family_id"] != fid or sorted((s["student_id"], s["amount"]) for s in batch["shares"]) != sorted((s.student_id, s.amount) for s in payload.shares):
            F.err(409, "idempotency_mismatch", "This collection was already submitted with different amounts. Start a new collection.")
        before = {s.get("payment_id") for s in batch["shares"] if s["status"] == "completed"}
        if batch["status"] in ("completed",):
            return await batch_out(db, batch)
        b = await process_batch(db, user, batch, request)
        return await batch_out(db, b, {s.get("payment_id") for s in b["shares"] if s["status"] == "completed"} - before)
    members = {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "family_id": fid}).to_list(50)}
    if any(sh.student_id not in members for sh in payload.shares) or len({sh.student_id for sh in payload.shares}) != len(payload.shares):
        F.err(422, "invalid_share", "Each share must be a different student of this family")
    if payload.method in REF_REQUIRED and not (payload.reference_no or "").strip():
        F.err(422, "reference_required", "A reference number is required for this payment method")
    for sh in payload.shares:
        await _plan_allocations(db, tid, sh.student_id, payload.academic_year_id, sh.amount, sh.allocations, sh.auto_allocate and not sh.allocations)
    group = f"FAM-{payload.idempotency_key}"
    doc = {"tenant_id": tid, "family_id": fid, "idempotency_key": payload.idempotency_key, "group_id": group,
           "academic_year_id": payload.academic_year_id, "method": payload.method, "payment_date": payload.payment_date,
           "reference_no": payload.reference_no, "payer_name": payload.payer_name, "notes": payload.notes, "status": "processing",
           "shares": [{"student_id": sh.student_id, "student_name": " ".join(x for x in [members[sh.student_id].get("first_name"), members[sh.student_id].get("last_name")] if x),
                       "amount": sh.amount, "allocations": [a.model_dump() for a in sh.allocations], "auto_allocate": sh.auto_allocate and not sh.allocations,
                       "payment_key": f"{payload.idempotency_key}:{sh.student_id}", "status": "pending"} for sh in payload.shares],
           "total": sum(sh.amount for sh in payload.shares), "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now()}
    try:
        doc["_id"] = (await db.fee_payment_batches.insert_one(doc)).inserted_id
    except DuplicateKeyError:
        F.err(409, "in_progress", "This collection is already being saved. Refresh in a moment.")
    b = await process_batch(db, user, doc, request)
    await log_event(action="fees.family_collection", resource="fee_payment_batch", resource_id=str(doc["_id"]), tenant_id=tid, actor=user,
                    request=request, new_value={"total": doc["total"], "shares": len(doc["shares"])}, metadata={"status": b["status"]})
    return await batch_out(db, b, {s.get("payment_id") for s in b["shares"]})


@router.get("/payment-batches")
async def list_batches(academic_year_id: str, family_id: str | None = None, status: str | None = None,
                       user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id}
    if family_id: q["family_id"] = family_id
    if status == "incomplete": q["status"] = {"$in": ["processing", "partial", "failed"]}
    elif status: q["status"] = status
    return [F.out(b) for b in await get_db().fee_payment_batches.find(q).sort("created_at", -1).to_list(200)]


class RetryIn(BaseModel):
    as_advance: bool = False


@router.post("/payment-batches/{bid}/retry")
async def retry_batch(bid: str, payload: RetryIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db = get_db()
    b = await db.fee_payment_batches.find_one({"_id": F.oid(bid), "tenant_id": user["tenant_id"]})
    if not b:
        F.err(404, "not_found", "Collection not found")
    if b["status"] == "completed":
        return await batch_out(db, b)
    before = {s.get("payment_id") for s in b["shares"] if s["status"] == "completed"}
    b = await process_batch(db, user, b, request, as_advance=payload.as_advance)
    await log_event(action="fees.family_collection.retry", resource="fee_payment_batch", resource_id=bid, tenant_id=user["tenant_id"], actor=user,
                    request=request, new_value={"as_advance": payload.as_advance}, metadata={"status": b["status"]})
    return await batch_out(db, b, {s.get("payment_id") for s in b["shares"] if s["status"] == "completed"} - before)


# ---------------- adjustments / waivers ----------------
class AdjustmentIn(BaseModel):
    demand_id: str
    kind: str = Field(pattern="^(increase|decrease|waiver)$")
    amount: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=80)


ADJ_FIELDS = ("demand_id", "kind", "amount", "reason")
REFUND_FIELDS = ("payment_id", "amount", "method", "reason", "refund_date", "reference_no")


async def _original(coll, tid: str, key: str, want: dict, label: str) -> dict | None:
    """The record already created with this tenant's key, or None. A key reused for different details is a conflict."""
    doc = await coll.find_one({"tenant_id": tid, "idempotency_key": key})
    if doc and any((doc.get(k) or None) != (v or None) for k, v in want.items()):
        F.err(409, "idempotency_key_reused", f"This request key was already used for a different {label}. "
                                             "Nothing new was saved; start a new request to submit different details.")
    return doc


class DecisionIn(BaseModel):
    note: str | None = Field(None, max_length=500)


async def apply_adjustment(db, tid, user, adj: dict) -> bool:
    """Post an approved adjustment exactly once (safe to repeat after an interruption)."""
    sign = 1 if adj["kind"] == "increase" else -1
    d = await db.fee_demands.find_one({"_id": F.oid(adj["demand_id"]), "tenant_id": tid})
    led = P.ledger_entry(user, student_id=d["student_id"], academic_year_id=d["academic_year_id"], enrollment_id=d["enrollment_id"],
                         family_id=d.get("family_id"), entry_type="waiver" if adj["kind"] == "waiver" else "adjustment",
                         debit=adj["amount"] if sign > 0 else 0, credit=adj["amount"] if sign < 0 else 0, demand_id=adj["demand_id"],
                         ref_id=str(adj["_id"]), fee_head_id=d["fee_head_id"],
                         description=f"{adj['kind'].title()} on {d['fee_head_name']} \u2014 {d['period_label']}: {adj['reason']}")
    st = await P.apply_op(db, tid, d["_id"], f"adj:{adj['_id']}", net_delta=sign * adj["amount"], fields={"adjustment_total": sign * adj["amount"]},
                          require_outstanding=None if sign > 0 else adj["amount"], ledger=led)
    if st == "blocked":
        await db.fee_adjustments.update_one({"_id": adj["_id"], "status": "approved"}, {"$set": {"status": "failed", "failure": "outstanding_changed"}})
        return False
    P.fault("adjustment.before_status")
    await db.fee_adjustments.update_one({"_id": adj["_id"], "status": "approved"}, {"$set": {"status": "applied", "applied_at": F.now()}})
    return True


async def _apply_adjustment(db, tid, user, adj: dict) -> None:
    if not await apply_adjustment(db, tid, user, adj):
        F.err(409, "demand_changed", "The demand's outstanding amount is now lower than this adjustment. Nothing was changed.")


async def _adjustment_retry(db, tid, user, dup: dict) -> dict:
    if dup["status"] == "approved":
        await apply_adjustment(db, tid, user, dup)
    return {**F.out(await db.fee_adjustments.find_one({"_id": dup["_id"]})), "duplicate": True}


@router.post("/adjustments", status_code=201)
async def create_adjustment(payload: AdjustmentIn, request: Request, user: dict = Depends(require_permission(P_FEES_ADJUST))):
    db, tid = get_db(), user["tenant_id"]
    want = {k: getattr(payload, k) for k in ADJ_FIELDS}
    dup = await _original(db.fee_adjustments, tid, payload.idempotency_key, want, "adjustment")
    if dup:
        return await _adjustment_retry(db, tid, user, dup)
    d = await db.fee_demands.find_one({"_id": F.oid(payload.demand_id), "tenant_id": tid})
    if not d:
        F.err(404, "not_found", "Demand not found")
    if payload.kind != "increase" and payload.amount > d["outstanding"]:
        dup = await _original(db.fee_adjustments, tid, payload.idempotency_key, want, "adjustment")
        if dup:
            return await _adjustment_retry(db, tid, user, dup)
        F.err(422, "exceeds_outstanding", "A decrease or waiver cannot exceed the outstanding amount. Refund paid money instead.")
    st = await F.get_settings(db, tid)
    pending = payload.kind != "increase" and F.needs_approval(st, payload.amount)
    adj = {**payload.model_dump(), "tenant_id": tid, "student_id": d["student_id"], "academic_year_id": d["academic_year_id"],
           "enrollment_id": d["enrollment_id"], "fee_head_name": d["fee_head_name"], "period_label": d["period_label"],
           "status": "pending" if pending else "approved", "requested_by": user["id"], "requested_by_name": user.get("full_name"),
           "approved_by": None if pending else user["id"], "approval_basis": "needs_approval" if pending else
           ("increase" if payload.kind == "increase" else "within_limit"), "created_at": F.now()}
    try:
        adj["_id"] = (await db.fee_adjustments.insert_one(adj)).inserted_id
    except DuplicateKeyError:
        return await _adjustment_retry(db, tid, user, await _original(db.fee_adjustments, tid, payload.idempotency_key, want, "adjustment"))
    P.fault("adjustment.after_insert")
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
    idempotency_key: str = Field(min_length=8, max_length=80)


@router.post("/refunds", status_code=201)
async def request_refund(payload: RefundIn, request: Request, user: dict = Depends(require_permission(P_FEES_REFUND))):
    db, tid = get_db(), user["tenant_id"]
    want = {**{k: getattr(payload, k) for k in REFUND_FIELDS}, "refund_date": F.parse_date(payload.refund_date).isoformat()}
    dup = await _original(db.fee_refunds, tid, payload.idempotency_key, want, "refund request")
    if dup:
        return {**F.out(dup), "duplicate": True}
    pay = await db.fee_payments.find_one({"_id": F.oid(payload.payment_id), "tenant_id": tid})
    if not pay:
        F.err(404, "not_found", "Payment not found")
    if pay["status"] != "recorded":
        F.err(409, "invalid_state", "Only recorded (not reversed) payments can be refunded")
    online = pay.get("channel") == "online"
    if online and payload.method != "gateway":
        F.err(422, "invalid_method", "Online payments are refunded through the payment gateway that took them (method 'gateway')")
    if not online and payload.method not in F.REFUND_METHODS:
        F.err(422, "invalid_method", f"Refund method must be one of {', '.join(F.REFUND_METHODS)}")
    F.parse_date(payload.refund_date)
    pending = sum(r["amount"] for r in await db.fee_refunds.find({"tenant_id": tid, "payment_id": payload.payment_id,
                                                                   "status": {"$in": ["requested", "gateway_pending"]}}).to_list(100))
    available = pay["amount"] - pay.get("refunded_total", 0) - pending
    if payload.amount > available:
        dup = await _original(db.fee_refunds, tid, payload.idempotency_key, want, "refund request")
        if dup:
            return {**F.out(dup), "duplicate": True}
        F.err(422, "exceeds_refundable", f"At most {F.money(available, pay['currency'])} can still be refunded from this payment")
    doc = {**payload.model_dump(), "refund_date": want["refund_date"], "tenant_id": tid,
           "student_id": pay["student_id"], "academic_year_id": pay["academic_year_id"], "enrollment_id": pay["enrollment_id"],
           "receipt_no": pay["receipt_no"], "currency": pay["currency"], "status": "requested", "requested_by": user["id"],
           "requested_by_name": user.get("full_name"), "created_at": F.now()}
    if online:
        doc["_id"] = ObjectId()
        doc.update({"gateway": True, "provider": pay["provider"], "gateway_key": f"ref_{doc['_id']}", "provider_refund_id": None, "provider_status": None})
    try:
        doc["_id"] = (await db.fee_refunds.insert_one(doc)).inserted_id
    except DuplicateKeyError:
        return {**F.out(await _original(db.fee_refunds, tid, payload.idempotency_key, want, "refund request")), "duplicate": True}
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
    claim = await db.fee_refunds.update_one({"_id": r["_id"], "status": "requested"}, {"$set": {
        "status": "processing", "approved_by": user["id"], "approved_by_name": user.get("full_name"), "decision_note": payload.note,
        "processing_at": F.now()}})
    if not claim.modified_count:
        F.err(409, "invalid_state", "Already decided")
    r = await db.fee_refunds.find_one({"_id": r["_id"]})
    if r.get("gateway"):
        pay = await db.fee_payments.find_one({"_id": F.oid(r["payment_id"]), "tenant_id": tid})
        others = sum(x["amount"] for x in await db.fee_refunds.find({"tenant_id": tid, "payment_id": r["payment_id"], "_id": {"$ne": r["_id"]},
                                                                     "status": {"$in": ["gateway_pending", "processing"]}}).to_list(100))
        if pay["status"] != "recorded" or r["amount"] > pay["amount"] - pay.get("refunded_total", 0) - others:
            await db.fee_refunds.update_one({"_id": r["_id"], "status": "processing"}, {"$set": {"status": "requested"}, "$unset": {"approved_by": "", "approved_by_name": ""}})
            F.err(409, "payment_changed", "This payment no longer has that much refundable. Nothing was sent to the gateway.")
        out = await OP.start_refund(db, r, pay)
        await log_event(action="fees.refund.approve", resource="fee_refund", resource_id=rid, tenant_id=tid, actor=user, request=request,
                        new_value={"amount": r["amount"], "method": "gateway", "note": payload.note},
                        metadata={"requested_by": r["requested_by"], "payment_id": r["payment_id"], "gateway_status": out["status"],
                                  "provider_refund_id": out.get("provider_refund_id")})
        return F.out(out)
    if not await P.post_refund(db, tid, r, user):
        F.err(409, "payment_changed", "The payment was reversed, already refunded, or another change to it is still being saved. Try again.")
    plan = (await db.fee_refunds.find_one({"_id": r["_id"]}))["plan"]
    await log_event(action="fees.refund.approve", resource="fee_refund", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    new_value={"amount": r["amount"], "method": r["method"], "refund_date": r["refund_date"], "note": payload.note},
                    metadata={"requested_by": r["requested_by"], "payment_id": r["payment_id"], "from_advance": plan["from_advance"], "released": plan["items"]})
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
