"""Online payments (Prompt 9) regression tests against a mocked Razorpay API, on a throwaway database dropped afterwards.

No network call is made: the Razorpay adapter is pointed at an in-process fake (httpx.MockTransport) that mimics the
documented REST endpoints, signatures and statuses. Refuses to run unless MONGO_URL points at a local/test MongoDB.
Run alone: cd backend && python -m pytest tests/test_payments.py -q
"""
import asyncio
import hashlib
import hmac
import json
import os
import uuid
from datetime import timedelta
from urllib.parse import urlparse

import pytest
from dotenv import dotenv_values

_ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for _k, _v in _ENV.items():
    os.environ.setdefault(_k, _v)
_ALLOWED = {"localhost", "127.0.0.1", "::1"} | {h.strip() for h in os.environ.get("TEST_MONGO_ALLOWED_HOSTS", "").split(",") if h.strip()}
_URL = os.environ.get("MONGO_URL", "")
_HOSTS = [h.rsplit(":", 1)[0].strip("[]") for h in (urlparse(_URL).netloc.rsplit("@", 1)[-1]).split(",") if h]
if not _URL.startswith("mongodb://") or not _HOSTS or any(h not in _ALLOWED for h in _HOSTS):
    pytest.exit("refusing to run: MONGO_URL is not an explicitly allowed local/test MongoDB", returncode=2)
TEST_DB = f"schoolos_test_pay_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB
os.environ.pop("PAYMENTS_LIVE_ENABLED", None)

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services import fee_posting as P  # noqa: E402
from app.services import fees as F  # noqa: E402
from app.services import payment_gateway as G  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB and TEST_DB.startswith("schoolos_test_"), "refusing to run outside the isolated test DB"
FEES, PAY = "/api/v1/school/fees", "/api/v1/school/payments"
PW, TPW = "SchoolOwner@123", "Staff@12345"
WH_A, WH_B = "whsec_school_a_0123456789abcdef", "whsec_school_b_0123456789abcdef"
S: dict = {"jar": {}}


# ======================= fake Razorpay =======================
class FakeRazorpay:
    def __init__(self):
        self.valid = {("rzp_test_schoolA1", "secretA1xyz"), ("rzp_test_schoolB1", "secretB1xyz")}
        self.orders, self.payments, self.refunds, self.refund_keys = {}, {}, {}, {}
        self.down, self.refund_status, self.calls = False, "pending", []

    def _id(self, p):
        return f"{p}_{uuid.uuid4().hex[:14]}"

    def pay(self, order_id, status="captured", amount=None, **kw):
        o = self.orders[order_id]
        pid = self._id("pay")
        self.payments[pid] = {"id": pid, "entity": "payment", "order_id": order_id, "amount": amount or o["amount"], "currency": o["currency"],
                              "status": status, "method": "upi", "amount_refunded": 0, "card": {"last4": "1111"}, **kw}
        return self.payments[pid]

    def handler(self, req: httpx.Request) -> httpx.Response:
        import base64
        self.calls.append((req.method, req.url.path))
        if self.down:
            return httpx.Response(503, json={"error": {"description": "down"}})
        user, _, pw = base64.b64decode(req.headers["authorization"].split()[1]).decode().partition(":")
        if (user, pw) not in self.valid:
            return httpx.Response(401, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}})
        path, body = req.url.path.removeprefix("/v1"), json.loads(req.content or b"{}")
        parts = path.strip("/").split("/")
        if req.method == "GET" and path == "/orders":
            rc = req.url.params.get("receipt")
            return httpx.Response(200, json={"items": [{**o, "status": "created"} for o in self.orders.values() if rc and o["receipt"] == rc and o["key"] == user]})
        if req.method == "POST" and path == "/orders":
            oid = self._id("order")
            self.orders[oid] = {"id": oid, "amount": body["amount"], "currency": body["currency"], "receipt": body["receipt"], "key": user}
            return httpx.Response(200, json={**self.orders[oid], "status": "created"})
        if parts[0] == "orders" and parts[-1] == "payments":
            if self.orders.get(parts[1], {}).get("key") != user:
                return httpx.Response(400, json={"error": {"description": "The id provided does not exist"}})
            return httpx.Response(200, json={"items": [p for p in self.payments.values() if p["order_id"] == parts[1]]})
        if parts[0] == "payments":
            p = self.payments.get(parts[1])
            if not p:
                return httpx.Response(400, json={"error": {"description": "The id provided does not exist"}})
            if len(parts) == 2:
                return httpx.Response(200, json=p)
            if parts[2] == "capture":
                if p["status"] != "authorized":
                    return httpx.Response(400, json={"error": {"description": "already captured"}})
                p["status"] = "captured"
                return httpx.Response(200, json=p)
            if parts[2] == "refund":
                key = req.headers.get("x-refund-idempotency")
                if key in self.refund_keys:
                    return httpx.Response(200, json=self.refunds[self.refund_keys[key]])
                if body["amount"] > p["amount"] - p["amount_refunded"]:
                    return httpx.Response(400, json={"error": {"description": "exceeds"}})
                rid = self._id("rfnd")
                self.refunds[rid] = {"id": rid, "payment_id": p["id"], "amount": body["amount"], "receipt": body["receipt"], "status": self.refund_status}
                self.refund_keys[key] = rid
                p["amount_refunded"] += body["amount"]
                return httpx.Response(200, json=self.refunds[rid])
            if parts[2] == "refunds":
                return httpx.Response(200, json=self.refunds[parts[3]])
        return httpx.Response(404, json={"error": {"description": "not found"}})


FAKE = FakeRazorpay()
G.RazorpayAdapter.transport = httpx.MockTransport(FAKE.handler)


