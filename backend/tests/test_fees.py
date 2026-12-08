"""Fees & Billing (Prompt 8) regression tests, phase by phase, on a throwaway database that is dropped afterwards.

Refuses to run unless MONGO_URL points at a local MongoDB (or a host in TEST_MONGO_ALLOWED_HOSTS).
Run alone: cd backend && python -m pytest tests/test_fees.py -q
"""
import os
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
TEST_DB = f"schoolos_test_fees_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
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
    MongoClient(settings.MONGO_URL).drop_database(TEST_DB)


def _db():
    return MongoClient(settings.MONGO_URL)[TEST_DB]


def _login(who, email, pw):
    c = S["c"]; c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"email": email, "password": pw}).status_code == 200
    S["jar"][who] = dict(c.cookies)


class _Who:
    def __init__(self, who):
        self.who = who

    def __getattr__(self, method):
        def call(*a, **kw):
            c = S["c"]; c.cookies.clear()
            for k, v in S["jar"][self.who].items():
                c.cookies.set(k, v)
            body = kw.get("json")
            if method == "post" and a and str(a[0]).endswith("/demands/generate") and isinstance(body, dict) \
                    and not body.get("dry_run") and "preview_token" not in body:
                pv = getattr(c, method)(a[0], json={**body, "dry_run": True})
                if pv.status_code != 200:
                    return pv
                kw["json"] = {**body, "preview_token": pv.json()["preview_token"]}
            return getattr(c, method)(*a, **kw)
        return call


def _as(who):
    return _Who(who)


