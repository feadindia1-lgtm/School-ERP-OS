"""Online payments API (Prompt 9): school payment settings, payment orders, public pay page, provider webhooks, reconciliation."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_FEES_COLLECT, P_FEES_SETUP, P_FEES_VIEW, P_PAYMENTS_CONFIGURE, P_PLATFORM_MANAGE
from app.services import fees as F
from app.services import online_payments as OP
from app.services import payment_gateway as G
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/payments", tags=["payments"])
public_router = APIRouter(prefix="/public/pay", tags=["public-pay"])
webhook_router = APIRouter(prefix="/payments/webhooks", tags=["payment-webhooks"])
platform_router = APIRouter(prefix="/platform/payment-providers", tags=["platform"])
HIDDEN = {"request", "creating_at", "idempotency_key"}


def order_out(o: dict) -> dict:
    return {k: v for k, v in F.out(o).items() if k not in HIDDEN}


async def _order(db, tid: str, oid: str) -> dict:
    o = await db.payment_orders.find_one({"_id": F.oid(oid), "tenant_id": tid})
    if not o:
        F.err(404, "not_found", "Payment order not found")
    return o


def _provider_err(e: G.ProviderError):
    F.err(502 if e.kind == "unavailable" else 409, f"provider_{e.kind}", e.message)


# ---------------- school settings → payments ----------------
@router.get("/status")
async def payment_status(user: dict = Depends(require_permission(P_FEES_VIEW))):
    db, tid = get_db(), user["tenant_id"]
    ps = await OP.get_settings(db, tid)
    acct = await OP.account(db, tid, ps["active_account_id"])
    ready = bool(ps["enabled"] and acct and acct.get("verified_at"))
    return {"enabled": ps["enabled"], "ready": ready, "allow_partial": ps["allow_partial"], "link_validity_hours": ps["link_validity_hours"],
            "provider": acct and acct["provider"], "mode": acct and acct["mode"]}


@router.get("/config")
async def get_config(user: dict = Depends(require_permission(P_PAYMENTS_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    ps = await OP.get_settings(db, tid)
    hist = await db.payment_accounts.find({"tenant_id": tid}).sort("created_at", -1).to_list(50)
    return {"settings": {k: ps[k] for k in ("enabled", "allow_partial", "link_validity_hours", "live_confirmed")},
            "active_account": OP.account_out(next((a for a in hist if str(a["_id"]) == ps["active_account_id"]), None)),
            "history": [OP.account_out(a) for a in hist], "providers": [p for p in await OP.provider_registry(db) if p["enabled"]],
            "live_available": G.live_allowed(), "webhook_path": f"/api/v1/payments/webhooks/razorpay/{tid}",
            "webhook_events": ["payment.authorized", "payment.captured", "payment.failed", "order.paid", "refund.processed", "refund.failed"]}


class AccountIn(BaseModel):
    provider: str
    mode: str = Field(pattern="^(sandbox|live)$")
    key_id: str = Field(min_length=8, max_length=64)
    key_secret: str | None = Field(None, max_length=200)
    webhook_secret: str | None = Field(None, max_length=200)
    live_confirmed: bool = False


@router.put("/config/account")
async def save_account(payload: AccountIn, request: Request, user: dict = Depends(require_permission(P_PAYMENTS_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    if payload.provider not in G.PROVIDERS or not await OP.provider_enabled(db, payload.provider):
        F.err(422, "provider_unavailable", "Choose a payment provider that is available on the platform")
    a = G.adapter(payload.provider)
    key_id = payload.key_id.strip()
    bad = a.validate_keys(payload.mode, key_id)
    if bad:
        F.err(422, "invalid_key_id", bad)
    if payload.mode == "live":
        if not G.live_allowed():
            F.err(409, "live_disabled", "Live payments are not enabled on this deployment. Use sandbox mode until the platform enables live mode.")
        if not payload.live_confirmed:
            F.err(422, "live_confirmation_required", "Confirm that the provider has activated your own merchant account for live payments")
    ps = await OP.get_settings(db, tid)
    prev = await OP.account(db, tid, ps["active_account_id"])
    same = prev and prev["provider"] == payload.provider and prev["mode"] == payload.mode and prev["key_id"] == key_id
    secrets_in = {}
    for f in ("key_secret", "webhook_secret"):
        v = (getattr(payload, f) or "").strip()
        if v:
            if len(v) < (16 if f == "webhook_secret" else 8):
                F.err(422, f"invalid_{f}", f"The {f.replace('_', ' ')} looks too short")
            secrets_in[f] = (G.encrypt(v), G.hint(v))
        elif same:
            secrets_in[f] = (prev[f"{f}_enc"], prev[f"{f}_hint"])
        else:
            F.err(422, f"{f}_required", f"Enter the {f.replace('_', ' ')} for this account")
    if same and not (payload.key_secret or payload.webhook_secret):
        F.err(422, "nothing_changed", "Nothing to change: enter a new secret to rotate it")
    doc = {"tenant_id": tid, "provider": payload.provider, "mode": payload.mode, "key_id": key_id,
           "key_secret_enc": secrets_in["key_secret"][0], "key_secret_hint": secrets_in["key_secret"][1],
           "webhook_secret_enc": secrets_in["webhook_secret"][0], "webhook_secret_hint": secrets_in["webhook_secret"][1],
           "status": "active", "verified_at": None, "verification_error": None, "version": (prev or {}).get("version", 0) + 1,
           "created_by": user["id"], "created_by_name": user.get("full_name"), "created_at": F.now()}
    doc["_id"] = (await db.payment_accounts.insert_one(doc)).inserted_id
    if prev:
        await db.payment_accounts.update_one({"_id": prev["_id"]}, {"$set": {"status": "retired", "retired_at": F.now()}})
    await db.payment_settings.update_one({"tenant_id": tid}, {"$set": {"active_account_id": str(doc["_id"]), "live_confirmed": payload.live_confirmed,
                                                                       "updated_at": F.now()}}, upsert=True)
    await log_event(action="payments.config.account", resource="payment_account", resource_id=str(doc["_id"]), tenant_id=tid, actor=user, request=request,
                    old_value=prev and {"provider": prev["provider"], "mode": prev["mode"], "key_id": prev["key_id"], "version": prev["version"]},
                    new_value={"provider": doc["provider"], "mode": doc["mode"], "key_id": key_id, "version": doc["version"],
                               "rotated": sorted(f for f in ("key_secret", "webhook_secret") if getattr(payload, f))})
    return OP.account_out(doc)


@router.post("/config/test")
async def test_account(request: Request, user: dict = Depends(require_permission(P_PAYMENTS_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    acct = await OP.account(db, tid, (await OP.get_settings(db, tid))["active_account_id"])
    if not acct:
        F.err(409, "no_account", "Save the provider credentials first")
    try:
        await G.adapter(acct["provider"]).verify_credentials(G.creds(acct))
        upd, ok = {"verified_at": F.now(), "verification_error": None}, True
    except G.ProviderError as e:
        upd, ok = {"verified_at": None, "verification_error": e.message}, False
    await db.payment_accounts.update_one({"_id": acct["_id"]}, {"$set": upd})
    await log_event(action="payments.config.test", resource="payment_account", resource_id=str(acct["_id"]), tenant_id=tid, actor=user, request=request,
                    metadata={"ok": ok, "mode": acct["mode"]})
    return OP.account_out(await db.payment_accounts.find_one({"_id": acct["_id"]}))


class PaySettingsIn(BaseModel):
    enabled: bool
    allow_partial: bool = False
    link_validity_hours: int = Field(48, ge=1, le=168)


@router.put("/config/settings")
async def save_settings(payload: PaySettingsIn, request: Request, user: dict = Depends(require_permission(P_PAYMENTS_CONFIGURE))):
    db, tid = get_db(), user["tenant_id"]
    ps = await OP.get_settings(db, tid)
    acct = await OP.account(db, tid, ps["active_account_id"])
    if payload.enabled and not (acct and acct.get("verified_at")):
        F.err(409, "account_unverified", "Save and successfully test the provider connection before switching online payments on")
    await db.payment_settings.update_one({"tenant_id": tid}, {"$set": {**payload.model_dump(), "updated_at": F.now()}}, upsert=True)
    await log_event(action="payments.config.settings", resource="payment_settings", resource_id=tid, tenant_id=tid, actor=user, request=request,
                    old_value={k: ps[k] for k in payload.model_dump()}, new_value=payload.model_dump())
    return await OP.get_settings(db, tid)


# ---------------- payment orders ----------------
class OrderIn(BaseModel):
    student_id: str
    academic_year_id: str
    demand_ids: list[str] | None = None
    amount: int | None = Field(None, gt=0)
    idempotency_key: str = Field(min_length=8, max_length=80)


@router.post("/orders", status_code=201)
async def create_order(payload: OrderIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    o = await OP.create_order(get_db(), user, **payload.model_dump(), request=request)
    return {**order_out(o), "duplicate": o.get("duplicate", False)}


@router.get("/orders")
async def list_orders(academic_year_id: str | None = None, student_id: str | None = None, status: str | None = None,
                      user: dict = Depends(require_permission(P_FEES_VIEW))):
    q = {"tenant_id": user["tenant_id"]}
    for k, v in (("academic_year_id", academic_year_id), ("student_id", student_id), ("status", status)):
        if v:
            q[k] = v
    return [order_out(o) for o in await get_db().payment_orders.find(q).sort("created_at", -1).to_list(500)]


@router.get("/orders/{oid}")
async def get_order(oid: str, user: dict = Depends(require_permission(P_FEES_VIEW))):
    return order_out(await _order(get_db(), user["tenant_id"], oid))


@router.post("/orders/{oid}/check")
async def check_order(oid: str, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db = get_db()
    try:
        o, action = await OP.check_order(db, await _order(db, user["tenant_id"], oid))
    except G.ProviderError as e:
        _provider_err(e)
    return {**order_out(o), "action": action}


class CancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/orders/{oid}/cancel")
async def cancel_order(oid: str, payload: CancelIn, request: Request, user: dict = Depends(require_permission(P_FEES_COLLECT))):
    db, tid = get_db(), user["tenant_id"]
    o = await OP.cancel(db, await _order(db, tid, oid), user, payload.reason)
    await log_event(action="fees.online_order.cancel", resource="payment_order", resource_id=oid, tenant_id=tid, actor=user, request=request,
                    new_value={"reason": payload.reason})
    return order_out(o)


class ReconcileIn(BaseModel):
    dry_run: bool = True


@router.post("/reconcile")
async def reconcile(payload: ReconcileIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    return await OP.reconcile(get_db(), user["tenant_id"], user, payload.dry_run, request)


@router.get("/reconcile/runs")
async def reconcile_runs(user: dict = Depends(require_permission(P_FEES_SETUP))):
    return [F.out(r) for r in await get_db().payment_reconciliation_runs.find({"tenant_id": user["tenant_id"]}).sort("created_at", -1).to_list(20)]


@router.get("/webhook-events")
async def webhook_events(user: dict = Depends(require_permission(P_FEES_SETUP))):
    return [F.out(e) for e in await get_db().payment_webhook_events.find({"tenant_id": user["tenant_id"]}).sort("received_at", -1).to_list(100)]


# ---------------- public pay page (link shared with the family) ----------------
async def _by_token(db, token: str) -> dict:
    o = await db.payment_orders.find_one({"pay_token": token}) if len(token) >= 20 else None
    if not o:
        F.err(404, "not_found", "This payment link is not valid")
    return o


async def _public(db, o: dict) -> dict:
    tenant = await db.tenants.find_one({"_id": F.oid(o["tenant_id"])}) or {}
    expired = OP._aware(o["expires_at"]) <= F.now()
    view = {"school_name": tenant.get("name"), "student_name": o["student_name"], "admission_number": o.get("admission_number"),
            "class_name": o.get("class_name"), "section_name": o.get("section_name"), "amount": o["amount"], "currency": o["currency"],
            "status": "expired" if expired and o["status"] in OP.ACTIVE else o["status"], "expires_at": o["expires_at"].isoformat(),
            "items": [{k: a[k] for k in ("fee_head_name", "period_label", "amount")} for a in o["plan"]], "receipt_no": o.get("receipt_no"),
            "mode": o["mode"], "last_error": o.get("last_error") if o["status"] == "failed" else None, "checkout": None}
    if view["status"] in OP.ACTIVE and o.get("provider_order_id"):
        acct = await OP.account(db, o["tenant_id"], o["account_id"])
        view["checkout"] = G.adapter(o["provider"]).checkout(acct, o, tenant.get("name") or "School")
    return view


@public_router.get("/{token}")
async def public_order(token: str):
    db = get_db()
    return await _public(db, await _by_token(db, token))


@public_router.post("/{token}/attempt")
async def public_attempt(token: str):
    db = get_db()
    o = await _by_token(db, token)
    if OP._aware(o["expires_at"]) <= F.now() or o["status"] not in OP.ACTIVE:
        F.err(409, "not_payable", "This payment link can no longer be used")
    await OP.transition(db, o, "pending", reason="checkout opened", allow_from=["created", "failed"])
    return await _public(db, await db.payment_orders.find_one({"_id": o["_id"]}))


class ReturnIn(BaseModel):
    provider_order_id: str = Field(max_length=80)
    provider_payment_id: str = Field(max_length=80)
    signature: str = Field(max_length=200)


@public_router.post("/{token}/return")
async def public_return(token: str, payload: ReturnIn):
    """Browser return is informational: verify its signature, then confirm with the provider server-side before posting."""
    db = get_db()
    o = await _by_token(db, token)
    acct = await OP.account(db, o["tenant_id"], o["account_id"])
    if payload.provider_order_id != o.get("provider_order_id") or not G.adapter(o["provider"]).verify_checkout(
            G.creds(acct), o["provider_order_id"], payload.provider_payment_id, payload.signature):
        F.err(400, "invalid_signature", "The payment response could not be verified. If money was taken, the school will see it shortly.")
    try:
        o, _ = await OP.check_order(db, o)
    except G.ProviderError:
        return JSONResponse(status_code=202, content={**(await _public(db, o)), "message": "Payment received by the gateway; confirmation is pending."})
    return await _public(db, o)


# ---------------- provider webhooks ----------------
@webhook_router.post("/{provider}/{tenant_id}")
async def provider_webhook(provider: str, tenant_id: str, request: Request):
    db = get_db()
    if provider not in G.PROVIDERS or len(tenant_id) != 24 or not await db.tenants.find_one({"_id": F.oid(tenant_id)}, {"_id": 1}):
        return JSONResponse(status_code=404, content={"ok": False})
    code, body = await OP.handle_webhook(db, tenant_id, provider, await request.body(), request.headers)
    return JSONResponse(status_code=code, content=body)


# ---------------- platform: supported / enabled providers ----------------
@platform_router.get("")
async def list_providers(user: dict = Depends(require_permission(P_PLATFORM_MANAGE))):
    return {"providers": await OP.provider_registry(get_db()), "live_available": G.live_allowed()}


class ProviderIn(BaseModel):
    enabled: bool


@platform_router.put("/{code}")
async def set_provider(code: str, payload: ProviderIn, request: Request, user: dict = Depends(require_permission(P_PLATFORM_MANAGE))):
    if code not in G.PROVIDERS:
        F.err(404, "not_found", "Only implemented providers can be enabled")
    await get_db().payment_providers.update_one({"code": code}, {"$set": {"enabled": payload.enabled, "updated_at": F.now(), "updated_by": user["id"]}}, upsert=True)
    await log_event(action="platform.payment_provider", resource="payment_provider", resource_id=code, actor=user, request=request, new_value=payload.model_dump())
    return {"providers": await OP.provider_registry(get_db())}
