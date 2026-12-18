"""Payroll (Prompt 10) regression tests on a throwaway database that is dropped afterwards.
Run alone: cd backend && python -m pytest tests/test_payroll.py -q
"""
import asyncio
import os
import uuid
from datetime import date, timedelta
from urllib.parse import urlparse

import pytest
from dotenv import dotenv_values

_ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for _k, _v in _ENV.items():
    os.environ.setdefault(_k, _v)
_URL = os.environ.get("MONGO_URL", "")
_HOSTS = [h.rsplit(":", 1)[0].strip("[]") for h in (urlparse(_URL).netloc.rsplit("@", 1)[-1]).split(",") if h]
if not _URL.startswith("mongodb://") or not _HOSTS or any(h not in {"localhost", "127.0.0.1", "::1"} for h in _HOSTS):
    pytest.exit("refusing to run: MONGO_URL is not a local/test MongoDB", returncode=2)
TEST_DB = f"schoolos_test_payroll_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB and TEST_DB.startswith("schoolos_test_"), "refusing to run outside the isolated test DB"
PRL, STF = "/api/v1/school/payroll", "/api/v1/school/staff"
PW, TPW = "SchoolOwner@123", "Staff@12345"
S: dict = {"jar": {}}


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
                return getattr(c, method)(*a, **kw)
            return call
    return W()


def _code(r):
    b = r.json(); dd = b.get("error", {}).get("details") or b.get("detail")
    return dd.get("code") if isinstance(dd, dict) else None


def _concurrent(who, calls):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver", cookies=S["jar"][who]) as ac:
            return await asyncio.gather(*[ac.request(m, u, **kw) for m, u, kw in calls])
    return S["c"].portal.call(go)


def _school(tag):
    c = S["c"]; c.cookies.clear()
    slug = f"prl-{tag}-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": f"Owner {tag}", "owner_email": email, "owner_password": PW}).status_code == 201
    _login(f"own{tag}", email, PW)
    for who, role in (("hr", "hr_officer"), ("prin", "principal"), ("acc", "accountant"), ("t1", "teacher"), ("t2", "teacher")):
        assert _as(f"own{tag}").post("/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"{who} {tag}", "password": TPW,
                                                                    "role": role}).status_code in (200, 201)
        _login(f"{who}{tag}", f"{who}@{slug}.example.com", TPW)
    return slug


def _uid(slug, who):
    return str(_db().users.find_one({"email": f"{who}@{slug}.example.com"})["_id"])


def _emp(owner, first, joining, user_id=None):
    r = _as(owner).post(f"{STF}/employees", json={"first_name": first, "last_name": "Test", "joining_date": joining, "user_id": user_id})
    assert r.status_code == 201, r.text
    return r.json()


def _item(run, eid):
    return next(i for i in run["items"] if i["employee_id"] == eid)


def _seed_attendance(tid, eid, frm, to, skip=(), overrides=None):
    rows, x = [], frm
    while x <= to:
        iso = x.isoformat()
        if x.weekday() < 5 and iso not in skip:
            st = (overrides or {}).get(iso, "present")
            rows.append({"tenant_id": tid, "employee_id": eid, "date": iso, "status": st[0] if isinstance(st, tuple) else st,
                         "is_late": isinstance(st, tuple), "total_minutes": 480})
        x += timedelta(days=1)
    _db().staff_attendance.insert_many(rows)


def test_01_setup():
    slug = _school("a")
    S["slug"] = slug
    tid = str(_db().tenants.find_one({"slug": slug})["_id"]); S["tid"] = tid
    o = _as("owna")
    S["e1"] = _emp("owna", "Asha", "2026-01-01", _uid(slug, "t1"))
    S["e2"] = _emp("owna", "Ravi", "2026-11-16", _uid(slug, "t2"))
    S["e3"] = _emp("owna", "Meena", "2025-06-01")
    cl = o.post(f"{STF}/leave-types", json={"name": "Casual", "code": "CL", "is_paid": True}).json()["id"]
    lwp = o.post(f"{STF}/leave-types", json={"name": "Leave without pay", "code": "LWP", "is_paid": False}).json()["id"]
    e1 = S["e1"]["id"]
    for lt, s, e, approve in ((lwp, "2026-11-17", "2026-11-18", True), (cl, "2026-11-19", "2026-11-19", True), (cl, "2026-11-20", "2026-11-20", False)):
        la = o.post(f"{STF}/leave-applications", json={"employee_id": e1, "leave_type_id": lt, "start_date": s, "end_date": e, "reason": "family"}).json()
        if approve:
            assert o.post(f"{STF}/leave-applications/{la['id']}/approve", json={}).status_code == 200
    late = {f"2026-11-{d:02d}": ("late",) for d in (9, 10, 11, 12, 13)}
    _seed_attendance(tid, e1, date(2026, 11, 1), date(2026, 11, 30), skip=("2026-11-04", "2026-11-17", "2026-11-18", "2026-11-19"),
                     overrides={"2026-11-03": "absent", **late})
    _seed_attendance(tid, S["e2"]["id"], date(2026, 11, 16), date(2026, 11, 30))
    _seed_attendance(tid, S["e3"]["id"], date(2026, 11, 1), date(2026, 11, 30), overrides={"2026-11-10": "half_day"})
    _school("b")