def webhook_body(event, *, payment=None, refund=None):
    pl = {}
    if payment:
        pl["payment"] = {"entity": payment}
    if refund:
        pl["refund"] = {"entity": refund}
    return json.dumps({"entity": "event", "account_id": "acc_x", "event": event, "contains": list(pl), "payload": pl, "created_at": 1}).encode()


def send_webhook(tid, raw, secret, event_id=None, sig=None):
    sig = sig or hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    c = S["c"]; c.cookies.clear()
    return c.post(f"/api/v1/payments/webhooks/razorpay/{tid}", content=raw,
                  headers={"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": event_id or f"evt_{uuid.uuid4().hex[:12]}", "Content-Type": "application/json"})


# ======================= harness =======================
@pytest.fixture(scope="module", autouse=True)
def client():
    with TestClient(app, base_url="https://testserver") as c:
        S["c"] = c
        yield c
    MongoClient(settings.MONGO_URL).drop_database(TEST_DB)


def _db():
    return MongoClient(settings.MONGO_URL)[TEST_DB]


def _login(who, email, pw):
    c = S["c"]; c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"email": email, "password": pw}).status_code == 200
    S["jar"][who] = dict(c.cookies)


def _as(who):
    class W:
        def __getattr__(self, method):
            def call(*a, **kw):
                c = S["c"]; c.cookies.clear()
                for k, v in S["jar"][who].items():
                    c.cookies.set(k, v)
                body = kw.get("json")
                if method == "post" and str(a[0]).endswith("/demands/generate") and not body.get("dry_run"):
                    pv = c.post(a[0], json={**body, "dry_run": True})
                    kw["json"] = {**body, "preview_token": pv.json()["preview_token"]}
                return getattr(c, method)(*a, **kw)
            return call
    return W()


def _code(r):
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _concurrent(who, calls):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver", cookies=S["jar"].get(who, {})) as ac:
            return await asyncio.gather(*[ac.request(m, u, **kw) for m, u, kw in calls])
    return S["c"].portal.call(go)


