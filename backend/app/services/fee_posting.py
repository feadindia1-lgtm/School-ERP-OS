"""Recoverable fee postings that do not depend on multi-document transactions.

Each balance change is a keyed operation pushed onto the document whose totals it changes (a demand or a payment), in the
same single-document atomic update, together with the ledger entry it implies (an outbox). Ledger rows are upserted by
that key, so a retry or the recovery sweep can finish or repair an interrupted posting without duplicating money
movements or ledger entries. Operations on one payment are serialised with a durable `pending_op` lock that also
records the plan, so an interrupted allocation, reversal or refund can be completed from where it stopped.
"""
import asyncio
import uuid
from datetime import timedelta

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.services import fees as F
from app.services.numbering import next_number

STALE_AFTER = timedelta(seconds=120)
FINALIZER_STALE = timedelta(seconds=30)
FAULTS: set[str] = set()


class SimulatedInterruption(RuntimeError):
    pass


def fault(point: str) -> None:
    """Test hook: raise at a named point to simulate a crash mid-posting."""
    if point in FAULTS:
        FAULTS.discard(point)
        raise SimulatedInterruption(point)


def ledger_entry(user: dict | None, *, student_id: str, academic_year_id: str | None, enrollment_id: str | None, entry_type: str,
                 description: str, debit: int = 0, credit: int = 0, family_id: str | None = None, demand_id: str | None = None,
                 payment_id: str | None = None, ref_id: str | None = None, fee_head_id: str | None = None, entry_date: str | None = None) -> dict:
    return {"student_id": student_id, "academic_year_id": academic_year_id, "enrollment_id": enrollment_id, "family_id": family_id,
            "entry_type": entry_type, "debit": int(debit), "credit": int(credit), "description": description, "demand_id": demand_id,
            "payment_id": payment_id, "ref_id": ref_id, "fee_head_id": fee_head_id, "entry_date": entry_date or F.now().date().isoformat(),
            "created_by": (user or {}).get("id"), "created_by_name": (user or {}).get("full_name")}


def op(key: str, ledger: dict | None = None) -> dict:
    return {"key": key, "at": F.now(), "ledger": ledger, "posted": ledger is None}


async def flush_ledger(db, coll: str, _id) -> int:
    """Write every not-yet-posted ledger entry of a document's operations (idempotent by event_key)."""
    doc = await db[coll].find_one({"_id": _id}, {"posting_ops": 1, "tenant_id": 1})
    keys = []
    for o in (doc or {}).get("posting_ops") or []:
        if o.get("ledger") and not o.get("posted"):
            try:
                await db.fee_ledger.update_one({"tenant_id": doc["tenant_id"], "event_key": o["key"]}, {"$setOnInsert": {
                    **o["ledger"], "tenant_id": doc["tenant_id"], "event_key": o["key"], "created_at": o.get("at") or F.now()}}, upsert=True)
            except DuplicateKeyError:
                pass
            keys.append(o["key"])
    if keys:
        await db[coll].update_one({"_id": _id}, {"$set": {"posting_ops.$[o].posted": True}}, array_filters=[{"o.key": {"$in": keys}}])
    return len(keys)


async def has_op(db, coll: str, _id, key: str) -> bool:
    return bool(await db[coll].find_one({"_id": _id, "posting_ops.key": key}, {"_id": 1}))


async def apply_op(db, tid: str, demand_id, key: str, *, net_delta: int = 0, paid_delta: int = 0, fields: dict | None = None,
                   require_outstanding: int | None = None, match: dict | None = None, ledger: dict | None = None,
                   set_fields: dict | None = None) -> str:
    """Apply a keyed change to a demand exactly once. Returns 'applied', 'already' (done earlier) or 'blocked' (guard failed)."""
    q = {"_id": demand_id, "tenant_id": tid, "posting_ops.key": {"$ne": key}, **(match or {})}
    if require_outstanding is not None:
        q["outstanding"] = {"$gte": require_outstanding}
    inc = {"outstanding": net_delta - paid_delta, "net": net_delta, "paid": paid_delta}
    for k, v in (fields or {}).items():
        inc[k] = inc.get(k, 0) + v
    upd = {"$set": {"updated_at": F.now(), **(set_fields or {})}, "$push": {"posting_ops": op(key, ledger)}}
    if any(inc.values()):
        upd["$inc"] = {k: v for k, v in inc.items() if v}
    if (await db.fee_demands.update_one(q, upd)).matched_count:
        state = "applied"
    elif await has_op(db, "fee_demands", demand_id, key):
        state = "already"
    else:
        return "blocked"
    await F.refresh_status(db, demand_id)
    if ledger:
        await flush_ledger(db, "fee_demands", demand_id)
    return state