def _code(r):
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _school(tag):
    c = S["c"]; c.cookies.clear()
    slug = f"fee-{tag}-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": f"Owner {tag}", "owner_email": email, "owner_password": PW}).status_code == 201
    _login(f"own{tag}", email, PW)
    y = c.post("/api/v1/school/academic/years", json={"name": "2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    return slug, y


def _student(first, dob, cls, fam=None):
    c = S["c"]
    s = c.post("/api/v1/school/students", json={"first_name": first, "last_name": "Test", "date_of_birth": dob, "force": True}).json()
    assert c.post(f"/api/v1/school/students/{s['id']}/enrollments", json={"academic_year": "2026-27", "class_name": cls, "section": "A"}).status_code == 201
    if fam:
        assert c.patch(f"/api/v1/school/students/{s['id']}", json={"family_id": fam}).status_code == 200
    return s["id"]


def _demands(who, sid):
    return {f"{d['fee_head_code']}:{d['period_key']}": d for d in _as(who).get(f"{API}/demands", params={"academic_year_id": S["y"], "student_id": sid}).json()}


# ======================= Phase 1: setup =======================
def test_10_setup_school_users_students():
    slug, S["y"] = _school("a")
    c = _as("owna")
    for cls in ("Class 1", "Class 2"):
        cid = c.post("/api/v1/school/academic/classes", json={"academic_year_id": S["y"], "name": cls, "code": cls[-1]}).json()["id"]
        S[cls] = cid
        c.post("/api/v1/school/academic/sections", json={"academic_year_id": S["y"], "class_id": cid, "name": "A"})
    for who, role in (("acc", "accountant"), ("acc2", "accountant"), ("prin", "principal"), ("tch", "teacher")):
        r = c.post("/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"{who} user", "password": TPW, "role": role})
        assert r.status_code in (200, 201), r.text
    fam = c.post("/api/v1/school/families", json={"family_name": "Sharma"}).json()["id"]
    S["fam"] = fam
    S["s1"] = _student("Elder", "2016-01-01", "Class 1", fam)
    S["s2"] = _student("Younger", "2018-05-05", "Class 1", fam)
    S["s3"] = _student("Solo", "2017-03-03", "Class 2")
    for who in ("acc", "acc2", "prin", "tch"):
        _login(who, f"{who}@{slug}.example.com", TPW)
    S["slug_b"], S["yb"] = _school("b")


def test_11_settings_and_currency():
    c = _as("acc")
    assert c.put(f"{API}/settings", json={"currency": "XYZ"}).status_code == 422
    r = c.put(f"{API}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]})
    assert r.status_code == 200 and r.json()["currency"] == "INR" and r.json()["sibling"]["enabled"] is False
    assert _as("tch").put(f"{API}/settings", json={"currency": "INR"}).status_code == 403


def test_12_fee_heads():
    c = _as("acc")
    mk = lambda **b: c.post(f"{API}/heads", json=b)
    tui = mk(name="Tuition", code="TUI", category="Tuition", frequency="monthly", due_day=10,
             late_fee={"enabled": True, "type": "flat", "value": 5000, "grace_days": 10})
    assert tui.status_code == 201, tui.text
    S["TUI"] = tui.json()["id"]
    S["ANN"] = mk(name="Annual charges", code="ANN", category="annual", frequency="annual").json()["id"]
    S["EXM"] = mk(name="Exam", code="EXM", category="exam", frequency="custom",
                  custom_schedule=[{"key": "T1", "due_date": "2026-06-20", "amount": 30000}, {"key": "T2", "due_date": "2026-12-20", "amount": 30000}],
                  late_fee={"enabled": True, "type": "per_day", "value": 100, "grace_days": 0, "cap": 1000}).json()["id"]
    S["BUS"] = mk(name="Transport", code="BUS", category="transport", frequency="monthly", service_type="transport").json()["id"]
    assert mk(name="Dup", code="tui", category="tuition").status_code == 409
    assert mk(name="Bad", code="BAD", category="x", frequency="weekly").status_code == 422
    assert mk(name="NoCat", code="NOC").status_code == 422
    assert _as("tch").post(f"{API}/heads", json={"name": "X", "code": "X"}).status_code == 403
    c = _as("acc")
    tmp_r = mk(name="Temp", code="TMP", category="misc")
    assert tmp_r.status_code == 201, tmp_r.text
    tmp = tmp_r.json()["id"]
    assert c.post(f"{API}/heads/{tmp}/deactivate").json()["is_active"] is False
    assert c.delete(f"{API}/heads/{tmp}").status_code == 200


def test_13_structures_assignments_transport():
    c = _as("acc")
    st1 = c.post(f"{API}/structures", json={"academic_year_id": S["y"], "name": "Class 1 fees", "class_ids": [S["Class 1"]],
                                            "items": [{"fee_head_id": S["TUI"], "amount": 100000}, {"fee_head_id": S["ANN"], "amount": 500000},
                                                      {"fee_head_id": S["EXM"], "amount": 0}]})
    assert st1.status_code == 201, st1.text
    S["st1"] = st1.json()["id"]
    pv = c.get(f"{API}/structures/{S['st1']}/preview").json()
    assert pv["annual_total"] == 12 * 100000 + 500000 + 60000
    S["st2"] = c.post(f"{API}/structures", json={"academic_year_id": S["y"], "name": "Class 2 fees", "class_ids": [S["Class 2"]],
                                                 "items": [{"fee_head_id": S["TUI"], "amount": 80000}]}).json()["id"]
    r = c.post(f"{API}/structures/{S['st1']}/assign", json={"class_ids": [S["Class 1"]]}).json()
    assert r["created"] == 2
    assert c.post(f"{API}/structures/{S['st1']}/assign", json={"class_ids": [S["Class 1"]]}).json()["already_assigned"] == 2
    r = c.post(f"{API}/structures/{S['st1']}/assign", json={"student_ids": [S["s3"]]}).json()
    assert r["created"] == 0 and r["skipped"][0]["reason"] == "class_not_in_structure"
    assert c.post(f"{API}/structures/{S['st2']}/assign", json={"class_ids": [S["Class 2"]]}).json()["created"] == 1
    route = c.post(f"{API}/transport/routes", json={"name": "Route 1", "code": "R1", "fee_head_id": S["BUS"],
                                                    "stops": [{"name": "Market", "amount": 70000}, {"name": "Park", "amount": 90000}]})
    assert route.status_code == 201, route.text
    assert c.post(f"{API}/transport/routes", json={"name": "Bad", "code": "R2", "fee_head_id": S["TUI"], "stops": [{"name": "x", "amount": 1}]}).status_code == 422
    sub = c.post(f"{API}/transport/subscriptions", json={"student_id": S["s1"], "academic_year_id": S["y"], "route_id": route.json()["id"],
                                                         "stop_name": "Market", "start_date": "2026-06-01"})
    assert sub.status_code == 201 and sub.json()["amount"] == 70000
    assert c.delete(f"{API}/heads/{S['TUI']}").status_code == 409


# ======================= Phase 2: demands, discounts, late fees =======================
def test_20_generation_is_repeat_safe():
    c = _as("acc")
    assert _as("tch").post(f"{API}/demands/generate", json={"academic_year_id": S["y"]}).status_code == 403
    dry = c.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-06-30", "dry_run": True}).json()
    assert dry["created"] == 14 and _db().fee_demands.count_documents({}) == 0
    r = c.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-06-30"}).json()
    assert r["created"] == 14 and r["already_issued"] == 0
    ledger_n = _db().fee_ledger.count_documents({})
    again = c.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-06-30"}).json()
    assert again["created"] == 0 and again["already_issued"] == 14
    assert _db().fee_demands.count_documents({}) == 14 and _db().fee_ledger.count_documents({}) == ledger_n
    d1 = _demands("acc", S["s1"])
    assert {"TUI:2026-04", "TUI:2026-06", "ANN:ANNUAL", "EXM:T1", "BUS:2026-06"} <= set(d1) and "BUS:2026-05" not in d1
    assert d1["EXM:T1"]["gross"] == 30000 and d1["BUS:2026-06"]["service"]["stop_name"] == "Market"
    assert c.put(f"{API}/settings", json={"currency": "USD", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]}).status_code == 409


def test_21_sibling_discount_optional():
    c = _as("acc")
    assert not any(ln["kind"] == "sibling" for d in _demands("acc", S["s2"]).values() for ln in d["discount_lines"])
    r = c.put(f"{API}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"],
                                       "sibling": {"enabled": True, "type": "percent", "value": 10, "fee_head_ids": [S["TUI"]], "eligible_from_rank": 2}})
    assert r.status_code == 200
    assert c.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "up_to_date": "2026-07-31"}).json()["created"] == 4
    d1, d2 = _demands("acc", S["s1"]), _demands("acc", S["s2"])
    assert d2["TUI:2026-07"]["discount"] == 10000 and d2["TUI:2026-07"]["discount_lines"][0]["kind"] == "sibling"
    assert d1["TUI:2026-07"]["discount"] == 0 and d2["ANN:ANNUAL"]["discount"] == 0
    assert d2["TUI:2026-04"]["discount"] == 0, "already issued demands are not silently changed"