def _school(tag, n_students):
    c = S["c"]; c.cookies.clear()
    slug = f"pay-{tag}-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    r = c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                    "owner_full_name": f"Owner {tag}", "owner_email": email, "owner_password": PW})
    assert r.status_code == 201, r.text
    _login(f"own{tag}", email, PW)
    o = _as(f"own{tag}")
    y = o.post("/api/v1/school/academic/years", json={"name": "2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    cid = o.post("/api/v1/school/academic/classes", json={"academic_year_id": y, "name": "Class 1", "code": "1"}).json()["id"]
    o.post("/api/v1/school/academic/sections", json={"academic_year_id": y, "class_id": cid, "name": "A"})
    for who in ("acc", "acc2"):
        assert o.post("/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"{who} {tag}", "password": TPW,
                                                    "role": "accountant"}).status_code in (200, 201)
        _login(f"{who}{tag}", f"{who}@{slug}.example.com", TPW)
    sids = []
    for i in range(n_students):
        s = o.post("/api/v1/school/students", json={"first_name": f"Kid{i}", "last_name": tag, "date_of_birth": "2018-01-01", "force": True}).json()
        assert o.post(f"/api/v1/school/students/{s['id']}/enrollments", json={"academic_year": "2026-27", "class_name": "Class 1", "section": "A"}).status_code == 201
        sids.append(s["id"])
    a = _as(f"acc{tag}")
    assert a.put(f"{FEES}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]}).status_code == 200
    head = a.post(f"{FEES}/heads", json={"name": "Tuition", "code": "TUI", "category": "tuition", "frequency": "monthly", "due_day": 10}).json()["id"]
    st = a.post(f"{FEES}/structures", json={"academic_year_id": y, "name": "C1", "class_ids": [cid], "items": [{"fee_head_id": head, "amount": 100000}]}).json()["id"]
    assert a.post(f"{FEES}/structures/{st}/assign", json={"class_ids": [cid]}).json()["created"] == n_students
    assert a.post(f"{FEES}/demands/generate", json={"academic_year_id": y, "up_to_date": "2026-06-30"}).json()["created"] == 3 * n_students
    tid = _db().tenants.find_one({"slug": slug})["_id"]
    return str(tid), y, sids


def _order(who, sid, key=None, **kw):
    return _as(who).post(f"{PAY}/orders", json={"student_id": sid, "academic_year_id": S["y"], "idempotency_key": key or uuid.uuid4().hex, **kw})


def _counts():
    d = _db()
    return d.fee_payments.count_documents({"channel": "online"}), d.fee_ledger.count_documents({"entry_type": "payment"})


def _demands(sid):
    return {d["period_key"]: d for d in _as("acca").get(f"{FEES}/demands", params={"academic_year_id": S["y"], "student_id": sid}).json()}


# ======================= tests =======================
def test_10_setup():
    S["tid"], S["y"], S["s"] = _school("a", 10)
    S["tidb"], S["yb"], S["sb"] = _school("b", 1)


def test_11_config_permissions_validation_and_secret_storage():
    o, acc = _as("owna"), _as("acca")
    base = {"provider": "razorpay", "mode": "sandbox", "key_id": "rzp_test_schoolA1", "key_secret": "wrongsecret1", "webhook_secret": WH_A}
    assert acc.put(f"{PAY}/config/account", json=base).status_code == 403, "accountants cannot change merchant credentials"
    assert acc.get(f"{PAY}/config").status_code == 403
    assert _code(o.put(f"{PAY}/config/account", json={**base, "mode": "live", "key_id": "rzp_live_x12345", "live_confirmed": True})) == "live_disabled"
    assert _code(o.put(f"{PAY}/config/account", json={**base, "key_id": "rzp_live_x12345"})) == "invalid_key_id"
    assert _code(o.put(f"{PAY}/config/account", json={**base, "provider": "stripe"})) == "provider_unavailable", "only implemented providers"
    assert _code(o.put(f"{PAY}/config/account", json={**base, "webhook_secret": None})) == "webhook_secret_required"
    r = o.put(f"{PAY}/config/account", json=base)
    assert r.status_code == 200 and r.json()["version"] == 1
    assert _code(o.put(f"{PAY}/config/settings", json={"enabled": True})) == "account_unverified"
    t = o.post(f"{PAY}/config/test").json()
    assert t["verified_at"] is None and "rejected" in t["verification_error"]
    r = o.put(f"{PAY}/config/account", json={**base, "key_secret": "secretA1xyz", "webhook_secret": None})
    assert r.json()["version"] == 2, "rotating one secret keeps the other"
    assert o.post(f"{PAY}/config/test").json()["verified_at"]
    cfg = o.get(f"{PAY}/config")
    for secret in ("secretA1xyz", "wrongsecret1", WH_A):
        assert secret not in cfg.text, "secrets never reach the browser"
    assert cfg.json()["active_account"]["key_secret_hint"] == "••••1xyz" and len(cfg.json()["history"]) == 2
    raw = _db().payment_accounts.find_one({"version": 2, "tenant_id": S["tid"]})
    assert "key_secret" not in raw and raw["key_secret_enc"] != "secretA1xyz" and G.decrypt(raw["key_secret_enc"]) == "secretA1xyz"
    assert o.put(f"{PAY}/config/settings", json={"enabled": True, "allow_partial": False}).status_code == 200
    assert acc.get(f"{PAY}/status").json()["ready"] is True
    ob = _as("ownb")
    ob.put(f"{PAY}/config/account", json={**base, "key_id": "rzp_test_schoolB1", "key_secret": "secretB1xyz", "webhook_secret": WH_B})
    ob.post(f"{PAY}/config/test")
    assert ob.put(f"{PAY}/config/settings", json={"enabled": True}).status_code == 200


def test_12_order_creation_is_server_priced_and_idempotent():
    s0 = S["s"][0]
    assert _code(_order("acca", s0, amount=999999999)) == "exceeds_outstanding"
    assert _code(_order("acca", s0, amount=50000)) == "partial_not_allowed"
    assert _as("acca").post(f"{PAY}/orders", json={"student_id": s0, "academic_year_id": S["y"], "amount": 300000}).status_code == 422, "key required"
    key = uuid.uuid4().hex
    rs = _concurrent("acca", [("POST", f"{PAY}/orders", {"json": {"student_id": s0, "academic_year_id": S["y"], "idempotency_key": key}})] * 4)
    assert all(r.status_code == 201 for r in rs), [r.text for r in rs]
    ids = {r.json()["id"] for r in rs}
    assert len(ids) == 1 and _db().payment_orders.count_documents({"idempotency_key": key}) == 1
    assert len([o for o in FAKE.orders.values() if o["receipt"] == next(iter(ids))]) == 1, "one provider order"
    o = rs[0].json()
    assert o["amount"] == 300000 and o["currency"] == "INR" and len(o["plan"]) == 3 and o["status"] == "created" and o["provider_order_id"]
    assert _code(_order("acca", s0, key=key, amount=100000)) == "idempotency_conflict"
    assert _code(_order("acca", s0)) == "active_order_exists"
    assert _as("acca").post(f"{PAY}/orders", json={"student_id": s0, "academic_year_id": S["y"], "idempotency_key": uuid.uuid4().hex,
                                                    "amount": 300000, "currency": "USD", "status": "succeeded"}).status_code in (409, 422)
    S["o1"] = o
    pub = S["c"].get(f"/api/v1/public/pay/{o['pay_token']}").json()
    assert pub["checkout"]["key_id"] == "rzp_test_schoolA1" and pub["amount"] == 300000 and "secret" not in json.dumps(pub).lower()
    assert _counts() == (0, 0)


def test_13_invalid_webhooks_are_rejected():
    o = S["o1"]
    p = FAKE.pay(o["provider_order_id"])
    raw = webhook_body("payment.captured", payment=p)
    assert send_webhook(S["tid"], raw, "wrong_secret_0123456789").status_code == 400
    assert send_webhook(S["tid"], raw.replace(b'"upi"', b'"card"'), WH_A, sig=hmac.new(WH_A.encode(), raw, hashlib.sha256).hexdigest()).status_code == 400
    assert send_webhook(S["tidb"], raw, WH_A).status_code == 400, "school B's endpoint does not accept school A's signature"
    assert S["c"].post(f"/api/v1/payments/webhooks/razorpay/{S['tid']}", content=raw,
                       headers={"X-Razorpay-Signature": hmac.new(WH_A.encode(), raw, hashlib.sha256).hexdigest()}).status_code == 400, "event id required"
    assert _counts() == (0, 0) and _db().payment_orders.find_one({"_id": F.oid(o["id"])})["status"] == "created"
    S["p1"] = p


def test_14_verified_webhook_posts_once_under_duplicates_and_concurrency():
    o, p = S["o1"], S["p1"]
    raw = webhook_body("payment.captured", payment=p)
    sig = hmac.new(WH_A.encode(), raw, hashlib.sha256).hexdigest()
    hdr = {"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_cap_1", "Content-Type": "application/json"}
    rs = _concurrent("x", [("POST", f"/api/v1/payments/webhooks/razorpay/{S['tid']}", {"content": raw, "headers": hdr})] * 5)
    assert all(r.status_code == 200 for r in rs), [r.text for r in rs]
    assert send_webhook(S["tid"], raw, WH_A, "evt_cap_1").json()["duplicate"] is True
    raw2 = webhook_body("order.paid", payment=p)
    assert send_webhook(S["tid"], raw2, WH_A, "evt_paid_1").status_code == 200, "a second event for the same capture"
    assert _counts() == (1, 1), "one payment, one ledger credit"
    pay = _db().fee_payments.find_one({"channel": "online"})
    assert pay["status"] == "recorded" and pay["receipt_no"] and pay["amount"] == 300000 and pay["method"] == "online"
    assert pay["provider_payment_id"] == p["id"] and pay["order_id"] == o["id"] and pay["academic_year_id"] == S["y"]
    assert all(d["status"] == "paid" for d in _demands(S["s"][0]).values())
    od = _as("acca").get(f"{PAY}/orders/{o['id']}").json()
    assert od["status"] == "succeeded" and od["receipt_no"] == pay["receipt_no"]
    assert _db().payment_webhook_events.find_one({"event_id": "evt_cap_1"})["deliveries"] == 6
    acct = _as("acca").get(f"{FEES}/students/{S['s'][0]}/account", params={"academic_year_id": S["y"]}).json()
    assert [x["receipt_no"] for x in acct["payments"]] == [pay["receipt_no"]], "one receipt, in the existing student account"
    assert _as("acca").get(f"{FEES}/payments/{pay['_id']}/receipt.pdf").status_code == 200
    S["pay1"] = str(pay["_id"])


def test_15_out_of_order_events_never_downgrade():
    o, p = S["o1"], S["p1"]
    send_webhook(S["tid"], webhook_body("payment.failed", payment={**p, "status": "failed"}), WH_A)
    send_webhook(S["tid"], webhook_body("payment.authorized", payment={**p, "status": "authorized"}), WH_A)
    assert _db().payment_orders.find_one({"_id": F.oid(o["id"])})["status"] == "succeeded"
    assert _code(_as("acca").post(f"{PAY}/orders/{o['id']}/cancel", json={"reason": "late cancel"})) == "invalid_state"
    assert _counts() == (1, 1)


def test_16_failed_then_retry_partial_payment_and_browser_return():
    s1 = S["s"][1]
    _as("owna").put(f"{PAY}/config/settings", json={"enabled": True, "allow_partial": True})
    assert _code(_order("acca", s1, amount=50)) == "below_minimum"
    o = _order("acca", s1, amount=150000).json()
    assert [a["amount"] for a in o["plan"]] == [100000, 50000], "partial amounts fill the oldest demands first"
    tok = o["pay_token"]
    assert S["c"].post(f"/api/v1/public/pay/{tok}/attempt").json()["status"] == "pending"
    bad = FAKE.pay(o["provider_order_id"], status="failed", error_code="BAD_REQUEST_ERROR", error_description="Payment declined")
    send_webhook(S["tid"], webhook_body("payment.failed", payment=bad), WH_A)
    od = _db().payment_orders.find_one({"_id": F.oid(o["id"])})
    assert od["status"] == "failed" and od["attempts"][0]["error_description"] == "Payment declined"
    assert _counts() == (1, 1), "a failed attempt creates no payment, receipt or ledger credit"
    assert S["c"].post(f"/api/v1/public/pay/{tok}/attempt").json()["status"] == "pending", "a failed order can be retried"
    good = FAKE.pay(o["provider_order_id"])
    sig = hmac.new(b"secretA1xyz", f"{o['provider_order_id']}|{good['id']}".encode(), hashlib.sha256).hexdigest()
    ret = lambda s: S["c"].post(f"/api/v1/public/pay/{tok}/return", json={"provider_order_id": o["provider_order_id"], "provider_payment_id": good["id"], "signature": s})
    assert ret("0" * 64).status_code == 400 and _counts() == (1, 1), "unverified browser return changes nothing"
    r = ret(sig)
    assert r.status_code == 200 and r.json()["status"] == "succeeded" and r.json()["receipt_no"] and r.json()["checkout"] is None
    ds = _demands(s1)
    assert ds["2026-04"]["status"] == "paid" and ds["2026-05"]["outstanding"] == 50000 and ds["2026-06"]["paid"] == 0
    assert _counts() == (2, 2)


def test_17_expiry_cancel_and_late_capture():
    s2 = S["s"][2]
    o = _order("acca", s2).json()
    _db().payment_orders.update_one({"_id": F.oid(o["id"])}, {"$set": {"expires_at": F.now() - timedelta(minutes=1)}})
    dry = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": True}).json()
    assert any(a["order_id"] == o["id"] and a["action"] == "expire" for a in dry["actions"])
    assert _db().payment_orders.find_one({"_id": F.oid(o["id"])})["status"] == "created", "dry run changes nothing"
    _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False})
    assert _db().payment_orders.find_one({"_id": F.oid(o["id"])})["status"] == "expired"
    pub = S["c"].get(f"/api/v1/public/pay/{o['pay_token']}").json()
    assert pub["status"] == "expired" and pub["checkout"] is None
    assert _code(S["c"].post(f"/api/v1/public/pay/{o['pay_token']}/attempt")) == "not_payable"
    assert _counts() == (2, 2)
    late = FAKE.pay(o["provider_order_id"])
    assert send_webhook(S["tid"], webhook_body("payment.captured", payment=late), WH_A).status_code == 200
    od = _db().payment_orders.find_one({"_id": F.oid(o["id"])})
    assert od["status"] == "succeeded" and od["late_capture"] is True and _counts() == (3, 3), "captured money is never dropped"
    s3 = S["s"][3]
    c = _order("acca", s3).json()
    assert _as("acca").post(f"{PAY}/orders/{c['id']}/cancel", json={"reason": "parent paid cash"}).json()["status"] == "cancelled"
    assert _counts() == (3, 3)
    S["s3_cancelled"] = c