def test_02_configuration_permissions_and_templates():
    hr, t1, acc, prin = _as("hra"), _as("t1a"), _as("acca"), _as("prina")
    comps = {c["code"]: c for c in hr.get(f"{PRL}/components").json()}
    assert {"BASIC", "HRA", "PF", "ESI", "PT", "TDS"} <= set(comps) and comps["PF"]["rules"] == [], "templates start without rates"
    assert t1.get(f"{PRL}/components").status_code == 403 and acc.post(f"{PRL}/pay-groups", json={"name": "X"}).status_code == 403
    assert prin.post(f"{PRL}/runs", json={"period_key": "2026-11", "idempotency_key": uuid.uuid4().hex}).status_code == 403
    g = hr.post(f"{PRL}/pay-groups", json={"name": "Teaching", "lwp_basis": "calendar"}).json()
    w = hr.post(f"{PRL}/pay-groups", json={"name": "Contract", "lwp_basis": "working"}).json()
    assert _code(hr.post(f"{PRL}/pay-groups", json={"name": "Fixed", "lwp_basis": "fixed"})) == "fixed_days_required"
    put = lambda code, **kw: hr.put(f"{PRL}/components/{comps[code]['id']}", json={**{k: comps[code][k] for k in ("code", "name", "kind", "calc_type", "prorate_lwp", "is_statutory")}, **kw})
    assert put("PF", rules=[{"effective_from": "2026-04-01", "base": "components", "base_components": ["BASIC"], "base_cap": 1500000,
                             "employee_pct": 12, "employer_pct": 12}]).status_code == 200
    assert put("ESI", rules=[{"effective_from": "2026-04-01", "max_gross": 2100000, "employee_pct": 0.75, "employer_pct": 3.25}]).status_code == 200
    assert _code(put("PT", rules=[{"effective_from": "2026-04-01"}])) == "rule_incomplete"
    put("PT", rules=[{"effective_from": "2026-04-01", "slabs": [{"min_gross": 0, "max_gross": 1499999, "employee_amount": 0},
                                                                {"min_gross": 1500000, "employee_amount": 20000}]}])
    new = hr.post(f"{PRL}/components", json={"code": "LOAN", "name": "Loan recovery", "kind": "deduction"}).json()
    assert hr.delete(f"{PRL}/components/{new['id']}").json()["deleted"] is True, "unused components can be deleted"
    st = lambda eid, gid, lines, stat, **kw: hr.post(f"{PRL}/structures", json={"employee_id": eid, "effective_from": "2026-04-01", "pay_group_id": gid,
                                                                               "lines": lines, "statutory": stat, "reason": "Initial", **kw})
    r = st(S["e1"]["id"], g["id"], [{"code": "BASIC", "amount": 3000000}, {"code": "HRA", "pct": 40, "of": "BASIC"}, {"code": "TDS", "amount": 100000}], ["PF", "PT"],
           payment={"method": "bank", "account_no": "001122334455", "ifsc": "HDFC0001234", "account_name": "Asha Test"})
    assert r.status_code == 201 and r.json()["payment"]["account_no"] == "••••4455"
    assert _code(st(S["e3"]["id"], g["id"], [{"code": "PF", "amount": 1}], [])) == "invalid_component"
    st(S["e2"]["id"], w["id"], [{"code": "BASIC", "amount": 2000000}], ["ESI", "PF"], payment={"account_no": "998877665544", "ifsc": "SBIN0000001"})
    st(S["e3"]["id"], g["id"], [{"code": "BASIC", "amount": 1000000}], ["PF"], payment={"account_no": "556677889900", "ifsc": "ICIC0000002"})
    S["g"], S["w"], S["comps"] = g, w, comps


def _new_run(who="owna", period="2026-11", **kw):
    return _as(who).post(f"{PRL}/runs", json={"period_key": period, "idempotency_key": uuid.uuid4().hex, **kw})


