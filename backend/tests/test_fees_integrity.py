"""Fees financial-integrity regression tests (Prompt 8 follow-up) on a throwaway database that is dropped afterwards.

Covers interrupted postings + retry/recovery, concurrent duplicate requests, concurrent allocations/refunds, family
collections that fail partway, duplicate-ledger prevention, ambiguous legacy enrollment mapping and the fee bill PDF.
Refuses to run unless MONGO_URL points at a local MongoDB (or a host in TEST_MONGO_ALLOWED_HOSTS).
Run alone: cd backend && python -m pytest tests/test_fees_integrity.py -q
"""
import asyncio
import os
import shutil
import subprocess
import uuid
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
TEST_DB = f"schoolos_test_feeint_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
from bson import ObjectId  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from pymongo.errors import DuplicateKeyError  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services import fee_posting as P  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB and TEST_DB.startswith("schoolos_test_"), "refusing to run outside the isolated test DB"
API = "/api/v1/school/fees"
PW, TPW = "SchoolOwner@123", "Staff@12345"
S: dict = {"jar": {}}
TODAY = __import__("datetime").date.today().isoformat()


@pytest.fixture(scope="module", autouse=True)
def client():
    with TestClient(app, base_url="https://testserver") as c:
        S["c"] = c
        yield c
    P.FAULTS.clear()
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
                if method == "post" and a and str(a[0]).endswith("/demands/generate") and isinstance(body, dict) \
                        and not body.get("dry_run") and "preview_token" not in body:
                    pv = c.post(a[0], json={**body, "dry_run": True})
                    if pv.status_code != 200:
                        return pv
                    kw["json"] = {**body, "preview_token": pv.json()["preview_token"]}
                return getattr(c, method)(*a, **kw)
            return call
    return W()


def _code(r):
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _crash(point, fn):
    """Run a request with an injected interruption at `point`; the request must not complete normally."""
    P.FAULTS.add(point)
    try:
        r = fn()
        assert r.status_code >= 500, f"expected an interruption, got {r.status_code} {r.text[:200]}"
    except P.SimulatedInterruption:
        pass
    assert point not in P.FAULTS, f"fault point {point} was never reached"


def _concurrent(who, calls):
    """Fire requests truly concurrently on the app's own event loop."""
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver", cookies=S["jar"][who]) as ac:
            return await asyncio.gather(*[ac.request(m, u, json=j) for m, u, j in calls])
    return S["c"].portal.call(go)


def _demands(sid):
    return {d["period_key"]: d for d in _as("acc").get(f"{API}/demands", params={"academic_year_id": S["y"], "student_id": sid}).json()}


def _pay(sid, amount, key, **kw):
    return _as("acc").post(f"{API}/payments", json={"student_id": sid, "academic_year_id": S["y"], "amount": amount, "method": "cash",
                                                    "payment_date": TODAY, "idempotency_key": key, **kw})


def _recover():
    r = _as("acc").post(f"{API}/recovery/run", json={"older_than_seconds": 0})
    assert r.status_code == 200, r.text
    return r.json()


def _student(first, dob, cls, section="A", fam=None):
    c = _as("own")
    s = c.post("/api/v1/school/students", json={"first_name": first, "last_name": "Test", "date_of_birth": dob, "force": True}).json()
    assert c.post(f"/api/v1/school/students/{s['id']}/enrollments", json={"academic_year": "2026-27", "class_name": cls, "section": section}).status_code == 201
    if fam:
        assert c.patch(f"/api/v1/school/students/{s['id']}", json={"family_id": fam}).status_code == 200
    return s["id"]


def _assert_ledger_consistent(sid):
    a = _as("acc").get(f"{API}/students/{sid}/account", params={"academic_year_id": S["y"]}).json()
    t = a["totals"]
    assert t["ledger_balance"] == t["outstanding"] - t["advance"], (sid, t)
    keys = [e.get("event_key") for e in _db().fee_ledger.find({"student_id": sid}) if e.get("event_key")]
    assert len(keys) == len(set(keys)), "duplicate ledger event"
    return a