def test_18_reconciliation_repairs_missed_and_interrupted_postings():
    s3 = S["s"][3]
    o = _order("acca", s3).json()
    p = FAKE.pay(o["provider_order_id"])
    dry = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": True}).json()
    assert any(a.get("order_id") == o["id"] and a["action"] == "settle" for a in dry["actions"]) and _counts() == (3, 3)
    P.FAULTS.add("gateway.after_payment_insert")
    r = send_webhook(S["tid"], webhook_body("payment.captured", payment=p), WH_A, "evt_fault_1")
    assert r.status_code == 500, "interrupted processing is reported so the provider retries"
    assert _db().fee_payments.find_one({"order_id": o["id"]})["status"] == "posting"
    rec = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False}).json()
    assert any(a.get("order_id") == o["id"] and a["action"] == "post_payment" for a in rec["actions"])
    assert send_webhook(S["tid"], webhook_body("payment.captured", payment=p), WH_A, "evt_fault_1").status_code == 200, "redelivery is safe"
    again = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False}).json()
    assert not any(a.get("order_id") == o["id"] for a in again["actions"])
    assert _db().fee_payments.count_documents({"order_id": o["id"]}) == 1 and _counts() == (4, 4)
    assert _db().fee_payments.find_one({"order_id": o["id"]})["status"] == "recorded"
    s4 = S["s"][4]
    m = _order("acca", s4).json()
    wrong = FAKE.pay(m["provider_order_id"], amount=100)
    send_webhook(S["tid"], webhook_body("payment.captured", payment=wrong), WH_A)
    md = _db().payment_orders.find_one({"_id": F.oid(m["id"])})
    assert md["status"] == "created" and md["mismatches"][0]["kind"] == "captured_payment_mismatch" and _counts() == (4, 4)
    rec = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False}).json()
    assert any(x["type"] == "captured_payment_mismatch" and x["order_id"] == m["id"] for x in rec["mismatches"])
    assert _as("tcha").post(f"{PAY}/reconcile", json={}).status_code in (401, 403) if "tcha" in S["jar"] else True