def test_03_preview_lwp_formulas_and_flags():
    r = _new_run().json()
    again = _new_run()
    assert again.json()["id"] == r["id"] and again.json()["duplicate"], "one regular run per period"
    run = _as("owna").post(f"{PRL}/runs/{r['id']}/compute").json()
    S["run"] = run["id"]
    i1 = _item(run, S["e1"]["id"])
    inp = i1["inputs"]
    assert inp["unpaid_leave"] == 2 and inp["paid_leave"] == 1 and inp["unexplained"] == 1 and inp["missing"] == 1 and inp["pending_leave"] == 1
    assert inp["unpaid_days"] == 2 and inp["basis_days"] == 30 and inp["lates"] == 5 and inp["lwp_late_rule"] == 0
    earn = {e["code"]: e["amount"] for e in i1["earnings"]}
    ded = {x["code"]: x["amount"] for x in i1["deductions"]}
    assert earn == {"BASIC": 2800000, "HRA": 1120000} and i1["gross"] == 3920000
    assert ded == {"TDS": 100000, "PF": 180000, "PT": 20000} and i1["net"] == 3620000
    assert i1["employer_contributions"] == [{"code": "PF", "name": "Provident fund", "amount": 180000}]
    assert any("× (30.0 − 2.0) ÷ 30.0" in f for f in i1["formulas"]) and any("capped" in f for f in i1["formulas"])
    assert any("no attendance record" in f for f in i1["flags"]) and any("not reviewed (no deduction applied)" in f for f in i1["flags"]), \
        "raw absences are flagged, not deducted"
    i2 = _item(run, S["e2"]["id"])
    assert i2["inputs"]["basis"] == "working" and i2["inputs"]["basis_days"] == 21 and i2["inputs"]["not_employed_days"] == 10
    assert i2["earnings"][0]["amount"] == 1047619 and {x["code"]: x["amount"] for x in i2["deductions"]} == {"ESI": 7857, "PF": 125714}
    assert i2["employer_contributions"][0]["amount"] == 34048
    i3 = _item(run, S["e3"]["id"])
    assert i3["inputs"]["unexplained"] == 0.5 and i3["earnings"][0]["amount"] == 1000000 and i3["flags"]


def test_04_attendance_correction_and_stale_preview():
    o, hr = _as("owna"), _as("hra")
    run = o.get(f"{PRL}/runs/{S['run']}").json()
    old_hash = run["preview_hash"]
    c = o.post("/api/v1/school/attendance/corrections", json={"subject_kind": "staff", "subject_id": S["e1"]["id"], "date": "2026-11-03",
                                                              "new_status": "present", "reason": "Was on duty at exam centre"}).json()
    run = o.post(f"{PRL}/runs/{S['run']}/compute").json()
    assert any("correction(s) pending" in f for f in _item(run, S["e1"]["id"])["flags"])
    assert hr.post(f"/api/v1/school/attendance/corrections/{c['id']}/approve", json={}).status_code == 200
    assert _code(o.post(f"{PRL}/runs/{S['run']}/submit", json={"preview_hash": run["preview_hash"]})) in ("stale_preview", "review_required")
    run = o.post(f"{PRL}/runs/{S['run']}/compute").json()
    i1 = _item(run, S["e1"]["id"])
    assert i1["inputs"]["unexplained"] == 0 and i1["inputs"]["pending_corrections"] == 0 and run["preview_hash"] != old_hash


def test_05_auto_lwp_late_rule_and_reviewer_adjustments():
    hr, o = _as("hra"), _as("owna")
    st = hr.get(f"{PRL}/settings").json()
    assert st["auto_lwp_unexplained"] is False, "automatic LWP is off by default"
    body = {k: st[k] for k in ("period_start_day", "pay_day", "pay_in_next_month", "attendance_cutoff_days")}
    hr.put(f"{PRL}/settings", json={**body, "auto_lwp_unexplained": True, "late_rule": {"enabled": True, "grace": 3, "per": 1, "deduct_days": 0.5}})
    run = o.post(f"{PRL}/runs/{S['run']}/compute").json()
    i3, i1 = _item(run, S["e3"]["id"]), _item(run, S["e1"]["id"])
    assert i3["inputs"]["lwp_auto_absence"] == 0.5 and i3["earnings"][0]["amount"] == 1000000 - 16667
    assert i1["inputs"]["lwp_late_rule"] == 1.0 and i1["inputs"]["missing"] == 1, "missing attendance is never auto-deducted"
    assert hr.post(f"{PRL}/attendance-adjustments", json={"employee_id": S["e1"]["id"], "period_key": "2026-11", "lwp_days": 1, "late_waived": 1,
                                                          "reason": "No-show on 4 Nov confirmed; one late excused"}).status_code == 201
    i1 = _item(o.post(f"{PRL}/runs/{S['run']}/compute").json(), S["e1"]["id"])
    assert i1["inputs"]["lwp_late_rule"] == 0.5 and i1["inputs"]["lwp_adjusted"] == 1 and i1["inputs"]["unpaid_days"] == 3.5
    assert i1["inputs"]["unresolved_days"] == 0 and i1["earnings"][0]["amount"] == 3000000 - 350000


