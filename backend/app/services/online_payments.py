"""Online fee payments (Prompt 9): payment orders, status lifecycle, verified settlement, webhooks, gateway refunds, reconciliation.

Money confirmed by the provider (verified webhook or a server-side status check) is posted through the existing
fee_posting service as an ordinary fee payment with channel='online' (one payment, one receipt, one ledger credit).
Fee rules stay in fees.py; nothing here computes what a student owes beyond reading open demands.
"""
import asyncio
import secrets
from datetime import timedelta

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.services import fee_posting as P
from app.services import fees as F
from app.services import payment_gateway as G
from app.services.audit_service import log_event

SYSTEM = {"id": "system:gateway", "full_name": "Online payment"}
TRANSITIONS = {
    "created": {"pending", "succeeded", "failed", "cancelled", "expired"},
    "pending": {"succeeded", "failed", "cancelled", "expired"},
    "failed": {"pending", "succeeded", "cancelled", "expired"},
    "cancelled": {"succeeded"},  # late capture only: the money was taken, so it must be posted, never lost
    "expired": {"succeeded"},
    "succeeded": {"partially_refunded", "refunded"},
    "partially_refunded": {"partially_refunded", "refunded"},
    "refunded": set(),
}
ACTIVE = ["created", "pending", "failed"]
PAID = ["succeeded", "partially_refunded", "refunded"]
DEFAULT_SETTINGS = {"enabled": False, "allow_partial": False, "link_validity_hours": 48, "active_account_id": None, "live_confirmed": False}


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=F.now().tzinfo)


# ---------------- configuration ----------------
async def provider_registry(db) -> list[dict]:
    rows = {r["code"]: r for r in await db.payment_providers.find({}).to_list(50)}
    return [{"code": code, "label": a.label, "implemented": True, "enabled": rows.get(code, {}).get("enabled", True),
             "currencies": sorted(a.currencies)} for code, a in G.PROVIDERS.items()]


async def provider_enabled(db, code: str) -> bool:
    return any(p["code"] == code and p["enabled"] for p in await provider_registry(db))


async def get_settings(db, tid: str) -> dict:
    doc = await db.payment_settings.find_one({"tenant_id": tid}) or {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in doc.items() if k in DEFAULT_SETTINGS}}


async def account(db, tid: str, account_id: str | None) -> dict | None:
    return await db.payment_accounts.find_one({"_id": F.oid(account_id), "tenant_id": tid}) if account_id else None


def account_out(a: dict | None) -> dict | None:
    if not a:
        return None
    keep = ("provider", "mode", "key_id", "key_secret_hint", "webhook_secret_hint", "status", "verified_at", "verification_error",
            "version", "created_by_name", "created_at", "retired_at")
    return F.out({"_id": a["_id"], **{k: a.get(k) for k in keep}})


# ---------------- lifecycle ----------------
async def with_creds(db, tid: str, account_id: str, fn):
    """Call the provider with the account that processed the record; if the school rotated that key since, use its
    current account of the same provider and mode (same merchant), never another school's."""
    acct = await account(db, tid, account_id)
    try:
        return await fn(G.creds(acct))
    except G.ProviderError as e:
        if e.kind != "auth":
            raise
        active = await account(db, tid, (await get_settings(db, tid))["active_account_id"])
        if not active or active["_id"] == acct["_id"] or (active["provider"], active["mode"]) != (acct["provider"], acct["mode"]):
            raise
        return await fn(G.creds(active))