def test_19_gateway_refunds_need_approval_and_provider_confirmation():
    pid, acc, acc2 = S["pay1"], _as("acca"), _as("acc2a")
    req = lambda amt, method="gateway", key=None: acc.post(f"{FEES}/refunds", json={"payment_id": pid, "amount": amt, "method": method, "reason": "Sibling left school",
                                                                                   "refund_date": F.now().date().isoformat(), "idempotency_key": key or uuid.uuid4().hex})
    assert _code(req(50000, "cash")) == "invalid_method"
    key = uuid.uuid4().hex
    r1 = req(50000, key=key).json()
    assert req(50000, key=key).json()["id"] == r1["id"], "idempotent refund request"
    assert _code(acc.post(f"{FEES}/refunds/{r1['id']}/approve", json={})) == "same_person"
    led = _db().fee_ledger.count_documents({"entry_type": "refund"})
    a = acc2.post(f"{FEES}/refunds/{r1['id']}/approve", json={}).json()
    assert a["status"] == "gateway_pending" and a["provider_refund_id"], "requested at the provider, not yet confirmed"
    assert _db().fee_ledger.count_documents({"entry_type": "refund"}) == led and _db().fee_payments.find_one({"_id": F.oid(pid)})["refunded_total"] == 0
    assert _code(req(260000)) == "exceeds_refundable", "pending gateway refunds count against the refundable amount"
    assert _code(acc.post(f"{FEES}/payments/{pid}/reverse", json={"reason": "wrong entry here"})) == "online_payment"
    pr = FAKE.refunds[a["provider_refund_id"]]
    pr["status"] = "processed"
    raw = webhook_body("refund.processed", refund=pr)
    rs = _concurrent("x", [("POST", f"/api/v1/payments/webhooks/razorpay/{S['tid']}", {"content": raw, "headers": {
        "X-Razorpay-Signature": hmac.new(WH_A.encode(), raw, hashlib.sha256).hexdigest(), "X-Razorpay-Event-Id": "evt_rf_1"}})] * 3)
    assert all(r.status_code == 200 for r in rs)
    rf = _db().fee_refunds.find_one({"_id": F.oid(r1["id"])})
    assert rf["status"] == "approved" and rf["provider_status"] == "processed"
    assert _db().fee_ledger.count_documents({"entry_type": "refund"}) == led + 1
    assert _db().fee_payments.find_one({"_id": F.oid(pid)})["refunded_total"] == 50000
    assert _db().payment_orders.find_one({"_id": F.oid(S["o1"]["id"])})["status"] == "partially_refunded"
    r2 = req(250000).json()
    FAKE.down = True
    a2 = acc2.post(f"{FEES}/refunds/{r2['id']}/approve", json={}).json()
    assert a2["status"] == "gateway_pending" and not a2.get("provider_refund_id"), "provider outage: approved and queued, nothing posted"
    FAKE.down, FAKE.refund_status = False, "processed"
    _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False})
    _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False})
    rf2 = _db().fee_refunds.find_one({"_id": F.oid(r2["id"])})
    assert rf2["status"] == "approved" and len([x for x in FAKE.refunds.values() if x["receipt"] == rf2["gateway_key"]]) == 1
    assert _db().fee_payments.find_one({"_id": F.oid(pid)})["refunded_total"] == 300000
    assert _db().payment_orders.find_one({"_id": F.oid(S["o1"]["id"])})["status"] == "refunded"
    assert _db().fee_ledger.count_documents({"entry_type": "refund"}) == led + 2
    FAKE.refund_status = "pending"
    p2 = _db().fee_payments.find_one({"order_id": {"$ne": S["o1"]["id"]}, "channel": "online"})
    r3 = acc.post(f"{FEES}/refunds", json={"payment_id": str(p2["_id"]), "amount": 1000, "method": "gateway", "reason": "Test failure path",
                                          "refund_date": F.now().date().isoformat(), "idempotency_key": uuid.uuid4().hex}).json()
    a3 = acc2.post(f"{FEES}/refunds/{r3['id']}/approve", json={}).json()
    send_webhook(S["tid"], webhook_body("refund.failed", refund={**FAKE.refunds[a3["provider_refund_id"]], "status": "failed"}), WH_A)
    assert _db().fee_refunds.find_one({"_id": F.oid(r3["id"])})["status"] == "gateway_failed"
    assert _db().fee_ledger.count_documents({"entry_type": "refund"}) == led + 2