# ---------------- payments ----------------
async def _abort_payment(db, tid: str, pay: dict) -> None:
    key = f"pay:{pay['_id']}"
    for i, a in enumerate(pay.get("plan") or []):
        did = F.oid(a["demand_id"])
        if await has_op(db, "fee_demands", did, f"{key}:a{i}"):
            await apply_op(db, tid, did, f"{key}:a{i}:undo", paid_delta=-a["amount"])
    await db.fee_payments.update_one({"_id": pay["_id"], "status": "failing"}, {"$set": {
        "status": "failed", "failed_at": F.now(), "idempotency_key": f"{pay['idempotency_key']}:failed:{pay['_id']}"}})


async def post_payment(db, tid: str, pay: dict, on_conflict: str = "fail") -> dict:
    """Finish a payment in 'posting' state: allocations, receipt number, ledger credit.

    on_conflict='fail' rolls back and raises 409 when a demand no longer has enough outstanding (live request);
    'advance' keeps that amount on account instead (retry/recovery, where the money was already received).
    """
    if pay["status"] == "failing":
        await _abort_payment(db, tid, pay)
        F.err(409, "payment_failed", "This payment attempt failed and nothing was recorded. Submit it again.")
    if pay["status"] != "posting":
        await flush_ledger(db, "fee_payments", pay["_id"])
        return pay
    key = f"pay:{pay['_id']}"
    done, kept = [], 0
    for i, a in enumerate(pay.get("plan") or []):
        st = await apply_op(db, tid, F.oid(a["demand_id"]), f"{key}:a{i}", paid_delta=a["amount"], require_outstanding=a["amount"])
        if st == "blocked":
            if on_conflict == "fail":
                res = await db.fee_payments.update_one({"_id": pay["_id"], "status": "posting"}, {"$set": {"status": "failing"}})
                if res.modified_count:
                    await _abort_payment(db, tid, {**pay, "status": "failing"})
                    F.err(409, "demand_changed", f"{a['fee_head_name']} {a['period_label']} changed while saving. Nothing was recorded; refresh and try again.")
                break
            kept += a["amount"]
            continue
        done.append({**a, "allocated_at": F.now(), "allocated_by": pay["recorded_by"]})
        fault("payment.after_allocation")
    cur = await db.fee_payments.find_one({"_id": pay["_id"]})
    token = uuid.uuid4().hex
    claimed = cur["status"] == "posting" and await db.fee_payments.find_one_and_update(
        {"_id": cur["_id"], "status": "posting", "$or": [{"finalizer": None}, {"finalizer.at": {"$lte": F.now() - FINALIZER_STALE}}]},
        {"$set": {"finalizer": {"token": token, "at": F.now()}}}, return_document=ReturnDocument.AFTER)
    if cur["status"] == "posting" and not claimed:
        for _ in range(25):
            await asyncio.sleep(0.2)
            if (await db.fee_payments.find_one({"_id": cur["_id"]}, {"status": 1}))["status"] != "posting":
                break
    if claimed:
        cur = claimed
        st = await F.get_settings(db, tid)
        receipt = cur.get("receipt_no") or await next_number(tid, st["receipt_prefix"])
        alloc_total = sum(a["amount"] for a in done)
        ref = f", ref {cur['reference_no']}" if cur.get("reference_no") else ""
        adv = f"; {F.money(cur['amount'] - alloc_total, cur['currency'])} kept as advance" if cur["amount"] > alloc_total else ""
        led = ledger_entry({"id": cur["recorded_by"], "full_name": cur.get("recorded_by_name")}, student_id=cur["student_id"],
                           academic_year_id=cur["academic_year_id"], enrollment_id=cur["enrollment_id"], family_id=cur.get("family_id"),
                           entry_type="payment", credit=cur["amount"], payment_id=str(cur["_id"]), entry_date=cur["payment_date"],
                           description=f"Payment {receipt} ({cur['method']}{ref}){adv}")
        await db.fee_payments.update_one({"_id": cur["_id"], "status": "posting", "finalizer.token": token}, {
            "$set": {"status": "recorded", "receipt_no": receipt, "allocations": done, "unallocated": cur["amount"] - alloc_total,
                     "kept_as_advance": kept, "recovered": on_conflict != "fail", "posted_at": F.now()},
            "$push": {"posting_ops": op(key, led)}})
    fault("payment.before_ledger")
    await flush_ledger(db, "fee_payments", pay["_id"])
    cur = await db.fee_payments.find_one({"_id": pay["_id"]})
    if cur["status"] == "failing":
        await _abort_payment(db, tid, cur)
        F.err(409, "payment_failed", "This payment attempt failed and nothing was recorded. Submit it again.")
    return cur