# ======================= setup =======================
def test_00_setup():
    c = S["c"]; c.cookies.clear()
    slug = f"feeint-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": "Owner", "owner_email": email, "owner_password": PW}).status_code == 201
    _login("own", email, PW)
    o = _as("own")
    S["y"] = o.post("/api/v1/school/academic/years", json={"name": "2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    S["c1"] = o.post("/api/v1/school/academic/classes", json={"academic_year_id": S["y"], "name": "Class 1", "code": "1"}).json()["id"]
    o.post("/api/v1/school/academic/sections", json={"academic_year_id": S["y"], "class_id": S["c1"], "name": "A"})
    for who, role in (("acc", "accountant"), ("acc2", "accountant"), ("prin", "principal"), ("tch", "teacher")):
        assert o.post("/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"{who} user", "password": TPW, "role": role}).status_code in (200, 201)
        _login(who, f"{who}@{slug}.example.com", TPW)
    S["fam"] = o.post("/api/v1/school/families", json={"family_name": "Verma"}).json()["id"]
    S["s1"] = _student("Asha", "2016-01-01", "Class 1", fam=S["fam"])
    S["s2"] = _student("Ravi", "2018-01-01", "Class 1", fam=S["fam"])
    S["s3"] = _student("Meera", "2017-01-01", "Class 1")
    acc = _as("acc")
    assert acc.put(f"{API}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]}).status_code == 200
    S["TUI"] = acc.post(f"{API}/heads", json={"name": "Tuition", "code": "TUI", "category": "tuition", "frequency": "monthly", "due_day": 10,
                                              "late_fee": {"enabled": True, "type": "flat", "value": 5000, "grace_days": 0}}).json()["id"]
    S["st"] = acc.post(f"{API}/structures", json={"academic_year_id": S["y"], "name": "All", "items": [{"fee_head_id": S["TUI"], "amount": 100000}]}).json()["id"]
    assert acc.post(f"{API}/structures/{S['st']}/assign", json={"class_ids": [S["c1"]]}).json()["created"] == 3


# ======================= interrupted posting + retry =======================
def test_10_interrupted_demand_generation_is_repaired_on_rerun():
    body = {"academic_year_id": S["y"], "up_to_date": "2026-06-30"}
    _crash("demand.after_insert", lambda: _as("acc").post(f"{API}/demands/generate", json=body))
    assert _db().fee_demands.count_documents({}) == 1 and _db().fee_ledger.count_documents({}) == 0, "demand saved, ledger pending"
    st = _as("acc").get(f"{API}/recovery/status", params={"older_than_seconds": 0}).json()
    assert st["found"]["unposted_ledger_records"] == 1 and not st["healthy"]
    r = _as("acc").post(f"{API}/demands/generate", json=body).json()
    assert r["created"] == 8 and r["already_issued"] == 1 and r["ledger_repaired"] == 1
    again = _as("acc").post(f"{API}/demands/generate", json=body).json()
    assert again["created"] == 0 and again["already_issued"] == 9 and again["ledger_repaired"] == 0
    assert _db().fee_demands.count_documents({}) == 9 and _db().fee_ledger.count_documents({"entry_type": "demand"}) == 9
    assert _as("acc").get(f"{API}/recovery/status", params={"older_than_seconds": 0}).json()["healthy"]


def test_11_interrupted_payment_completes_on_retry_without_duplicates():
    sid = S["s1"]
    body = dict(auto_allocate=True)
    _crash("payment.after_allocation", lambda: _pay(sid, 150000, "int-pay-0001", **body))
    p = _db().fee_payments.find_one({"idempotency_key": "int-pay-0001"})
    assert p["status"] == "posting" and not p["receipt_no"]
    assert _demands(sid)["2026-04"]["paid"] == 100000 and _demands(sid)["2026-05"]["paid"] == 0
    r = _pay(sid, 150000, "int-pay-0001", **body).json()
    assert r["duplicate"] and r["status"] == "recorded" and r["receipt_no"] and r["unallocated"] == 0
    r2 = _pay(sid, 150000, "int-pay-0001", **body).json()
    assert r2["receipt_no"] == r["receipt_no"]
    d = _demands(sid)
    assert d["2026-04"]["paid"] == 100000 and d["2026-05"]["paid"] == 50000 and d["2026-05"]["status"] == "partially_paid"
    assert _db().fee_payments.count_documents({"student_id": sid}) == 1
    assert _db().fee_ledger.count_documents({"entry_type": "payment", "payment_id": r["id"]}) == 1
    _assert_ledger_consistent(sid)


def test_12_crash_before_ledger_and_abandoned_payment_are_recovered():
    sid = S["s2"]
    _crash("payment.before_ledger", lambda: _pay(sid, 30000, "int-pay-0002", auto_allocate=True))
    pid = str(_db().fee_payments.find_one({"idempotency_key": "int-pay-0002"})["_id"])
    assert _db().fee_ledger.count_documents({"payment_id": pid}) == 0
    _crash("payment.after_insert", lambda: _pay(sid, 20000, "int-pay-0003", auto_allocate=True))
    assert _db().fee_payments.find_one({"idempotency_key": "int-pay-0003"})["status"] == "posting"
    rep = _recover()
    assert rep["fixed"]["interrupted_payments"] == 1 and rep["fixed"]["unposted_ledger_records"] >= 1
    p3 = _db().fee_payments.find_one({"idempotency_key": "int-pay-0003"})
    assert p3["status"] == "recorded" and p3["receipt_no"] and sum(a["amount"] for a in p3["allocations"]) == 20000
    assert _db().fee_ledger.count_documents({"payment_id": pid, "entry_type": "payment"}) == 1
    assert _recover()["fixed"] == {}, "second recovery run finds nothing"
    assert _demands(sid)["2026-04"]["paid"] == 50000
    _assert_ledger_consistent(sid)


def test_13_interrupted_late_fee_and_adjustment():
    _crash("late_fee.after_item", lambda: _as("acc").post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": TODAY}))
    first = _db().fee_ledger.count_documents({"entry_type": "late_fee"})
    assert first == 1
    r = _as("acc").post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": TODAY}).json()
    total = _db().fee_ledger.count_documents({"entry_type": "late_fee"})
    assert total == first + r["demands_charged"]
    assert _as("acc").post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": TODAY}).json()["demands_charged"] == 0
    assert all(d["late_fee"] in (0, 5000) for d in _as("acc").get(f"{API}/demands", params={"academic_year_id": S["y"]}).json())
    d = _demands(S["s3"])["2026-06"]
    body = {"demand_id": d["id"], "kind": "decrease", "amount": 4000, "reason": "Rounding off", "idempotency_key": "int-adj-0001"}
    _crash("adjustment.before_status", lambda: _as("acc").post(f"{API}/adjustments", json=body))
    assert _db().fee_adjustments.find_one({"idempotency_key": "int-adj-0001"})["status"] == "approved"
    r = _as("acc").post(f"{API}/adjustments", json=body).json()
    assert r["duplicate"] and r["status"] == "applied"
    assert _demands(S["s3"])["2026-06"]["outstanding"] == d["outstanding"] - 4000
    assert _db().fee_ledger.count_documents({"entry_type": "adjustment", "ref_id": r["id"]}) == 1
    _crash("adjustment.after_insert", lambda: _as("acc").post(f"{API}/adjustments", json={**body, "idempotency_key": "int-adj-0002", "amount": 1000}))
    assert _recover()["fixed"]["unapplied_adjustments"] == 1
    assert _demands(S["s3"])["2026-06"]["outstanding"] == d["outstanding"] - 5000
    _assert_ledger_consistent(S["s3"])


def test_14_interrupted_refund_reversal_and_allocation():
    sid = S["s3"]
    adv = _pay(sid, 90000, "int-pay-adv1").json()
    rf = _as("acc").post(f"{API}/refunds", json={"payment_id": adv["id"], "amount": 20000, "method": "cash", "reason": "Excess paid",
                                                 "refund_date": TODAY, "idempotency_key": "int-ref-0001"}).json()
    assert _as("acc").post(f"{API}/refunds", json={"payment_id": adv["id"], "amount": 20000, "method": "cash", "reason": "Excess paid",
                                                   "refund_date": TODAY, "idempotency_key": "int-ref-0001"}).json()["duplicate"]
    _crash("refund.after_plan", lambda: _as("acc2").post(f"{API}/refunds/{rf['id']}/approve", json={}))
    assert _db().fee_refunds.find_one({"_id": ObjectId(rf["id"])})["status"] == "processing"
    busy = _as("acc").post(f"{API}/payments/{adv['id']}/allocate", json={"auto_allocate": True})
    assert busy.status_code == 409, "a payment with an unfinished refund cannot be changed concurrently"
    rep = _recover()
    assert rep["fixed"]["interrupted_payment_changes"] == 1
    p = _as("acc").get(f"{API}/payments/{adv['id']}").json()
    assert p["refunded_total"] == 20000 and p["unallocated"] == 70000 and not p.get("pending_op")
    assert _db().fee_refunds.find_one({"_id": ObjectId(rf["id"])})["status"] == "approved"
    rf2 = _as("acc").post(f"{API}/refunds", json={"payment_id": adv["id"], "amount": 10000, "method": "cash", "reason": "Second excess", "refund_date": TODAY, "idempotency_key": "int-ref-0002"}).json()
    _crash("refund.before_finalize", lambda: _as("prin").post(f"{API}/refunds/{rf2['id']}/approve", json={}))
    assert _recover()["fixed"]["interrupted_refunds"] == 1
    assert _db().fee_refunds.find_one({"_id": ObjectId(rf2["id"])})["status"] == "approved"
    assert _db().fee_ledger.count_documents({"entry_type": "refund", "payment_id": adv["id"]}) == 2
    _crash("allocate.after_item", lambda: _as("acc").post(f"{API}/payments/{adv['id']}/allocate", json={"auto_allocate": True}))
    _recover()
    p = _as("acc").get(f"{API}/payments/{adv['id']}").json()
    assert p["unallocated"] == 60000 - sum(a["amount"] for a in p["allocations"]) and p["allocations"]
    pay = _pay(sid, 15000, "int-pay-rev1", auto_allocate=True).json()
    paid_before = sum(d["paid"] for d in _demands(sid).values())
    _crash("reverse.after_item", lambda: _as("acc").post(f"{API}/payments/{pay['id']}/reverse", json={"reason": "Wrong student"}))
    _recover()
    assert _as("acc").get(f"{API}/payments/{pay['id']}").json()["status"] == "reversed"
    assert sum(d["paid"] for d in _demands(sid).values()) == paid_before - 15000
    assert _db().fee_ledger.count_documents({"entry_type": "payment_reversal", "payment_id": pay["id"]}) == 1
    _assert_ledger_consistent(sid)


# ======================= concurrency =======================
def test_20_concurrent_duplicate_payment_requests():
    sid = S["s2"]
    body = {"student_id": sid, "academic_year_id": S["y"], "amount": 10000, "method": "cash", "payment_date": TODAY,
            "idempotency_key": "conc-dup-0001", "auto_allocate": True}
    seq_before = _db().counters.find_one({"_id": {"$regex": ":RCPT:"}})["seq"]
    rs = _concurrent("acc", [("POST", f"{API}/payments", body)] * 6)
    seq_after = _db().counters.find_one({"_id": {"$regex": ":RCPT:"}})["seq"]
    assert seq_after == seq_before + 1, "duplicate requests do not consume receipt numbers"
    assert all(r.status_code == 201 for r in rs), [r.text for r in rs]
    assert len({r.json()["id"] for r in rs}) == 1 and len({r.json()["receipt_no"] for r in rs}) == 1
    assert _db().fee_payments.count_documents({"idempotency_key": "conc-dup-0001"}) == 1
    assert _db().fee_ledger.count_documents({"payment_id": rs[0].json()["id"]}) == 1
    receipts = [p["receipt_no"] for p in _db().fee_payments.find({"receipt_no": {"$type": "string"}})]
    assert len(receipts) == len(set(receipts)), "receipt numbers are unique"
    _assert_ledger_consistent(sid)


def test_21_concurrent_allocations_never_over_allocate():
    sid = S["s2"]
    d = _demands(sid)["2026-05"]
    amt = d["outstanding"]
    calls = [("POST", f"{API}/payments", {"student_id": sid, "academic_year_id": S["y"], "amount": amt, "method": "cash", "payment_date": TODAY,
                                          "idempotency_key": f"conc-alloc-{i:04d}", "allocations": [{"demand_id": d["id"], "amount": amt}]}) for i in range(5)]
    rs = _concurrent("acc", calls)
    ok = [r for r in rs if r.status_code == 201]
    assert len(ok) == 1 and all(r.status_code in (409, 422) for r in rs if r.status_code != 201), [r.status_code for r in rs]
    d2 = _demands(sid)["2026-05"]
    assert d2["outstanding"] == 0 and d2["paid"] == d["paid"] + amt
    assert _as("acc").get(f"{API}/payments", params={"academic_year_id": S["y"], "student_id": sid}).json()[0]["id"] == ok[0].json()["id"]
    adv = _pay(sid, 40000, "conc-adv-0001").json()
    rs = _concurrent("acc", [("POST", f"{API}/payments/{adv['id']}/allocate", {"auto_allocate": True})] * 4)
    assert sum(r.status_code == 200 for r in rs) == 1 and all(r.status_code == 409 for r in rs if r.status_code != 200)
    p = _as("acc").get(f"{API}/payments/{adv['id']}").json()
    assert p["unallocated"] + sum(a["amount"] for a in p["allocations"]) == 40000
    for dd in _demands(sid).values():
        assert 0 <= dd["paid"] <= dd["net"] and dd["outstanding"] == dd["net"] - dd["paid"]
    _assert_ledger_consistent(sid)


def test_22_concurrent_refunds_never_over_refund():
    sid = S["s1"]
    pay = _pay(sid, 50000, "conc-ref-pay1").json()
    calls = [("POST", f"{API}/refunds", {"payment_id": pay["id"], "amount": 30000, "method": "cash", "reason": f"Parallel refund {i}",
                                         "refund_date": TODAY, "idempotency_key": f"conc-ref-req-{i}"}) for i in range(3)]
    reqs = [r.json()["id"] for r in _concurrent("acc", calls) if r.status_code == 201]
    assert reqs
    rs = _concurrent("acc2", [("POST", f"{API}/refunds/{rid}/approve", {}) for rid in reqs] * 2)
    assert sum(r.status_code == 200 for r in rs) == 1, [(r.status_code, r.text[:80]) for r in rs]
    p = _as("acc").get(f"{API}/payments/{pay['id']}").json()
    assert p["refunded_total"] == 30000 and p["unallocated"] == 20000 and not p.get("pending_op")
    approved = _db().fee_refunds.count_documents({"payment_id": pay["id"], "status": "approved"})
    assert approved == 1 and _db().fee_ledger.count_documents({"entry_type": "refund", "payment_id": pay["id"]}) == 1
    assert _db().fee_refunds.count_documents({"payment_id": pay["id"], "status": "processing"}) == 0
    _assert_ledger_consistent(sid)


def test_23_concurrent_late_fee_runs_charge_once():
    acc = _as("acc")
    assert acc.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-07-31"}).json()["created"] == 3
    before = _db().fee_ledger.count_documents({"entry_type": "late_fee"})
    rs = _concurrent("acc", [("POST", f"{API}/late-fees/apply", {"academic_year_id": S["y"], "as_of": TODAY})] * 4)
    charged = sum(r.json()["demands_charged"] for r in rs)
    assert _db().fee_ledger.count_documents({"entry_type": "late_fee"}) == before + charged
    assert all(d["late_fee"] in (0, 5000) for d in acc.get(f"{API}/demands", params={"academic_year_id": S["y"]}).json())


# ======================= family collections =======================
def test_30_family_collection_interrupted_then_completed_by_retry():
    body = {"academic_year_id": S["y"], "method": "cash", "payment_date": TODAY, "idempotency_key": "fam-int-0001",
            "shares": [{"student_id": S["s1"], "amount": 5000}, {"student_id": S["s2"], "amount": 6000}]}
    _crash("family.after_share", lambda: _as("acc").post(f"{API}/families/{S['fam']}/payments", json=body))
    b = _as("acc").get(f"{API}/payment-batches", params={"academic_year_id": S["y"], "status": "incomplete"}).json()
    assert len(b) == 1 and b[0]["status"] == "processing" and [s["status"] for s in b[0]["shares"]] == ["completed", "pending"]
    r = _as("acc").post(f"{API}/families/{S['fam']}/payments", json=body).json()
    assert r["status"] == "completed" and len(r["payments"]) == 2 and r["total"] == 11000
    assert [p["duplicate"] for p in r["payments"]] == [True, False]
    assert _db().fee_payments.count_documents({"group_id": "FAM-fam-int-0001"}) == 2
    assert _as("acc").post(f"{API}/families/{S['fam']}/payments", json={**body, "shares": body["shares"][:1]}).status_code == 409


def test_31_family_collection_partial_failure_is_reported_and_retryable():
    d = _demands(S["s2"])["2026-07"]
    bid = _db().fee_payment_batches.insert_one({
        "tenant_id": _db().fee_payment_batches.find_one()["tenant_id"], "family_id": S["fam"], "idempotency_key": "fam-part-0001",
        "group_id": "FAM-fam-part-0001", "academic_year_id": S["y"], "method": "cash", "payment_date": TODAY, "status": "processing",
        "shares": [{"student_id": S["s1"], "student_name": "Asha", "amount": 7000, "allocations": [], "auto_allocate": True,
                    "payment_key": "fam-part-0001:s1", "status": "pending"},
                   {"student_id": S["s2"], "student_name": "Ravi", "amount": d["outstanding"] + 999999, "auto_allocate": False,
                    "allocations": [{"demand_id": d["id"], "amount": d["outstanding"] + 999999}], "payment_key": "fam-part-0001:s2", "status": "pending"}],
        "total": 0, "created_at": P.F.now()}).inserted_id
    r = _as("acc").post(f"{API}/payment-batches/{bid}/retry", json={}).json()
    assert r["status"] == "partial" and len(r["payments"]) == 1 and r["failed"][0]["student_id"] == S["s2"] and r["failed"][0]["error"]
    st = _as("acc").get(f"{API}/recovery/status", params={"older_than_seconds": 0}).json()
    assert st["found"]["family_collections_needing_retry"] == 1
    r2 = _as("acc").post(f"{API}/payment-batches/{bid}/retry", json={"as_advance": True}).json()
    assert r2["status"] == "completed" and len(r2["payments"]) == 2 and not r2["failed"]
    s2pay = next(p for p in r2["payments"] if p["student_id"] == S["s2"])
    assert s2pay["unallocated"] == s2pay["amount"] and not s2pay["duplicate"]
    assert _as("tch").post(f"{API}/payment-batches/{bid}/retry", json={}).status_code == 403
    for sid in (S["s1"], S["s2"]):
        _assert_ledger_consistent(sid)


# ======================= ledger =======================
def test_40_duplicate_ledger_events_are_impossible():
    e = _db().fee_ledger.find_one({"event_key": {"$type": "string"}})
    with pytest.raises(DuplicateKeyError):
        _db().fee_ledger.insert_one({k: v for k, v in e.items() if k != "_id"})
    d = _db().fee_demands.find_one({"posting_ops.0": {"$exists": True}})
    _db().fee_demands.update_one({"_id": d["_id"]}, {"$set": {"posting_ops.$[].posted": False}})
    n = _db().fee_ledger.count_documents({})
    rep = _recover()
    assert rep["fixed"]["unposted_ledger_records"] == 1 and _db().fee_ledger.count_documents({}) == n, "re-flushing never duplicates"
    for sid in (S["s1"], S["s2"], S["s3"]):
        _assert_ledger_consistent(sid)


# ======================= legacy enrollments =======================
def test_50_ambiguous_legacy_enrollments_are_skipped_and_mappable():
    db = _db(); tid = db.fee_payment_batches.find_one()["tenant_id"]
    dup1 = db.academic_classes.insert_one({"tenant_id": tid, "academic_year_id": S["y"], "name": "Class 9", "code": "9A"}).inserted_id
    db.academic_classes.insert_one({"tenant_id": tid, "academic_year_id": S["y"], "name": "class 9 ", "code": "9B"})
    s4 = _student("Dup", "2015-01-01", "Class 9", section="")
    s5 = _student("Lost", "2015-02-02", "Class 77")
    s6 = _student("Sec", "2015-03-03", "Class 1", section="Z")
    s7 = _student("Twice", "2015-04-04", "Class 1")
    e7 = db.student_enrollments.find_one({"student_id": s7})
    db.student_enrollments.insert_one({**{k: v for k, v in e7.items() if k != "_id"}, "class_name": "Class 9"})
    acc = _as("acc")
    assert acc.post(f"{API}/structures/{S['st']}/assign", json={"student_ids": [s4, s5, s6, s7]}).json()["created"] == 4
    snapshot = {str(d["_id"]): (d["net"], d["paid"], d["enrollment_id"]) for d in db.fee_demands.find()}
    r = acc.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-07-31"}).json()
    assert r["created"] == 0
    why = {x["student_id"]: x["issues"] for x in r["skipped"] if x["reason"] == "enrollment_needs_mapping"}
    assert why[s4] == ["class_ambiguous"] and why[s5] == ["class_unmatched"] and why[s6] == ["section_unmatched"] and "multiple_enrollments" in why[s7]
    assert db.fee_demands.count_documents({"student_id": {"$in": [s4, s5, s6, s7]}}) == 0
    m = acc.get(f"{API}/enrollment-mapping", params={"academic_year_id": S["y"]}).json()
    rows = {x["student_id"]: x for x in m["rows"]}
    assert set(rows) == {s4, s5, s6, s7} and rows[s7]["mappable"] is False and rows[s4]["messages"]
    e4 = rows[s4]["enrollment_id"]
    assert acc.post(f"{API}/enrollment-mapping/{rows[s6]['enrollment_id']}", json={"academic_year_id": S["y"], "class_id": S["c1"]}).status_code == 422
    assert acc.post(f"{API}/enrollment-mapping/{rows[s7]['enrollment_id']}", json={"academic_year_id": S["y"], "class_id": S["c1"]}).status_code == 409
    assert _as("tch").post(f"{API}/enrollment-mapping/{e4}", json={"academic_year_id": S["y"], "class_id": str(dup1)}).status_code == 403
    ok = acc.post(f"{API}/enrollment-mapping/{e4}", json={"academic_year_id": S["y"], "class_id": str(dup1)})
    assert ok.status_code == 200, ok.text
    e = db.student_enrollments.find_one({"_id": ObjectId(e4)})
    assert e["class_id"] == str(dup1) and e["class_name"] == "Class 9" and e["fee_mapping"]["previous"]["class_id"] is None
    r2 = acc.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-07-31"}).json()
    assert r2["created"] == 4 and {d["enrollment_id"] for d in db.fee_demands.find({"student_id": s4})} == {e4}
    assert {str(d["_id"]): (d["net"], d["paid"], d["enrollment_id"]) for d in db.fee_demands.find({"_id": {"$in": [ObjectId(k) for k in snapshot]}})} == snapshot
    assert db.audit_logs.count_documents({"action": "fees.enrollment.map"}) == 1


def test_51_mapping_adds_class_structure_so_regeneration_bills_student():
    s8 = _student("Late", "2015-05-05", "Class 88")
    acc = _as("acc")
    m = acc.get(f"{API}/enrollment-mapping", params={"academic_year_id": S["y"]}).json()
    row = next(x for x in m["rows"] if x["student_id"] == s8)
    sec = next(c for c in m["classes"] if c["id"] == S["c1"])["sections"][0]["id"]
    r = acc.post(f"{API}/enrollment-mapping/{row['enrollment_id']}", json={"academic_year_id": S["y"], "class_id": S["c1"], "section_id": sec}).json()
    assert r["structures_assigned"] == ["All"]
    assert acc.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-07-31"}).json()["created"] == 4


# ======================= fee bill =======================
def test_60_fee_bill_pdf():
    sid = S["s3"]
    r = _as("acc").get(f"{API}/students/{sid}/bill.pdf", params={"academic_year_id": S["y"]})
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and "BILL-" in r.headers["content-disposition"]
    assert _as("tch").get(f"{API}/students/{sid}/bill.pdf", params={"academic_year_id": S["y"]}).status_code == 403
    n = _db().fee_ledger.count_documents({}); np_ = _db().fee_payments.count_documents({})
    if shutil.which("pdftotext"):
        path = f"/tmp/{TEST_DB}.pdf"
        open(path, "wb").write(r.content)
        text = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True).stdout
        acct = _as("acc").get(f"{API}/students/{sid}/account", params={"academic_year_id": S["y"]}).json()
        for needle in ("FEE BILL", "2026-27", "Class 1", "INR", "Tuition", "Outstanding balance", "not a receipt", acct["student"]["admission_number"] or "-",
                       P.F.money(acct["totals"]["outstanding"], "INR"), P.F.money(acct["totals"]["paid"], "INR")):
            assert needle in text, needle
        os.remove(path)
    assert _db().fee_ledger.count_documents({}) == n and _db().fee_payments.count_documents({}) == np_, "printing a bill changes nothing"
    if os.environ.get("FEES_ARTIFACTS"):
        open(os.path.join(os.environ["FEES_ARTIFACTS"], "bill.pdf"), "wb").write(r.content)


def test_70_new_endpoints_are_tenant_isolated():
    c = S["c"]; c.cookies.clear()
    slug = f"feeint-b-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": "Owner B", "owner_email": email, "owner_password": PW}).status_code == 201
    _login("ownb", email, PW)
    b = _as("ownb")
    assert b.get(f"{API}/students/{S['s3']}/bill.pdf", params={"academic_year_id": S["y"]}).status_code == 404
    assert b.get(f"{API}/enrollment-mapping", params={"academic_year_id": S["y"]}).status_code == 404
    e = _db().student_enrollments.find_one({"student_id": S["s3"]})
    assert b.post(f"{API}/enrollment-mapping/{e['_id']}", json={"academic_year_id": S["y"], "class_id": S["c1"]}).status_code == 404
    bid = _db().fee_payment_batches.find_one()["_id"]
    assert b.post(f"{API}/payment-batches/{bid}/retry", json={}).status_code == 404
    assert b.get(f"{API}/payment-batches", params={"academic_year_id": S["y"]}).json() == []
    rep = b.post(f"{API}/recovery/run", json={"older_than_seconds": 0}).json()
    assert rep["healthy"] and rep["fixed"] == {}


# ======================= idempotency of adjustments and refunds =======================
def _open_demand(sid, need):
    return next(d for d in sorted(_demands(sid).values(), key=lambda d: -d["outstanding"]) if d["outstanding"] >= need)


def _audits(rid):
    return _db().audit_logs.count_documents({"resource_id": rid})


def test_80_missing_or_bad_keys_are_rejected():
    d = _open_demand(S["s1"], 1000)
    pay = _pay(S["s3"], 1000, "idem-pay-0080").json()
    n_adj, n_ref = _db().fee_adjustments.count_documents({}), _db().fee_refunds.count_documents({})
    adj = {"demand_id": d["id"], "kind": "decrease", "amount": 100, "reason": "No key given"}
    ref = {"payment_id": pay["id"], "amount": 100, "method": "cash", "reason": "No key given", "refund_date": TODAY}
    for url, body in ((f"{API}/adjustments", adj), (f"{API}/refunds", ref)):
        for bad in ({}, {"idempotency_key": None}, {"idempotency_key": "short"}):
            r = _as("acc").post(url, json={**body, **bad})
            assert r.status_code == 422 and "idempotency_key" in r.json()["error"]["message"], r.text
    assert _db().fee_adjustments.count_documents({}) == n_adj and _db().fee_refunds.count_documents({}) == n_ref


def test_81_retry_returns_original_and_posts_once():
    d = _open_demand(S["s1"], 3000)
    body = {"demand_id": d["id"], "kind": "decrease", "amount": 1500, "reason": "Retry safe decrease", "idempotency_key": "idem-adj-0081"}
    first = _as("acc").post(f"{API}/adjustments", json=body)
    assert first.status_code == 201 and first.json()["status"] == "applied" and not first.json().get("duplicate")
    for _ in range(3):
        again = _as("acc").post(f"{API}/adjustments", json=body).json()
        assert again["id"] == first.json()["id"] and again["duplicate"] and again["status"] == "applied"
    assert _demands(S["s1"])[d["period_key"]]["outstanding"] == d["outstanding"] - 1500
    assert _db().fee_adjustments.count_documents({"idempotency_key": "idem-adj-0081"}) == 1
    assert _db().fee_ledger.count_documents({"ref_id": first.json()["id"]}) == 1 and _audits(first.json()["id"]) == 1
    d2 = _open_demand(S["s1"], 60000)
    big = {"demand_id": d2["id"], "kind": "waiver", "amount": 60000, "reason": "Above-limit waiver", "idempotency_key": "idem-adj-0082"}
    p1 = _as("acc").post(f"{API}/adjustments", json=big).json()
    assert p1["status"] == "pending"
    assert _as("acc").post(f"{API}/adjustments", json=big).json()["id"] == p1["id"]
    pend = [a for a in _as("acc").get(f"{API}/adjustments", params={"academic_year_id": S["y"], "status": "pending"}).json() if a["idempotency_key"] == "idem-adj-0082"]
    assert len(pend) == 1, "a retried approval request appears once in the approval queue"
    assert _as("prin").post(f"{API}/adjustments/{p1['id']}/approve", json={}).json()["status"] == "applied"
    after = _as("acc").post(f"{API}/adjustments", json=big).json()
    assert after["id"] == p1["id"] and after["status"] == "applied" and after["duplicate"]
    assert _demands(S["s1"])[d2["period_key"]]["outstanding"] == d2["outstanding"] - 60000
    assert _db().fee_ledger.count_documents({"ref_id": p1["id"]}) == 1
    assert _db().audit_logs.count_documents({"resource_id": p1["id"], "action": "fees.waiver.request"}) == 1
    pay = _pay(S["s3"], 5000, "idem-pay-0081").json()
    rb = {"payment_id": pay["id"], "amount": 2000, "method": "cash", "reason": "Retry safe refund", "refund_date": TODAY, "idempotency_key": "idem-ref-0081"}
    r1 = _as("acc").post(f"{API}/refunds", json=rb)
    assert r1.status_code == 201 and r1.json()["status"] == "requested"
    r2 = _as("acc").post(f"{API}/refunds", json=rb).json()
    assert r2["id"] == r1.json()["id"] and r2["duplicate"] and r2["status"] == "requested"
    assert _db().fee_refunds.count_documents({"payment_id": pay["id"]}) == 1 and _audits(r1.json()["id"]) == 1
    _assert_ledger_consistent(S["s1"])


def test_82_concurrent_same_key_creates_one_record_and_one_effect():
    d = _open_demand(S["s1"], 2000)
    body = {"demand_id": d["id"], "kind": "decrease", "amount": 700, "reason": "Parallel decrease", "idempotency_key": "idem-adj-conc"}
    rs = _concurrent("acc", [("POST", f"{API}/adjustments", body)] * 6)
    assert all(r.status_code == 201 for r in rs), [r.text[:120] for r in rs]
    ids = {r.json()["id"] for r in rs}
    assert len(ids) == 1 and all(r.json()["id"] and r.json()["demand_id"] == d["id"] for r in rs)
    aid = ids.pop()
    assert sum(not r.json().get("duplicate") for r in rs) == 1
    assert _db().fee_adjustments.count_documents({"idempotency_key": "idem-adj-conc"}) == 1
    assert _demands(S["s1"])[d["period_key"]]["outstanding"] == d["outstanding"] - 700
    assert _db().fee_ledger.count_documents({"ref_id": aid}) == 1 and _audits(aid) == 1
    pay = _pay(S["s3"], 3000, "idem-pay-conc").json()
    rb = {"payment_id": pay["id"], "amount": 3000, "method": "cash", "reason": "Parallel refund", "refund_date": TODAY, "idempotency_key": "idem-ref-conc"}
    rs = _concurrent("acc", [("POST", f"{API}/refunds", rb)] * 6)
    assert all(r.status_code == 201 for r in rs) and len({r.json()["id"] for r in rs}) == 1
    rid = rs[0].json()["id"]
    assert _db().fee_refunds.count_documents({"payment_id": pay["id"]}) == 1 and _audits(rid) == 1
    ap = _concurrent("acc2", [("POST", f"{API}/refunds/{rid}/approve", {})] * 3)
    assert sum(r.status_code == 200 for r in ap) == 1
    p = _as("acc").get(f"{API}/payments/{pay['id']}").json()
    assert p["refunded_total"] == 3000 and _db().fee_ledger.count_documents({"entry_type": "refund", "payment_id": pay["id"]}) == 1
    _assert_ledger_consistent(S["s1"]); _assert_ledger_consistent(S["s3"])


def test_83_same_key_with_different_details_conflicts():
    d = _open_demand(S["s1"], 1000)
    body = {"demand_id": d["id"], "kind": "decrease", "amount": 300, "reason": "Original details", "idempotency_key": "idem-adj-0083"}
    orig = _as("acc").post(f"{API}/adjustments", json=body).json()
    other = _open_demand(S["s3"], 1)
    for change in ({"amount": 301}, {"reason": "Different reason"}, {"kind": "waiver"}, {"demand_id": other["id"]}):
        r = _as("acc").post(f"{API}/adjustments", json={**body, **change})
        assert r.status_code == 409 and _code(r) == "idempotency_key_reused", (change, r.text)
    assert _db().fee_adjustments.count_documents({"idempotency_key": "idem-adj-0083"}) == 1
    assert _demands(S["s1"])[d["period_key"]]["outstanding"] == d["outstanding"] - 300 and _db().fee_ledger.count_documents({"ref_id": orig["id"]}) == 1
    pay = _pay(S["s3"], 2000, "idem-pay-0083").json()
    rb = {"payment_id": pay["id"], "amount": 500, "method": "cash", "reason": "Original refund", "refund_date": TODAY, "idempotency_key": "idem-ref-0083"}
    _as("acc").post(f"{API}/refunds", json=rb)
    for change in ({"amount": 600}, {"method": "upi"}, {"reference_no": "X1"}, {"refund_date": "2026-01-01"}, {"payment_id": _pay(S["s3"], 100, "idem-pay-0083b").json()["id"]}):
        r = _as("acc").post(f"{API}/refunds", json={**rb, **change})
        assert r.status_code == 409 and _code(r) == "idempotency_key_reused", (change, r.text)
    assert _db().fee_refunds.count_documents({"idempotency_key": "idem-ref-0083"}) == 1
    assert _as("acc").post(f"{API}/refunds", json={**rb, "reference_no": ""}).json()["duplicate"], "blank and missing reference are the same request"


def test_84_refund_limits_hold_after_retries():
    pay = _pay(S["s3"], 10000, "idem-pay-0084").json()
    rb = {"payment_id": pay["id"], "amount": 8000, "method": "cash", "reason": "Limit check", "refund_date": TODAY, "idempotency_key": "idem-ref-0084"}
    rid = _as("acc").post(f"{API}/refunds", json=rb).json()["id"]
    for _ in range(3):
        assert _as("acc").post(f"{API}/refunds", json=rb).json()["id"] == rid
    over = _as("acc").post(f"{API}/refunds", json={**rb, "amount": 2001, "idempotency_key": "idem-ref-0084b"})
    assert over.status_code == 422 and _code(over) == "exceeds_refundable", "the pending request is counted once"
    assert _as("acc").post(f"{API}/refunds/{rid}/approve", json={}).status_code == 403, "requester cannot approve"
    assert _as("acc2").post(f"{API}/refunds/{rid}/approve", json={}).json()["status"] == "approved"
    again = _as("acc").post(f"{API}/refunds", json=rb).json()
    assert again["id"] == rid and again["status"] == "approved" and again["duplicate"]
    p = _as("acc").get(f"{API}/payments/{pay['id']}").json()
    assert p["refunded_total"] == 8000 and _db().fee_refunds.count_documents({"payment_id": pay["id"]}) == 1
    assert _db().fee_ledger.count_documents({"entry_type": "refund", "payment_id": pay["id"]}) == 1
    ok = _as("acc").post(f"{API}/refunds", json={**rb, "amount": 2000, "idempotency_key": "idem-ref-0084c"})
    assert ok.status_code == 201
    assert _as("acc").post(f"{API}/refunds", json={**rb, "amount": 1, "idempotency_key": "idem-ref-0084d"}).status_code == 422
    idx = {tuple(i["key"].keys()): i for i in _db().fee_refunds.list_indexes()}
    assert idx[("tenant_id", "idempotency_key")]["unique"]
    idx = {tuple(i["key"].keys()): i for i in _db().fee_adjustments.list_indexes()}
    assert idx[("tenant_id", "idempotency_key")]["unique"]
    _assert_ledger_consistent(S["s3"])