def test_20_rotation_keeps_history_and_tenant_isolation():
    o = _as("owna")
    FAKE.valid.add(("rzp_test_schoolA2", "secretA2xyz"))
    FAKE.valid.discard(("rzp_test_schoolA1", "secretA1xyz"))
    for x in FAKE.orders.values():
        if x["key"] == "rzp_test_schoolA1":
            x["key"] = "rzp_test_schoolA2"  # same merchant, regenerated key
    o.put(f"{PAY}/config/account", json={"provider": "razorpay", "mode": "sandbox", "key_id": "rzp_test_schoolA2", "key_secret": "secretA2xyz",
                                        "webhook_secret": "whsec_school_a_rotated_99999999"})
    o.post(f"{PAY}/config/test")
    old = _db().payment_orders.find_one({"_id": F.oid(S["o1"]["id"])})
    assert _db().payment_accounts.find_one({"_id": F.oid(old["account_id"])})["status"] == "retired", "history keeps the processing account"
    assert _as("acca").post(f"{PAY}/orders/{S['s3_cancelled']['id']}/check").status_code == 200, "old orders still reconcile after key rotation"
    new = _order("acca", S["s"][2] if False else S["s"][1]).json()
    assert new["account_id"] != old["account_id"], "new orders use the new account"
    pb = FAKE.pay(new["provider_order_id"])
    raw = webhook_body("payment.captured", payment=pb)
    assert send_webhook(S["tid"], raw, WH_A).status_code == 400, "a new account's order is not settled by a previous account's secret"
    assert send_webhook(S["tid"], raw, "whsec_school_a_rotated_99999999").status_code == 200
    ob, accb = _as("ownb"), _as("accb")
    assert accb.get(f"{PAY}/orders/{S['o1']['id']}").status_code == 404
    assert accb.get(f"{PAY}/orders").json() == []
    assert _code(accb.post(f"{PAY}/orders", json={"student_id": S["s"][4], "academic_year_id": S["y"], "idempotency_key": uuid.uuid4().hex})) == "not_found"
    assert accb.post(f"{PAY}/orders/{S['o1']['id']}/cancel", json={"reason": "cross tenant"}).status_code == 404
    rb = accb.post(f"{FEES}/refunds", json={"payment_id": S["pay1"], "amount": 100, "method": "gateway", "reason": "cross tenant",
                                           "refund_date": F.now().date().isoformat(), "idempotency_key": uuid.uuid4().hex})
    assert rb.status_code == 404
    assert ob.get(f"{PAY}/config").json()["active_account"]["key_id"] == "rzp_test_schoolB1"
    ordb = _as("accb").post(f"{PAY}/orders", json={"student_id": S["sb"][0], "academic_year_id": S["yb"], "idempotency_key": uuid.uuid4().hex}).json()
    assert FAKE.orders[ordb["provider_order_id"]]["key"] == "rzp_test_schoolB1", "school B's orders use school B's own merchant account"
    pbb = FAKE.pay(ordb["provider_order_id"])
    assert send_webhook(S["tid"], webhook_body("payment.captured", payment=pbb), WH_A).json()["result"] == "unknown_order"
    assert _db().payment_orders.find_one({"_id": F.oid(ordb["id"])})["status"] == "created", "school A's endpoint cannot settle school B's order"
    assert send_webhook(S["tidb"], webhook_body("payment.captured", payment=pbb), WH_B).status_code == 200
    assert _db().fee_payments.find_one({"order_id": ordb["id"]})["tenant_id"] == S["tidb"]


def test_21_platform_controls_providers():
    c = S["c"]; c.cookies.clear()
    _login("sa", os.environ["PLATFORM_SUPERADMIN_EMAIL"], os.environ["PLATFORM_SUPERADMIN_PASSWORD"])
    assert _as("acca").get("/api/v1/platform/payment-providers").status_code == 403
    sa = _as("sa")
    assert [p["code"] for p in sa.get("/api/v1/platform/payment-providers").json()["providers"]] == ["razorpay"]
    assert sa.put("/api/v1/platform/payment-providers/stripe", json={"enabled": True}).status_code == 404
    sa.put("/api/v1/platform/payment-providers/razorpay", json={"enabled": False})
    assert _code(_order("acca", S["s"][4])) in ("provider_disabled", "active_order_exists")
    assert _as("owna").get(f"{PAY}/config").json()["providers"] == []
    sa.put("/api/v1/platform/payment-providers/razorpay", json={"enabled": True})


# ======================= follow-up: races, account binding, refund mismatches, interruptions, old records =======================
WH_A2, WH_A3 = "whsec_school_a_rotated_99999999", "whsec_school_a_third_secret_777777"


def _one(**q):
    return _db().payment_orders.find_one({"tenant_id": S["tid"], **q})


def d_pay(order):
    return _db().fee_payments.find_one({"order_id": order["id"]})


def _capture(order, secret):
    p = FAKE.pay(order["provider_order_id"])
    assert send_webhook(S["tid"], webhook_body("payment.captured", payment=p), secret).status_code == 200
    return d_pay(order)