def test_22_concessions_and_approval():
    acc, prin = _as("acc"), None
    small = acc.post(f"{API}/concessions", json={"student_id": S["s1"], "academic_year_id": S["y"], "kind": "scholarship", "name": "Merit",
                                                 "type": "flat", "value": 20000, "fee_head_ids": [S["ANN"]], "reason": "Merit list 2026"}).json()
    assert small["status"] == "approved" and small["approval_basis"] == "within_limit" and small["open_demands_updated"] == 1
    assert _demands("acc", S["s1"])["ANN:ANNUAL"]["discount"] == 20000
    big = _as("acc").post(f"{API}/concessions", json={"student_id": S["s3"], "academic_year_id": S["y"], "kind": "concession", "name": "Hardship",
                                                      "type": "percent", "value": 50, "fee_head_ids": [S["TUI"]], "reason": "Family hardship"}).json()
    assert big["status"] == "pending" and big["estimated_value"] == 12 * 40000
    assert _demands("acc", S["s3"])["TUI:2026-04"]["discount"] == 0
    assert _as("acc").post(f"{API}/concessions/{big['id']}/approve", json={}).status_code == 403
    own = _as("prin").post(f"{API}/concessions", json={"student_id": S["s2"], "academic_year_id": S["y"], "name": "Staff ward", "kind": "staff_ward",
                                                       "type": "percent", "value": 100, "reason": "Staff child"}).json()
    r = _as("prin").post(f"{API}/concessions/{own['id']}/approve", json={})
    assert r.status_code == 403 and _code(r) == "same_person"
    assert _as("owna").post(f"{API}/concessions/{own['id']}/reject", json={"note": "no"}).json()["status"] == "rejected"
    prin = _as("prin").post(f"{API}/concessions/{big['id']}/approve", json={"note": "ok"}).json()
    assert prin["status"] == "approved" and prin["approved_by"] and prin["open_demands_updated"] == 4
    assert all(d["discount"] == 40000 for k, d in _demands("acc", S["s3"]).items() if k.startswith("TUI"))
    logs = _db().audit_logs.count_documents({"action": {"$in": ["fees.concession.request", "fees.concession.approve"]}})
    assert logs >= 3