async def transition(db, order: dict, to: str, *, reason: str, by: dict | None = None, extra: dict | None = None,
                     allow_from: list[str] | None = None) -> dict | None:
    """Compare-and-set status change; returns the updated order, or None when the current status does not allow it."""
    for _ in range(5):
        cur = await db.payment_orders.find_one({"_id": order["_id"]})
        froms = allow_from if allow_from is not None else [f for f, tos in TRANSITIONS.items() if to in tos]
        if cur["status"] not in froms:
            return None
        hist = {"from": cur["status"], "to": to, "at": F.now(), "reason": reason, "by": (by or SYSTEM)["id"], "by_name": (by or SYSTEM).get("full_name")}
        res = await db.payment_orders.find_one_and_update(
            {"_id": cur["_id"], "status": cur["status"]},
            {"$set": {"status": to, "updated_at": F.now(), **(extra or {})}, "$push": {"history": hist}}, return_document=ReturnDocument.AFTER)
        if res:
            return res
    return None


async def ensure_provider_order(db, order: dict) -> dict:
    if order.get("provider_order_id"):
        return order
    claim = await db.payment_orders.find_one_and_update(
        {"_id": order["_id"], "provider_order_id": None, "$or": [{"creating_at": None}, {"creating_at": {"$lte": F.now() - timedelta(seconds=30)}}]},
        {"$set": {"creating_at": F.now()}}, return_document=ReturnDocument.AFTER)
    if not claim:
        for _ in range(25):
            await asyncio.sleep(0.2)
            cur = await db.payment_orders.find_one({"_id": order["_id"]})
            if cur.get("provider_order_id"):
                return cur
        F.err(409, "order_busy", "This payment order is still being set up. Try again in a moment.")
    acct = await account(db, order["tenant_id"], order["account_id"])
    try:
        res = await G.adapter(order["provider"]).create_order(G.creds(acct), amount=order["amount"], currency=order["currency"], receipt=str(order["_id"]),
                                                              notes={"tenant_id": order["tenant_id"], "order_id": str(order["_id"]), "student_id": order["student_id"]})
    except G.ProviderError as e:
        await db.payment_orders.update_one({"_id": order["_id"]}, {"$set": {"creating_at": None, "last_error": e.message}})
        F.err(502 if e.kind == "unavailable" else 409, f"provider_{e.kind}", e.message)
    return await db.payment_orders.find_one_and_update({"_id": order["_id"]}, {"$set": {"provider_order_id": res["id"], "creating_at": None, "last_error": None}},
                                                       return_document=ReturnDocument.AFTER)