def test_22_demand_reservation_is_atomic_across_different_keys():
    s5, d = S["s"][5], _db()
    rs = _concurrent("acca", [("POST", f"{PAY}/orders", {"json": {"student_id": s5, "academic_year_id": S["y"], "idempotency_key": uuid.uuid4().hex}})
                              for _ in range(6)])
    codes = sorted(r.status_code for r in rs)
    assert codes == [201] + [409] * 5, [r.text for r in rs]
    assert all(_code(r) == "active_order_exists" for r in rs if r.status_code == 409)
    won = next(r.json() for r in rs if r.status_code == 201)
    assert d.payment_orders.count_documents({"student_id": s5, "status": {"$in": ["created", "pending", "failed"]}}) == 1
    assert d.payment_demand_locks.count_documents({"order_id": won["id"]}) == 3
    _as("acca").post(f"{PAY}/orders/{won['id']}/cancel", json={"reason": "reissue"})
    assert d.payment_demand_locks.count_documents({"order_id": won["id"]}) == 0, "closing an order frees its demands"
    nxt = _order("acca", s5)
    assert nxt.status_code == 201
    d.payment_orders.update_one({"_id": F.oid(nxt.json()["id"])}, {"$set": {"expires_at": F.now() - timedelta(minutes=20)}})
    again = _order("acca", s5)
    assert again.status_code == 201 and d.payment_demand_locks.count_documents({"order_id": again.json()["id"]}) == 3, "an expired holder past grace is replaced"
    S["s5_order"] = again.json()
    s6, s7 = S["s"][6], S["s"][7]
    dem6, dem7 = list(_demands(s6).values()), list(_demands(s7).values())
    d.payment_demand_locks.insert_one({"tenant_id": S["tid"], "demand_id": dem6[0]["id"], "order_id": "0" * 24, "at": F.now() - timedelta(seconds=90)})
    r6 = _order("acca", s6)
    assert r6.status_code == 201 and d.payment_demand_locks.find_one({"demand_id": dem6[0]["id"]})["order_id"] == r6.json()["id"], "orphan lock from a crash is taken over"
    S["s6_order"] = r6.json()
    d.payment_demand_locks.insert_one({"tenant_id": S["tid"], "demand_id": dem7[1]["id"], "order_id": "1" * 24, "at": F.now()})
    assert _code(_order("acca", s7)) == "active_order_exists", "a fresh reservation by an in-flight request is respected"
    assert d.payment_demand_locks.count_documents({"demand_id": {"$in": [x["id"] for x in dem7]}}) == 1, "the loser leaves no partial reservation"
    d.payment_demand_locks.delete_one({"order_id": "1" * 24})


def test_23_webhooks_bind_to_the_orders_own_account_and_dedupe_per_account():
    d, o = _db(), _as("owna")
    m = _one(student_id=S["s"][4], status="created")
    assert d.payment_accounts.find_one({"_id": F.oid(m["account_id"])})["key_id"] == "rzp_test_schoolA1" and S["s5_order"]["account_id"] != m["account_id"]
    fp = FAKE.pay(m["provider_order_id"], status="failed")
    raw = webhook_body("payment.failed", payment=fp)
    assert send_webhook(S["tid"], raw, WH_A2, "evt_shared").status_code == 400, "another saved account's secret cannot act on this order"
    assert send_webhook(S["tid"], raw, WH_A, "evt_shared").json()["result"] == "failed"
    fp2 = FAKE.pay(S["s5_order"]["provider_order_id"], status="failed")
    r = send_webhook(S["tid"], webhook_body("payment.failed", payment=fp2), WH_A2, "evt_shared")
    assert r.status_code == 200 and not r.json().get("duplicate"), "same event id under a different account is a different event"
    recs = list(d.payment_webhook_events.find({"tenant_id": S["tid"], "event_id": "evt_shared"}))
    assert sorted(x["account_id"] for x in recs) == sorted([m["account_id"], S["s5_order"]["account_id"]])
    assert send_webhook(S["tid"], raw, WH_A, "evt_shared").json()["duplicate"] is True
    assert o.put(f"{PAY}/config/account", json={"provider": "razorpay", "mode": "sandbox", "key_id": "rzp_test_schoolA2", "webhook_secret": WH_A3}).json()["version"] == 4
    o.post(f"{PAY}/config/test")
    raw5 = webhook_body("payment.authorized", payment={**fp2, "id": "pay_auth5", "status": "authorized"})
    assert send_webhook(S["tid"], raw5, WH_A3).status_code == 200, "a later secret rotation of the same key id still verifies"
    assert send_webhook(S["tid"], raw5, WH_A2).status_code == 200
    assert send_webhook(S["tid"], raw, WH_A3).status_code == 400, "but never for an order of a different key id"