def test_23_late_fees_repeat_safe():
    c = _as("acc")
    r = c.post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": TODAY}).json()
    assert r["demands_charged"] == 14, r
    d3 = _demands("acc", S["s3"])["TUI:2026-04"]
    assert d3["late_fee"] == 5000 and d3["outstanding"] == 80000 - 40000 + 5000
    assert _demands("acc", S["s1"])["EXM:T1"]["late_fee"] == 1000
    assert c.post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": TODAY}).json()["demands_charged"] == 0
    assert c.post(f"{API}/late-fees/apply", json={"academic_year_id": S["y"], "as_of": "2099-01-01"}).status_code == 422


# ======================= Phase 3: payments, receipts, ledger, family =======================
def test_30_partial_payment_allocation_idempotency():
    c = _as("acc")
    apr = _demands("acc", S["s1"])["TUI:2026-04"]
    body = {"student_id": S["s1"], "academic_year_id": S["y"], "amount": 60000, "method": "cash", "payment_date": TODAY,
            "allocations": [{"demand_id": apr["id"], "amount": 60000}], "idempotency_key": "pay-s1-0001", "payer_name": "Mr Sharma"}
    p = c.post(f"{API}/payments", json=body)
    assert p.status_code == 201 and p.json()["receipt_no"].startswith("RCPT-") and p.json()["unallocated"] == 0
    S["pay1"] = p.json()
    again = c.post(f"{API}/payments", json=body).json()
    assert again["duplicate"] and again["receipt_no"] == S["pay1"]["receipt_no"] and _db().fee_payments.count_documents({}) == 1
    apr = _demands("acc", S["s1"])["TUI:2026-04"]
    assert apr["status"] == "partially_paid" and apr["paid"] == 60000 and apr["outstanding"] == 45000
    over = c.post(f"{API}/payments", json={**body, "amount": 50000, "allocations": [{"demand_id": apr["id"], "amount": 50000}], "idempotency_key": "pay-s1-0002"})
    assert over.status_code == 422 and _code(over) == "over_allocation"
    assert c.post(f"{API}/payments", json={**body, "method": "cheque", "allocations": [], "idempotency_key": "pay-s1-0003"}).status_code == 422
    assert _as("tch").post(f"{API}/payments", json={**body, "idempotency_key": "pay-s1-0004"}).status_code == 403