def test_06_submit_review_and_two_person_approval():
    o, prin, hr = _as("owna"), _as("prina"), _as("hra")
    run = o.get(f"{PRL}/runs/{S['run']}").json()
    assert _code(o.post(f"{PRL}/runs/{S['run']}/submit", json={"preview_hash": run["preview_hash"]})) == "review_required"
    for i in run["items"]:
        if i["flags"]:
            o.post(f"{PRL}/runs/{S['run']}/review", json={"employee_id": i["employee_id"], "note": "Checked with HR"})
    run = o.post(f"{PRL}/runs/{S['run']}/submit", json={"preview_hash": run["preview_hash"]}).json()
    assert run["status"] == "submitted"
    assert _code(hr.post(f"{PRL}/attendance-adjustments", json={"employee_id": S["e3"]["id"], "period_key": "2026-11", "lwp_days": 1,
                                                                 "reason": "late entry"})) == "period_locked"
    assert _code(o.post(f"{PRL}/runs/{S['run']}/approve", json={})) == "same_person"
    assert hr.post(f"{PRL}/runs/{S['run']}/approve", json={}).status_code == 403, "HR prepares but cannot approve"
    assert prin.post(f"{PRL}/runs/{S['run']}/approve", json={}).json()["status"] == "approved"


def test_07_finalize_requires_reviewed_settings_and_is_idempotent():
    prin, hr = _as("prina"), _as("hra")
    assert _code(prin.post(f"{PRL}/runs/{S['run']}/finalize")) == "settings_not_reviewed"
    hr.post(f"{PRL}/settings/review")
    for g in (S["g"], S["w"]):
        hr.post(f"{PRL}/pay-groups/{g['id']}/review")
    for c in hr.get(f"{PRL}/components").json():
        hr.post(f"{PRL}/components/{c['id']}/review")
    rs = _concurrent("prina", [("POST", f"{PRL}/runs/{S['run']}/finalize", {})] * 4)
    assert all(r.status_code == 200 and r.json()["status"] == "finalized" for r in rs), [r.text for r in rs]
    assert _db().payslips.count_documents({"run_id": S["run"]}) == 3
    assert prin.post(f"{PRL}/runs/{S['run']}/finalize").json()["status"] == "finalized" and _db().payslips.count_documents({"run_id": S["run"]}) == 3
    assert _code(_as("owna").post(f"{PRL}/runs/{S['run']}/compute")) == "invalid_state", "finalized runs are preserved"
    assert _code(hr.post(f"{PRL}/structures", json={"employee_id": S["e1"]["id"], "effective_from": "2026-11-15", "pay_group_id": S["g"]["id"],
                                                     "lines": [{"code": "BASIC", "amount": 3200000}], "reason": "Raise"})) == "period_locked"
    assert hr.post(f"{PRL}/structures", json={"employee_id": S["e1"]["id"], "effective_from": "2026-12-01", "pay_group_id": S["g"]["id"],
                                              "lines": [{"code": "BASIC", "amount": 3200000}], "statutory": ["PF"], "reason": "Raise"}).status_code == 201
    old = _db().salary_structures.find_one({"employee_id": S["e1"]["id"], "effective_from": "2026-04-01"})
    assert old["effective_to"] == "2026-11-30"
    slip = _db().payslips.find_one({"run_id": S["run"], "employee_id": S["e1"]["id"]})
    assert slip["item"]["earnings"][0]["full"] == 3000000, "a later salary change does not touch the finalized payslip"