# ---------------- operations on a recorded payment ----------------
async def lock_payment(db, tid: str, pid, kind: str, key: str, user: dict, guard: dict | None = None) -> dict | None:
    return await db.fee_payments.find_one_and_update(
        {"_id": pid, "tenant_id": tid, "status": "recorded", "pending_op": None, **(guard or {})},
        {"$set": {"pending_op": {"key": key, "kind": kind, "at": F.now(), "by": user["id"], "by_name": user.get("full_name")}}},
        return_document=ReturnDocument.AFTER)


async def set_plan(db, pid, key: str, plan: dict) -> None:
    await db.fee_payments.update_one({"_id": pid, "pending_op.key": key}, {"$set": {"pending_op.plan": plan}})


async def release(db, pid, key: str) -> None:
    await db.fee_payments.update_one({"_id": pid, "pending_op.key": key}, {"$unset": {"pending_op": ""}})


async def _revert_refund(db, rid: str) -> None:
    # gateway refunds were already approved and sent to the provider: go back to waiting for its confirmation
    if (await db.fee_refunds.update_one({"_id": F.oid(rid), "status": "processing", "gateway": True},
                                        {"$set": {"status": "gateway_pending"}, "$unset": {"plan": ""}})).matched_count:
        return
    await db.fee_refunds.update_one({"_id": F.oid(rid), "status": "processing"}, {
        "$set": {"status": "requested"}, "$unset": {"approved_by": "", "approved_by_name": "", "decision_note": "", "plan": ""}})