async def create_order(db, user: dict, *, student_id: str, academic_year_id: str, demand_ids: list[str] | None, amount: int | None,
                       idempotency_key: str, request=None) -> dict:
    tid = user["tenant_id"]
    want = {"student_id": student_id, "academic_year_id": academic_year_id, "demand_ids": sorted(demand_ids) if demand_ids else None, "amount": amount}
    dup = await db.payment_orders.find_one({"tenant_id": tid, "idempotency_key": idempotency_key})
    if dup:
        if dup["request"] != want:
            F.err(409, "idempotency_conflict", "This request key was already used for a different payment order")
        return {**(await ensure_provider_order(db, dup)), "duplicate": True}
    ps = await get_settings(db, tid)
    acct = await account(db, tid, ps["active_account_id"])
    if not ps["enabled"] or not acct:
        F.err(409, "payments_disabled", "Online payments are not switched on for this school. Set them up in School Settings → Payments.")
    if not acct.get("verified_at"):
        F.err(409, "account_unverified", "Test the payment connection in School Settings → Payments first")
    if not await provider_enabled(db, acct["provider"]):
        F.err(409, "provider_disabled", "This payment provider is currently unavailable on the platform")
    if acct["mode"] == "live" and not G.live_allowed():
        F.err(409, "live_disabled", "Live payments are not enabled on this deployment")
    fs = await F.get_settings(db, tid)
    a = G.adapter(acct["provider"])
    if fs["currency"] not in a.currencies:
        F.err(422, "currency_unsupported", f"{a.label} payments here support {', '.join(sorted(a.currencies))} only; the school's fee currency is {fs['currency'] or 'not set'}")
    stud = await db.students.find_one({"_id": F.oid(student_id), "tenant_id": tid})
    enr = stud and (await F.year_enrollments(db, tid, academic_year_id, [student_id], active_only=False)).get(student_id)
    if not enr:
        F.err(404, "not_found", "Student or enrollment not found in this school and year")
    q = {"tenant_id": tid, "student_id": student_id, "academic_year_id": academic_year_id, "status": {"$in": ["due", "partially_paid"]}}
    open_ds = await db.fee_demands.find(q).sort([("due_date", 1), ("fee_head_name", 1)]).to_list(5000)
    if demand_ids:
        chosen = [d for d in open_ds if str(d["_id"]) in set(demand_ids)]
        if len(chosen) != len(set(demand_ids)):
            F.err(422, "invalid_demands", "Each selected demand must be an open demand of this student")
        open_ds = chosen
    total = sum(d["outstanding"] for d in open_ds)
    if total <= 0:
        F.err(422, "nothing_due", "This student has nothing outstanding to pay")
    pay_amount = total if amount is None else amount
    if pay_amount > total:
        F.err(422, "exceeds_outstanding", f"At most {F.money(total, fs['currency'])} is outstanding on the selected demands")
    if pay_amount < total and not ps["allow_partial"]:
        F.err(422, "partial_not_allowed", "This school accepts online payment of the full selected amount only")
    if pay_amount < a.min_amount:
        F.err(422, "below_minimum", f"The minimum online payment is {F.money(a.min_amount, fs['currency'])}")
    ids = [str(d["_id"]) for d in open_ds]
    busy = await db.payment_orders.find_one({"tenant_id": tid, "status": {"$in": ACTIVE}, "plan.demand_id": {"$in": ids},
                                             "expires_at": {"$gt": F.now()}})
    if busy and busy["idempotency_key"] == idempotency_key:
        return await create_order(db, user, student_id=student_id, academic_year_id=academic_year_id, demand_ids=demand_ids, amount=amount,
                                  idempotency_key=idempotency_key, request=request)
    if busy:
        F.err(409, "active_order_exists", "An open online payment order already covers some of these demands. Cancel it or let it expire first.",
              order_id=str(busy["_id"]))
    plan, left = [], pay_amount
    for d in open_ds:
        take = min(left, d["outstanding"])
        if take <= 0:
            break
        plan.append({"demand_id": str(d["_id"]), "amount": take, "fee_head_id": d["fee_head_id"], "fee_head_name": d["fee_head_name"],
                     "period_label": d["period_label"], "due_date": d["due_date"]})
        left -= take
    doc = {"tenant_id": tid, "academic_year_id": academic_year_id, "student_id": student_id, "enrollment_id": str(enr["_id"]),
           "family_id": stud.get("family_id"), "student_name": " ".join(x for x in [stud.get("first_name"), stud.get("last_name")] if x),
           "admission_number": stud.get("admission_number"), "class_name": enr.get("class_name"), "section_name": enr.get("section"),
           "provider": acct["provider"], "account_id": str(acct["_id"]), "mode": acct["mode"], "amount": pay_amount, "currency": fs["currency"],
           "outstanding_at_creation": total, "plan": plan, "status": "created", "history": [], "attempts": [], "provider_order_id": None,
           "provider_payment_id": None, "payment_id": None, "receipt_no": None, "refunded_amount": 0, "pay_token": secrets.token_urlsafe(24),
           "expires_at": F.now() + timedelta(hours=ps["link_validity_hours"]), "idempotency_key": idempotency_key, "request": want,
           "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now(), "updated_at": F.now(), "creating_at": None}
    try:
        doc["_id"] = (await db.payment_orders.insert_one(doc)).inserted_id
    except DuplicateKeyError:
        return await create_order(db, user, student_id=student_id, academic_year_id=academic_year_id, demand_ids=demand_ids, amount=amount,
                                  idempotency_key=idempotency_key, request=request)
    await log_event(action="fees.online_order.create", resource="payment_order", resource_id=str(doc["_id"]), tenant_id=tid, actor=user, request=request,
                    new_value={"amount": pay_amount, "currency": doc["currency"], "demands": ids, "provider": doc["provider"], "mode": doc["mode"]},
                    metadata={"student_id": student_id})
    return {**(await ensure_provider_order(db, doc)), "duplicate": False}


# ---------------- settlement ----------------
async def _mismatch(db, order: dict, kind: str, detail: dict) -> None:
    await db.payment_orders.update_one({"_id": order["_id"], "mismatches.kind": {"$ne": kind}},
                                       {"$push": {"mismatches": {"kind": kind, "at": F.now(), **detail}}})


async def post(db, order: dict) -> dict:
    """Post a succeeded order as one fee payment via the shared posting service. Idempotent (one key per order)."""
    tid, key = order["tenant_id"], f"gw:{order['_id']}"
    pay, fresh = await db.fee_payments.find_one({"tenant_id": tid, "idempotency_key": key}), False
    if not pay:
        label = G.adapter(order["provider"]).label
        pay = {"tenant_id": tid, "academic_year_id": order["academic_year_id"], "student_id": order["student_id"], "enrollment_id": order["enrollment_id"],
               "family_id": order.get("family_id"), "student_name": order["student_name"], "admission_number": order.get("admission_number"),
               "class_name": order.get("class_name"), "section_name": order.get("section_name"), "amount": order["amount"], "currency": order["currency"],
               "method": "online", "payment_date": await F.school_today(db, tid), "reference_no": order["provider_payment_id"], "payer_name": None,
               "notes": f"{label} order {order['provider_order_id']}", "collected_by": SYSTEM["id"], "collected_by_name": f"{label} (online)",
               "recorded_by": SYSTEM["id"], "recorded_by_name": f"{label} (online)", "allocations": [], "unallocated": order["amount"], "refunded_total": 0,
               "status": "posting", "plan": [{k: a[k] for k in ("demand_id", "amount", "fee_head_id", "fee_head_name", "period_label")} for a in order["plan"]],
               "posting_ops": [], "receipt_no": None, "idempotency_key": key, "group_id": None, "channel": "online", "provider": order["provider"],
               "account_id": order["account_id"], "mode": order["mode"], "order_id": str(order["_id"]), "provider_order_id": order["provider_order_id"],
               "provider_payment_id": order["provider_payment_id"], "created_at": F.now()}
        try:
            pay["_id"] = (await db.fee_payments.insert_one(pay)).inserted_id
            fresh = True
        except DuplicateKeyError:
            pay = await db.fee_payments.find_one({"tenant_id": tid, "idempotency_key": key})
    P.fault("gateway.after_payment_insert")
    final = await P.post_payment(db, tid, pay, on_conflict="advance")
    out = await db.payment_orders.find_one_and_update({"_id": order["_id"]}, {"$set": {
        "payment_id": str(final["_id"]), "receipt_no": final["receipt_no"], "posted_at": F.now()}}, return_document=ReturnDocument.AFTER)
    if fresh:
        await log_event(action="fees.payment.online_record", resource="fee_payment", resource_id=str(final["_id"]), tenant_id=tid, actor=SYSTEM,
                        new_value={"receipt_no": final["receipt_no"], "amount": final["amount"], "provider": order["provider"],
                                   "provider_payment_id": order["provider_payment_id"], "kept_as_advance": final.get("kept_as_advance", 0)},
                        metadata={"order_id": str(order["_id"]), "student_id": order["student_id"], "late_capture": order.get("late_capture", False)})
    return out


async def settle(db, order: dict, pay: dict, source: str) -> dict:
    """A provider-confirmed captured payment for this order: mark succeeded and post it exactly once."""
    if pay["order_id"] != order["provider_order_id"] or pay["amount"] != order["amount"] or pay["currency"] != order["currency"]:
        await _mismatch(db, order, "captured_payment_mismatch", {"provider_payment_id": pay["id"], "amount": pay["amount"], "currency": pay["currency"]})
        return await db.payment_orders.find_one({"_id": order["_id"]})
    if order.get("provider_payment_id") and order["provider_payment_id"] != pay["id"]:
        await _mismatch(db, order, "second_capture", {"provider_payment_id": pay["id"], "amount": pay["amount"]})
        return await db.payment_orders.find_one({"_id": order["_id"]})
    late = order["status"] in ("cancelled", "expired")
    cur = await transition(db, order, "succeeded", reason=f"payment captured ({source})", extra={
        "provider_payment_id": pay["id"], "succeeded_at": F.now(), "late_capture": late, "payment_method": pay.get("method")})
    cur = cur or await db.payment_orders.find_one({"_id": order["_id"]})
    if cur["status"] not in PAID or cur.get("provider_payment_id") != pay["id"]:
        return cur
    return await post(db, cur)


async def record_failure(db, order: dict, pay: dict, source: str) -> dict:
    await db.payment_orders.update_one({"_id": order["_id"], "attempts.payment_id": {"$ne": pay["id"]}}, {"$push": {"attempts": {
        "payment_id": pay["id"], "status": "failed", "error_code": pay.get("error_code"), "error_description": pay.get("error_description"), "at": F.now()}}})
    return await transition(db, order, "failed", reason=f"payment attempt failed ({source})", allow_from=["created", "pending"],
                            extra={"last_error": pay.get("error_description")}) or await db.payment_orders.find_one({"_id": order["_id"]})


async def check_order(db, order: dict, apply: bool = True) -> tuple[dict, str]:
    """Trusted server-side status check against the provider. Returns (order, action)."""
    expired = _aware(order["expires_at"]) <= F.now()
    if order["status"] in PAID:
        pay = order.get("payment_id") and await db.fee_payments.find_one({"_id": F.oid(order["payment_id"])})
        if pay and pay["status"] in ("recorded", "reversed"):
            return order, "none"
        return (await post(db, order) if apply else order), "post_payment"
    if not order.get("provider_order_id"):
        if expired and order["status"] in ACTIVE:
            return (await transition(db, order, "expired", reason="expired before checkout was set up") if apply else order), "expire"
        return order, "none"
    tid, aid = order["tenant_id"], order["account_id"]
    a = G.adapter(order["provider"])
    pays = await with_creds(db, tid, aid, lambda c: a.order_payments(c, order["provider_order_id"]))
    captured = [p for p in pays if p["status"] == "captured"]
    if captured:
        return (await settle(db, order, captured[0], "status check") if apply else order), "settle"
    auth = [p for p in pays if p["status"] == "authorized"]
    if auth and order["status"] in ACTIVE:
        if not apply:
            return order, "capture"
        try:
            p = await with_creds(db, tid, aid, lambda c: a.capture(c, auth[0]["id"], order["amount"], order["currency"]))
        except G.ProviderError as e:
            if e.kind != "rejected":
                raise
            p = await with_creds(db, tid, aid, lambda c: a.fetch_payment(c, auth[0]["id"]))
        if p["status"] == "captured":
            return await settle(db, order, p, "status check"), "settle"
        return order, "none"
    if auth:
        return order, "authorized_after_close"
    failed = [p for p in pays if p["status"] == "failed"]
    if failed and order["status"] in ("created", "pending"):
        if apply:
            for p in failed:
                order = await record_failure(db, order, p, "status check")
        return order, "fail"
    if expired and order["status"] in ACTIVE:
        return (await transition(db, order, "expired", reason="payment window ended without a captured payment") if apply else order), "expire"
    return order, "none"


async def cancel(db, order: dict, user: dict, reason: str) -> dict:
    if order["status"] not in ACTIVE:
        F.err(409, "invalid_state", f"A {order['status']} order cannot be cancelled")
    if order.get("provider_order_id"):
        try:
            order, action = await check_order(db, order)
        except G.ProviderError as e:
            F.err(502, f"provider_{e.kind}", f"Could not confirm with the provider that nothing was paid: {e.message}")
        if order["status"] in PAID:
            F.err(409, "already_paid", "This order was paid while you were cancelling it; the payment has been recorded")
    res = await transition(db, order, "cancelled", reason=reason, by=user, allow_from=ACTIVE)
    if not res:
        F.err(409, "invalid_state", "The order changed while cancelling; refresh and check its status")
    return res


# ---------------- webhooks ----------------
async def handle_webhook(db, tid: str, provider: str, raw: bytes, headers) -> tuple[int, dict]:
    a = G.adapter(provider)
    accts = await db.payment_accounts.find({"tenant_id": tid, "provider": provider}).sort("created_at", -1).to_list(50)
    matched = next((x for x in accts if a.verify_webhook(raw, headers, G.decrypt(x["webhook_secret_enc"]))), None)
    if not matched:
        await log_event(action="payments.webhook.rejected", resource="payment_webhook", resource_id=provider, tenant_id=tid, actor=None,
                        metadata={"reason": "invalid_signature", "event_id": headers.get("x-razorpay-event-id")})
        return 400, {"ok": False, "error": "invalid_signature"}
    try:
        ev = a.parse_webhook(raw, headers)
    except ValueError:
        return 400, {"ok": False, "error": "invalid_payload"}
    if not ev["event_id"]:
        return 400, {"ok": False, "error": "missing_event_id"}
    rec = {"tenant_id": tid, "provider": provider, "event_id": ev["event_id"], "type": ev["type"], "account_id": str(matched["_id"]),
           "provider_order_id": ev["provider_order_id"], "provider_payment_id": (ev["payment"] or {}).get("id"),
           "provider_refund_id": (ev["refund"] or {}).get("id"), "status": "processing", "received_at": F.now(), "claimed_at": F.now(), "deliveries": 1}
    try:
        await db.payment_webhook_events.insert_one(rec)
    except DuplicateKeyError:
        claimed = await db.payment_webhook_events.find_one_and_update(
            {"tenant_id": tid, "provider": provider, "event_id": ev["event_id"],
             "$or": [{"status": "failed"}, {"status": "processing", "claimed_at": {"$lte": F.now() - timedelta(seconds=60)}}]},
            {"$set": {"status": "processing", "claimed_at": F.now()}, "$inc": {"deliveries": 1}})
        if not claimed:
            await db.payment_webhook_events.update_one({"tenant_id": tid, "provider": provider, "event_id": ev["event_id"]}, {"$inc": {"deliveries": 1}})
            return 200, {"ok": True, "duplicate": True}
    try:
        result = await _apply_event(db, tid, ev)
    except Exception as e:  # recorded, and the provider retries the delivery
        await db.payment_webhook_events.update_one({"tenant_id": tid, "provider": provider, "event_id": ev["event_id"]},
                                                   {"$set": {"status": "failed", "error": type(e).__name__}})
        return 500, {"ok": False, "error": "processing_failed"}
    await db.payment_webhook_events.update_one({"tenant_id": tid, "provider": provider, "event_id": ev["event_id"]},
                                               {"$set": {"status": "processed", "result": result, "processed_at": F.now()}})
    return 200, {"ok": True, "result": result}


async def _apply_event(db, tid: str, ev: dict) -> str:
    t = ev["type"] or ""
    if t.startswith("refund."):
        r = ev["refund"] or {}
        ref = await db.fee_refunds.find_one({"tenant_id": tid, "gateway": True, "$or": [{"provider_refund_id": r.get("id")}, {"gateway_key": r.get("receipt")}]})
        if not ref:
            return "unknown_refund"
        return await apply_refund_status(db, ref, r)
    order = ev["provider_order_id"] and await db.payment_orders.find_one({"tenant_id": tid, "provider_order_id": ev["provider_order_id"]})
    if not order:
        return "unknown_order"
    p = ev["payment"]
    if t in ("payment.captured", "order.paid") and p and p["status"] == "captured":
        o = await settle(db, order, p, "webhook")
        return "settled" if o["status"] in PAID else "mismatch"
    if t == "payment.failed" and p:
        await record_failure(db, order, p, "webhook")
        return "failed"
    if t == "payment.authorized":
        await transition(db, order, "pending", reason="payment authorised (webhook)", allow_from=["created", "failed"])
        return "authorized"
    return "ignored"


# ---------------- gateway refunds ----------------
async def start_refund(db, r: dict, pay: dict) -> dict:
    """Ask the provider to refund (after the existing two-person approval). Ledger posting waits for provider confirmation."""
    a = G.adapter(pay["provider"])
    try:
        res = await with_creds(db, pay["tenant_id"], pay["account_id"], lambda c: a.create_refund(
            c, pay["provider_payment_id"], amount=r["amount"], key=r["gateway_key"], notes={"tenant_id": pay["tenant_id"], "refund_id": str(r["_id"])}))
    except G.ProviderError as e:
        if e.kind == "unavailable":
            await db.fee_refunds.update_one({"_id": r["_id"]}, {"$set": {"status": "gateway_pending", "last_error": e.message, "gateway_requested_at": F.now()}})
        else:
            await db.fee_refunds.update_one({"_id": r["_id"], "status": {"$in": ["processing", "gateway_pending"]}}, {"$set": {
                "status": "gateway_failed", "provider_status": "rejected", "last_error": e.message}})
        return await db.fee_refunds.find_one({"_id": r["_id"]})
    await db.fee_refunds.update_one({"_id": r["_id"], "status": {"$in": ["processing", "gateway_pending"]}}, {"$set": {
        "status": "gateway_pending", "provider_refund_id": res["id"], "provider_status": res["status"], "gateway_requested_at": F.now(), "last_error": None}})
    return await apply_refund_status(db, await db.fee_refunds.find_one({"_id": r["_id"]}), res) and await db.fee_refunds.find_one({"_id": r["_id"]})


async def apply_refund_status(db, r: dict, res: dict) -> str:
    if res.get("id") and not r.get("provider_refund_id"):
        await db.fee_refunds.update_one({"_id": r["_id"]}, {"$set": {"provider_refund_id": res["id"]}})
    if res["status"] == "failed":
        u = await db.fee_refunds.update_one({"_id": r["_id"], "status": "gateway_pending"}, {"$set": {"status": "gateway_failed", "provider_status": "failed"}})
        if u.modified_count:
            await log_event(action="fees.refund.gateway_failed", resource="fee_refund", resource_id=str(r["_id"]), tenant_id=r["tenant_id"], actor=SYSTEM,
                            metadata={"provider_refund_id": res.get("id"), "amount": r["amount"]})
        return "refund_failed"
    if res["status"] != "processed":
        return "refund_pending"
    claim = await db.fee_refunds.find_one_and_update({"_id": r["_id"], "status": "gateway_pending"}, {"$set": {
        "status": "processing", "provider_status": "processed", "processing_at": F.now(), "provider_confirmed_at": F.now()}}, return_document=ReturnDocument.AFTER)
    if not claim:
        return "refund_already_final"
    actor = {"id": claim.get("approved_by"), "full_name": claim.get("approved_by_name")}
    if not await P.post_refund(db, claim["tenant_id"], claim, actor):
        return "refund_retry_later"
    pay = await db.fee_payments.find_one({"_id": F.oid(claim["payment_id"])})
    order = pay.get("order_id") and await db.payment_orders.find_one({"_id": F.oid(pay["order_id"])})
    if order:
        to = "refunded" if pay["refunded_total"] >= pay["amount"] else "partially_refunded"
        await transition(db, order, to, reason=f"refund {claim.get('provider_refund_id')} confirmed", extra={"refunded_amount": pay["refunded_total"]})
    await log_event(action="fees.refund.gateway_confirmed", resource="fee_refund", resource_id=str(claim["_id"]), tenant_id=claim["tenant_id"], actor=SYSTEM,
                    new_value={"amount": claim["amount"], "provider_refund_id": claim.get("provider_refund_id")}, metadata={"payment_id": claim["payment_id"]})
    return "refund_posted"


async def check_refund(db, r: dict, apply: bool = True) -> str:
    pay = await db.fee_payments.find_one({"_id": F.oid(r["payment_id"])})
    if not apply:
        return "check_refund"
    if not r.get("provider_refund_id"):
        return (await start_refund(db, r, pay))["status"]
    a = G.adapter(pay["provider"])
    res = await with_creds(db, pay["tenant_id"], pay["account_id"], lambda c: a.fetch_refund(c, pay["provider_payment_id"], r["provider_refund_id"]))
    return await apply_refund_status(db, r, res)


# ---------------- reconciliation ----------------
async def reconcile(db, tid: str, user: dict, dry_run: bool, request=None) -> dict:
    since = F.now() - timedelta(days=7)
    orders = await db.payment_orders.find({"tenant_id": tid, "$or": [
        {"status": {"$in": ACTIVE}}, {"status": {"$in": ["cancelled", "expired"]}, "updated_at": {"$gte": since}},
        {"status": {"$in": PAID}, "updated_at": {"$gte": since}}]}).to_list(500)
    actions, mismatches = [], []
    for o in orders:
        try:
            o2, act = await check_order(db, o, apply=not dry_run)
        except G.ProviderError as e:
            mismatches.append({"type": "provider_error", "order_id": str(o["_id"]), "message": e.message}); continue
        if act != "none":
            actions.append({"order_id": str(o["_id"]), "student_name": o["student_name"], "action": act, "status": o2["status"],
                            "receipt_no": o2.get("receipt_no")})
        if act == "authorized_after_close":
            mismatches.append({"type": "authorized_after_close", "order_id": str(o["_id"]), "message": "A payment was authorised on a cancelled/expired order; it is not captured and the provider releases it automatically"})
        for m in o2.get("mismatches") or []:
            mismatches.append({"type": m["kind"], "order_id": str(o["_id"]), "message": f"Provider payment {m.get('provider_payment_id')} does not match this order; not posted"})
        if o2["status"] in PAID and o2.get("payment_id"):
            pay = await db.fee_payments.find_one({"_id": F.oid(o2["payment_id"])})
            if pay and (pay["amount"] != o2["amount"] or pay["status"] != "recorded"):
                mismatches.append({"type": "local_payment_differs", "order_id": str(o["_id"]), "message": f"Receipt {pay.get('receipt_no')} is {pay['status']} for {pay['amount']}"})
    for r in await db.fee_refunds.find({"tenant_id": tid, "gateway": True, "status": "gateway_pending"}).to_list(500):
        try:
            res = await check_refund(db, r, apply=not dry_run)
            actions.append({"refund_id": str(r["_id"]), "action": res})
        except G.ProviderError as e:
            mismatches.append({"type": "provider_error", "refund_id": str(r["_id"]), "message": e.message})
    run = {"tenant_id": tid, "dry_run": dry_run, "orders_checked": len(orders), "actions": actions, "mismatches": mismatches,
           "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now()}
    run["_id"] = (await db.payment_reconciliation_runs.insert_one(run)).inserted_id
    if not dry_run:
        await log_event(action="payments.reconcile", resource="payment_reconciliation", resource_id=str(run["_id"]), tenant_id=tid, actor=user, request=request,
                        metadata={"orders_checked": len(orders), "actions": len(actions), "mismatches": len(mismatches)})
    return F.out(run)