def test_08_supplemental_correction_and_own_payslips_only():
    o, prin, t1 = _as("owna"), _as("prina"), _as("t1a")
    sup = _new_run(kind="supplemental", reason="Arrears for exam duty", lines=[{"employee_id": S["e1"]["id"], "component_code": "BASIC", "amount": 50000}]).json()
    run = o.post(f"{PRL}/runs/{sup['id']}/compute").json()
    run = o.post(f"{PRL}/runs/{sup['id']}/submit", json={"preview_hash": run["preview_hash"]}).json()
    prin.post(f"{PRL}/runs/{sup['id']}/approve", json={})
    assert prin.post(f"{PRL}/runs/{sup['id']}/finalize").json()["status"] == "finalized"
    mine = t1.get(f"{PRL}/my/payslips").json()
    assert sorted(p["payslip_no"] for p in mine) == sorted([f"PS-2026-11-{S['e1']['employee_code']}", f"PS-2026-11-S1-{S['e1']['employee_code']}"])
    assert all(p["employee_id"] == S["e1"]["id"] for p in mine)
    other = _db().payslips.find_one({"employee_id": S["e3"]["id"]})
    assert t1.get(f"{PRL}/my/payslips/{other['_id']}/pdf").status_code == 404
    assert t1.get(f"{PRL}/my/payslips/{mine[0]['id']}/pdf").status_code == 200
    assert t1.get(f"{PRL}/payslips").status_code == 403 and t1.get(f"{PRL}/runs").status_code == 403
    assert _as("t2a").get(f"{PRL}/my/payslips").json()[0]["employee_id"] == S["e2"]["id"]


def test_09_bank_sheet_and_payment_references_are_retry_safe():
    acc, e1, e3 = _as("acca"), S["e1"]["id"], S["e3"]["id"]
    csv_text = acc.get(f"{PRL}/runs/{S['run']}/bank-sheet.csv").text
    assert "001122334455" in csv_text and "HDFC0001234" in csv_text
    pay = lambda eid, status, ref=None, key=None: acc.post(f"{PRL}/runs/{S['run']}/payments", json={
        "employee_id": eid, "status": status, "reference": ref, "paid_on": "2026-12-01", "note": "bank", "idempotency_key": key or uuid.uuid4().hex})
    assert pay(e1, "failed").json()["status"] == "failed"
    k = uuid.uuid4().hex
    assert pay(e1, "paid", "UTR111", k).json()["status"] == "paid" and pay(e1, "paid", "UTR111", k).json()["duplicate"]
    assert pay(e1, "paid", "UTR111").json()["duplicate"] is True and _code(pay(e1, "paid", "UTR999")) == "already_paid"
    assert _code(pay(e1, "failed")) == "already_paid"
    rs = _concurrent("acca", [("POST", f"{PRL}/runs/{S['run']}/payments", {"json": {"employee_id": e3, "status": "paid", "reference": f"UTR-{n}",
                                                                                    "paid_on": "2026-12-01", "idempotency_key": uuid.uuid4().hex}}) for n in range(4)])
    assert sorted(r.status_code for r in rs) == [200, 409, 409, 409]
    p3 = _db().payroll_payments.find_one({"run_id": S["run"], "employee_id": e3})
    assert p3["status"] == "paid" and len(p3["attempts"]) == 1
    assert "001122334455" not in acc.get(f"{PRL}/runs/{S['run']}/bank-sheet.csv").text, "paid employees leave the sheet"
    rep = acc.get(f"{PRL}/reports/summary", params={"period_key": "2026-11"}).json()
    assert rep["paid"] == 2 and rep["totals"]["employees"] == 3 and any(c["code"] == "PF" and c["kind"] == "employer" for c in rep["components"])
    assert acc.post(f"{PRL}/runs/{S['run']}/approve", json={}).status_code == 403


def test_10_tenant_isolation():
    hb, ob = _as("hrb"), _as("ownb")
    assert hb.get(f"{PRL}/runs/{S['run']}").status_code == 404 and hb.get(f"{PRL}/runs").json() == []
    slip = _db().payslips.find_one({"employee_id": S["e1"]["id"]})
    assert hb.get(f"{PRL}/payslips/{slip['_id']}/pdf").status_code == 404 and hb.get(f"{PRL}/payslips").json() == []
    assert _code(hb.post(f"{PRL}/structures", json={"employee_id": S["e1"]["id"], "effective_from": "2027-01-01", "pay_group_id": S["g"]["id"],
                                                     "lines": [{"code": "BASIC", "amount": 1}], "reason": "cross"})) == "not_found"
    assert _code(hb.post(f"{PRL}/attendance-adjustments", json={"employee_id": S["e1"]["id"], "period_key": "2026-12", "lwp_days": 1, "reason": "x x"})) == "not_found"
    assert _as("acca").get(f"{PRL}/runs/{S['run']}/payments").status_code == 200
    assert _as("accb").post(f"{PRL}/runs/{S['run']}/payments", json={"employee_id": S["e1"]["id"], "status": "paid", "reference": "X",
                                                                    "paid_on": "2026-12-01", "idempotency_key": uuid.uuid4().hex}).status_code == 404
    assert ob.get(f"{PRL}/settings").json()["auto_lwp_unexplained"] is False, "settings are per school"