def test_31_advance_and_later_allocation():
    c = _as("acc")
    p = c.post(f"{API}/payments", json={"student_id": S["s1"], "academic_year_id": S["y"], "amount": 200000, "method": "upi", "reference_no": "UPI123",
                                        "payment_date": TODAY, "idempotency_key": "pay-s1-adv1"}).json()
    assert p["unallocated"] == 200000
    acct = c.get(f"{API}/students/{S['s1']}/account", params={"academic_year_id": S["y"]}).json()
    assert acct["totals"]["advance"] == 200000
    assert acct["totals"]["ledger_balance"] == acct["totals"]["outstanding"] - acct["totals"]["advance"]
    a = c.post(f"{API}/payments/{p['id']}/allocate", json={"auto_allocate": True}).json()
    assert a["unallocated"] == 0 and sum(x["amount"] for x in a["allocations"]) == 200000
    assert c.post(f"{API}/payments/{p['id']}/allocate", json={"auto_allocate": True}).status_code == 409
    pdf = c.get(f"{API}/payments/{p['id']}/receipt.pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:4] == b"%PDF"
    S["receipt_pdf"] = pdf.content


def test_32_family_view_and_collection():
    c = _as("acc")
    fam = c.get(f"{API}/families/{S['fam']}/account", params={"academic_year_id": S["y"]}).json()
    assert {s["student_id"] for s in fam["students"]} == {S["s1"], S["s2"]}
    assert fam["totals"]["outstanding"] == sum(s["totals"]["outstanding"] for s in fam["students"])
    body = {"academic_year_id": S["y"], "method": "bank_transfer", "reference_no": "NEFT77", "payment_date": TODAY, "payer_name": "Mrs Sharma",
            "idempotency_key": "fam-sharma-1", "shares": [{"student_id": S["s1"], "amount": 10000}, {"student_id": S["s2"], "amount": 20000}]}
    r = c.post(f"{API}/families/{S['fam']}/payments", json=body).json()
    assert len(r["payments"]) == 2 and len({p["receipt_no"] for p in r["payments"]}) == 2 and r["total"] == 30000
    assert all(p["student_id"] in (S["s1"], S["s2"]) for p in r["payments"])
    S["fam_s2_pay"] = next(p for p in r["payments"] if p["student_id"] == S["s2"])
    assert all(p["duplicate"] for p in c.post(f"{API}/families/{S['fam']}/payments", json=body).json()["payments"])
    bad = c.post(f"{API}/families/{S['fam']}/payments", json={**body, "idempotency_key": "fam-sharma-2", "shares": [{"student_id": S["s3"], "amount": 100}]})
    assert bad.status_code == 422


# ======================= Phase 4: adjustments, waivers, reversals, refunds =======================
def test_40_adjustments_and_waivers():
    c = _as("acc")
    d = _demands("acc", S["s3"])["TUI:2026-04"]
    inc = c.post(f"{API}/adjustments", json={"demand_id": d["id"], "kind": "increase", "amount": 2500, "reason": "Lab breakage", "idempotency_key": "adj-t40-inc"}).json()
    assert inc["status"] == "applied" and _demands("acc", S["s3"])["TUI:2026-04"]["outstanding"] == d["outstanding"] + 2500
    ann = _demands("acc", S["s2"])["ANN:ANNUAL"]
    w = c.post(f"{API}/adjustments", json={"demand_id": ann["id"], "kind": "waiver", "amount": 60000, "reason": "Management waiver", "idempotency_key": "adj-t40-waiv"}).json()
    assert w["status"] == "pending" and _demands("acc", S["s2"])["ANN:ANNUAL"]["outstanding"] == ann["outstanding"]
    assert _as("acc2").post(f"{API}/adjustments/{w['id']}/approve", json={}).status_code == 403
    ok = _as("prin").post(f"{API}/adjustments/{w['id']}/approve", json={"note": "approved"}).json()
    assert ok["status"] == "applied" and _demands("acc", S["s2"])["ANN:ANNUAL"]["outstanding"] == ann["outstanding"] - 60000
    small = c.post(f"{API}/adjustments", json={"demand_id": ann["id"], "kind": "decrease", "amount": 1000, "reason": "Rounding off", "idempotency_key": "adj-t40-small"}).json()
    assert small["status"] == "applied"
    big = c.post(f"{API}/adjustments", json={"demand_id": ann["id"], "kind": "decrease", "amount": 10**9, "reason": "too much", "idempotency_key": "adj-t40-big"})
    assert big.status_code == 422 and _code(big) == "exceeds_outstanding"
    assert _as("tch").post(f"{API}/adjustments", json={"demand_id": ann["id"], "kind": "increase", "amount": 1, "reason": "teacher try", "idempotency_key": "adj-t40-tch"}).status_code == 403


def test_41_payment_reversal():
    c = _as("acc")
    p = S["fam_s2_pay"]
    before = {a["demand_id"]: _as("acc").get(f"{API}/demands", params={"academic_year_id": S["y"], "student_id": S["s2"]}).json() for a in p["allocations"]}
    assert before
    r = c.post(f"{API}/payments/{p['id']}/reverse", json={"reason": "Transfer returned by bank"})
    assert r.status_code == 200 and r.json()["status"] == "reversed"
    assert c.post(f"{API}/payments/{p['id']}/reverse", json={"reason": "again please"}).status_code == 409
    ds = {d["id"]: d for d in c.get(f"{API}/demands", params={"academic_year_id": S["y"], "student_id": S["s2"]}).json()}
    assert sum(ds[a["demand_id"]]["paid"] for a in p["allocations"]) == 0
    assert _db().fee_ledger.count_documents({"entry_type": "payment_reversal", "payment_id": p["id"], "debit": 20000}) == 1
    assert _db().fee_payments.count_documents({"_id": __import__("bson").ObjectId(p["id"])}) == 1, "reversed payments are kept"


def test_42_refunds_two_person():
    c = _as("acc")
    pay = c.post(f"{API}/payments", json={"student_id": S["s3"], "academic_year_id": S["y"], "amount": 100000, "method": "cash",
                                          "payment_date": TODAY, "idempotency_key": "pay-s3-adv"}).json()
    rf = c.post(f"{API}/refunds", json={"payment_id": pay["id"], "amount": 30000, "method": "bank_transfer", "reason": "Excess paid",
                                        "refund_date": TODAY, "reference_no": "RF1", "idempotency_key": "ref-t42-rf1"}).json()
    assert rf["status"] == "requested"
    same = c.post(f"{API}/refunds/{rf['id']}/approve", json={})
    assert same.status_code == 403 and _code(same) == "same_person"
    assert _as("tch").post(f"{API}/refunds/{rf['id']}/approve", json={}).status_code == 403
    ok = _as("acc2").post(f"{API}/refunds/{rf['id']}/approve", json={"note": "verified"}).json()
    assert ok["status"] == "approved" and ok["from_advance"] == 30000 and ok["approved_by"] != ok["requested_by"]
    p2 = c.get(f"{API}/payments/{pay['id']}").json()
    assert p2["unallocated"] == 70000 and p2["refunded_total"] == 30000
    assert c.post(f"{API}/refunds", json={"payment_id": pay["id"], "amount": 80000, "method": "cash", "reason": "too much",
                                          "refund_date": TODAY, "idempotency_key": "ref-t42-big"}).status_code == 422
    apr_before = _demands("acc", S["s1"])["TUI:2026-04"]["outstanding"]
    r2 = c.post(f"{API}/refunds", json={"payment_id": S["pay1"]["id"], "amount": 10000, "method": "cash", "reason": "Fee revised", "refund_date": TODAY, "idempotency_key": "ref-t42-r2"}).json()
    ok2 = _as("prin").post(f"{API}/refunds/{r2['id']}/approve", json={}).json()
    assert ok2["released_allocations"][0]["amount"] == 10000
    assert _demands("acc", S["s1"])["TUI:2026-04"]["outstanding"] == apr_before + 10000
    assert c.post(f"{API}/payments/{S['pay1']['id']}/reverse", json={"reason": "cannot reverse refunded"}).status_code == 409
    led = _db().fee_ledger.find_one({"entry_type": "refund", "ref_id": rf["id"]})
    assert led["debit"] == 30000


# ======================= Phase 5: reports, permissions, tenant isolation =======================
def test_50_reports():
    c = _as("acc")
    r = c.get(f"{API}/reports/dues", params={"academic_year_id": S["y"], "class_id": S["Class 2"]}).json()
    assert r["rows"] and all(x["student_id"] == S["s3"] for x in r["rows"])
    assert r["totals"]["outstanding"] == sum(x["outstanding"] for x in r["rows"])
    o = c.get(f"{API}/reports/dues", params={"academic_year_id": S["y"], "status": "overdue", "fee_head_id": S["TUI"]}).json()
    assert o["rows"] and all(x["overdue"] and x["fee_head_id"] == S["TUI"] for x in o["rows"])
    fam = c.get(f"{API}/reports/dues", params={"academic_year_id": S["y"], "family_id": S["fam"]}).json()
    assert {x["student_id"] for x in fam["rows"]} == {S["s1"], S["s2"]}
    col = c.get(f"{API}/reports/collections", params={"academic_year_id": S["y"], "from_date": TODAY, "to_date": TODAY}).json()
    assert col["by_method"]["upi"] == 200000 and col["totals"]["reversed"] == 20000
    assert c.get(f"{API}/reports/collections", params={"academic_year_id": S["y"], "class_id": S["Class 2"]}).json()["rows"][0]["student_id"] == S["s3"]
    csv = c.get(f"{API}/reports/dues", params={"academic_year_id": S["y"], "format": "csv"})
    assert csv.headers["content-type"].startswith("text/csv") and b"outstanding" in csv.content.splitlines()[0]
    assert _as("tch").get(f"{API}/reports/dues", params={"academic_year_id": S["y"]}).status_code == 403


def test_51_tenant_isolation():
    b = _as("ownb")
    pid = S["pay1"]["id"]
    assert b.get(f"{API}/payments/{pid}").status_code == 404
    assert b.get(f"{API}/students/{S['s1']}/account", params={"academic_year_id": S["y"]}).status_code == 404
    assert b.get(f"{API}/demands", params={"academic_year_id": S["y"]}).json() == []
    assert b.get(f"{API}/heads").json() == []
    assert b.post(f"{API}/demands/generate", json={"academic_year_id": S["y"]}).status_code in (404, 409)
    assert b.post(f"{API}/payments/{pid}/reverse", json={"reason": "cross tenant"}).status_code == 404
    assert b.post(f"{API}/heads", json={"name": "Tuition", "code": "TUI", "category": "tuition"}).status_code == 201, "codes are unique per school only"
    assert b.get(f"{API}/families/{S['fam']}/account", params={"academic_year_id": S["y"]}).status_code == 404
    assert b.get(f"{API}/reports/dues", params={"academic_year_id": S["y"]}).json()["rows"] == []


def test_52_issued_records_never_deleted():
    c = _as("acc")
    assert c.delete(f"{API}/heads/{S['ANN']}").status_code == 409
    assert c.put(f"{API}/structures/{S['st1']}", json={"academic_year_id": S["y"], "name": "x", "items": [{"fee_head_id": S["TUI"], "amount": 1}]}).status_code == 409
    assert _db().fee_demands.count_documents({"tenant_id": {"$exists": True}}) >= 18
    if os.environ.get("FEES_ARTIFACTS"):
        open(os.path.join(os.environ["FEES_ARTIFACTS"], "receipt.pdf"), "wb").write(S["receipt_pdf"])