async def run_payment_op(db, tid: str, pay: dict, on_conflict: str = "fail") -> dict:
    """Complete (or safely undo) the pending operation recorded on a payment. Idempotent; safe to call repeatedly."""
    po = pay.get("pending_op")
    if not po:
        return pay
    key, kind, plan = po["key"], po["kind"], po.get("plan")
    actor = {"id": po.get("by"), "full_name": po.get("by_name")}
    if not plan or po.get("aborting"):
        for i, a in enumerate((plan or {}).get("items") or []):
            did = F.oid(a["demand_id"])
            if kind == "allocate" and await has_op(db, "fee_demands", did, f"{key}:{i}"):
                await apply_op(db, tid, did, f"{key}:{i}:undo", paid_delta=-a["amount"])
        await release(db, pay["_id"], key)
        if kind == "refund":
            await _revert_refund(db, key.split(":", 1)[1])
        return await db.fee_payments.find_one({"_id": pay["_id"]})
    items, done = plan.get("items") or [], []
    for i, a in enumerate(items):
        did = F.oid(a["demand_id"])
        if kind == "allocate":
            st = await apply_op(db, tid, did, f"{key}:{i}", paid_delta=a["amount"], require_outstanding=a["amount"])
            if st == "blocked":
                if on_conflict == "fail":
                    await db.fee_payments.update_one({"_id": pay["_id"], "pending_op.key": key}, {"$set": {"pending_op.aborting": True}})
                    await run_payment_op(db, tid, await db.fee_payments.find_one({"_id": pay["_id"]}), on_conflict)
                    F.err(409, "demand_changed", f"{a['fee_head_name']} {a['period_label']} changed while saving. Nothing was changed; refresh and try again.")
                continue
            done.append({**a, "allocated_at": F.now(), "allocated_by": actor["id"]})
        else:
            await apply_op(db, tid, did, f"{key}:{i}", paid_delta=-a["amount"])
        fault(f"{kind}.after_item")
    if kind == "allocate":
        await db.fee_payments.update_one({"_id": pay["_id"], "pending_op.key": key}, {
            "$inc": {"unallocated": -sum(a["amount"] for a in done)}, "$push": {"allocations": {"$each": done}}, "$unset": {"pending_op": ""}})
    elif kind == "reverse":
        led = ledger_entry(actor, student_id=pay["student_id"], academic_year_id=pay["academic_year_id"], enrollment_id=pay["enrollment_id"],
                           family_id=pay.get("family_id"), entry_type="payment_reversal", debit=pay["amount"], payment_id=str(pay["_id"]),
                           description=f"Reversal of {pay['receipt_no']}: {plan['reason']}")
        await db.fee_payments.update_one({"_id": pay["_id"], "pending_op.key": key}, {
            "$set": {"status": "reversed", "reversed_by": actor["id"], "reversed_by_name": actor["full_name"], "reversed_at": F.now(),
                     "reversal_reason": plan["reason"]},
            "$push": {"posting_ops": op(key, led)}, "$unset": {"pending_op": ""}})
    elif kind == "refund":
        rid = key.split(":", 1)[1]
        led = ledger_entry(actor, student_id=pay["student_id"], academic_year_id=pay["academic_year_id"], enrollment_id=pay["enrollment_id"],
                           family_id=pay.get("family_id"), entry_type="refund", debit=plan["amount"], payment_id=str(pay["_id"]), ref_id=rid,
                           entry_date=plan["refund_date"], description=plan["description"])
        await db.fee_payments.update_one({"_id": pay["_id"], "pending_op.key": key}, {
            "$set": {"allocations": plan["new_allocations"]}, "$inc": {"unallocated": -plan["from_advance"], "refunded_total": plan["amount"]},
            "$push": {"posting_ops": op(key, led)}, "$unset": {"pending_op": ""}})
        fault("refund.before_finalize")
        await finalize_refund(db, rid, plan)
    await flush_ledger(db, "fee_payments", pay["_id"])
    return await db.fee_payments.find_one({"_id": pay["_id"]})


async def post_refund(db, tid: str, r: dict, actor: dict) -> bool:
    """Post a refund in 'processing' state: release allocations/advance and debit the ledger. False if the payment is busy or changed."""
    rid, key = str(r["_id"]), f"ref:{r['_id']}"
    pay = await lock_payment(db, tid, F.oid(r["payment_id"]), "refund", key, actor)
    if not pay or r["amount"] > pay["amount"] - pay.get("refunded_total", 0):
        if pay:
            await release(db, pay["_id"], key)
        await _revert_refund(db, rid)
        return False
    from_adv = min(r["amount"], pay["unallocated"])
    left, released, allocs = r["amount"] - from_adv, [], [dict(a) for a in pay["allocations"]]
    for a in reversed(allocs):
        if left <= 0: break
        take = min(left, a["amount"])
        if take <= 0: continue
        a["amount"] -= take; left -= take
        released.append({"demand_id": a["demand_id"], "amount": take, "fee_head_name": a["fee_head_name"], "period_label": a["period_label"]})
    via = f"{r['method']} {r['provider_refund_id']}" if r.get("provider_refund_id") else r["method"]
    plan = {"items": released, "amount": r["amount"], "from_advance": from_adv, "new_allocations": allocs, "refund_date": r["refund_date"],
            "description": f"Refund from {r['receipt_no']} by {via}: {r['reason']}"}
    await db.fee_refunds.update_one({"_id": r["_id"]}, {"$set": {"plan": plan}})
    await set_plan(db, pay["_id"], key, plan)
    fault("refund.after_plan")
    await run_payment_op(db, tid, await db.fee_payments.find_one({"_id": pay["_id"]}))
    return True


async def finalize_refund(db, rid: str, plan: dict) -> None:
    await db.fee_refunds.update_one({"_id": F.oid(rid), "status": "processing"}, {"$set": {
        "status": "approved", "approved_at": F.now(), "from_advance": plan["from_advance"], "released_allocations": plan["items"]}})


def is_stale(at, cutoff) -> bool:
    if at is None:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=cutoff.tzinfo)
    return at <= cutoff