def test_24_refund_results_must_match_payment_amount_and_refund_id():
    d, acc, acc2 = _db(), _as("acca"), _as("acc2a")
    o7 = _order("acca", S["s"][7]).json()
    pay = _capture(o7, WH_A3)
    assert pay["status"] == "recorded"
    r = acc.post(f"{FEES}/refunds", json={"payment_id": str(pay["_id"]), "amount": 10000, "method": "gateway", "reason": "Fee waiver granted",
                                         "refund_date": F.now().date().isoformat(), "idempotency_key": uuid.uuid4().hex}).json()
    a = acc2.post(f"{FEES}/refunds/{r['id']}/approve", json={}).json()
    assert a["status"] == "gateway_pending" and a["provider_refund_id"]
    pr, led = FAKE.refunds[a["provider_refund_id"]], d.fee_ledger.count_documents({"entry_type": "refund"})
    send = lambda body, secret=WH_A3: send_webhook(S["tid"], webhook_body("refund.processed", refund=body), secret)
    assert send({**pr, "status": "processed"}, WH_A).status_code == 400, "refund events are bound to the payment's account"
    assert send({**pr, "status": "processed", "amount": 9999}).json()["result"] == "refund_mismatch"
    assert send({**pr, "status": "processed", "payment_id": "pay_someoneelse"}).json()["result"] == "refund_mismatch"
    assert send({**pr, "status": "processed", "id": "rfnd_other12345"}).json()["result"] == "refund_mismatch"
    assert send({**pr, "status": "failed", "amount": 1}).json()["result"] == "refund_mismatch", "a mismatched failure cannot fail the refund either"
    rf = d.fee_refunds.find_one({"_id": F.oid(r["id"])})
    assert rf["status"] == "gateway_pending" and {m["kind"] for m in rf["mismatches"]} == {"amount", "payment", "refund_id"}
    assert d.fee_ledger.count_documents({"entry_type": "refund"}) == led and d.fee_payments.find_one({"_id": pay["_id"]})["refunded_total"] == 0
    rep = acc.post(f"{PAY}/reconcile", json={"dry_run": True}).json()
    assert {"refund_amount_mismatch", "refund_payment_mismatch", "refund_refund_id_mismatch"} <= {x["type"] for x in rep["mismatches"]}
    assert send({**pr, "status": "processed"}).json()["result"] == "refund_posted"
    assert d.fee_payments.find_one({"_id": pay["_id"]})["refunded_total"] == 10000 and d.fee_ledger.count_documents({"entry_type": "refund"}) == led + 1


def test_25_provider_order_created_but_id_not_saved_is_recovered_not_duplicated():
    d, s8, s9 = _db(), S["s"][8], S["s"][9]
    key = uuid.uuid4().hex
    P.FAULTS.add("gateway.after_provider_order")
    with pytest.raises(P.SimulatedInterruption):
        _order("acca", s8, key=key)
    lo = d.payment_orders.find_one({"idempotency_key": key})
    assert lo["provider_order_id"] is None and len([x for x in FAKE.orders.values() if x["receipt"] == str(lo["_id"])]) == 1
    assert _code(_order("acca", s8, key=key)) == "order_busy", "a retry inside the claim window waits rather than creating another"
    d.payment_orders.update_one({"_id": lo["_id"]}, {"$set": {"creating_at": F.now() - timedelta(seconds=60)}})
    r = _order("acca", s8, key=key).json()
    assert r["duplicate"] and r["provider_order_id"] and r["recovered_provider_order"] is True
    assert len([x for x in FAKE.orders.values() if x["receipt"] == str(lo["_id"])]) == 1, "the provider order was adopted, not recreated"
    S["s8_order"] = r
    key2 = uuid.uuid4().hex
    P.FAULTS.add("gateway.after_provider_order")
    with pytest.raises(P.SimulatedInterruption):
        _order("acca", s9, key=key2)
    l2 = d.payment_orders.find_one({"idempotency_key": key2})
    d.payment_orders.update_one({"_id": l2["_id"]}, {"$set": {"creating_at": F.now() - timedelta(seconds=60)}})
    dry = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": True}).json()
    assert any(a.get("order_id") == str(l2["_id"]) and a["action"] == "recover_provider_order" for a in dry["actions"])
    assert d.payment_orders.find_one({"_id": l2["_id"]})["provider_order_id"] is None
    rec = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False}).json()
    assert any(a.get("order_id") == str(l2["_id"]) and a["action"] == "recovered_provider_order" for a in rec["actions"])
    l2 = d.payment_orders.find_one({"_id": l2["_id"]})
    assert l2["provider_order_id"] and len([x for x in FAKE.orders.values() if x["receipt"] == str(l2["_id"])]) == 1
    S["s9_order"] = F.out(l2)


def test_26_bulk_reconciliation_revisits_old_unresolved_records():
    d, old = _db(), F.now() - timedelta(days=30)
    o6 = S["s6_order"]
    d.payment_orders.update_one({"_id": F.oid(o6["id"])}, {"$set": {"status": "expired", "closed_at": old, "updated_at": old, "created_at": old}})
    FAKE.pay(o6["provider_order_id"])
    o9 = S["s9_order"]
    P.FAULTS.add("gateway.after_payment_insert")
    assert send_webhook(S["tid"], webhook_body("payment.captured", payment=FAKE.pay(o9["provider_order_id"])), WH_A3).status_code == 500
    d.payment_orders.update_one({"_id": F.oid(o9["id"])}, {"$set": {"updated_at": old, "created_at": old}})
    o8 = S["s8_order"]
    assert _as("acca").post(f"{PAY}/orders/{o8['id']}/cancel", json={"reason": "no longer needed"}).json()["status"] == "cancelled"
    d.payment_orders.update_one({"_id": F.oid(o8["id"])}, {"$set": {"closed_at": old, "updated_at": old}})
    rec = _as("acca").post(f"{PAY}/reconcile", json={"dry_run": False}).json()
    acts = {a.get("order_id"): a["action"] for a in rec["actions"]}
    assert acts.get(o6["id"]) == "settle" and acts.get(o9["id"]) == "post_payment", rec["actions"]
    six = d.payment_orders.find_one({"_id": F.oid(o6["id"])})
    assert six["status"] == "succeeded" and six["late_capture"] is True and d_pay(o6)["status"] == "recorded"
    assert d_pay(o9)["status"] == "recorded" and d.fee_payments.count_documents({"order_id": o9["id"]}) == 1
    assert d.payment_orders.find_one({"_id": F.oid(o8["id"])})["final_checked_at"], "a closed order is retired only after a final provider check"
    from app.services import online_payments as OP
    left = {str(x["_id"]) for x in d.payment_orders.find(OP._unresolved(S["tid"]))}
    assert o8["id"] not in left and S["s5_order"]["id"] in left
    assert rec["orders_remaining"] == 0

