"""Mid-session admission billing tests on a throwaway database that is dropped afterwards.

Pure calculation tests (policies, partial months, leap years, rounding, boundaries) plus API tests (precedence, one-time
fees, preview-before-issue, repeat runs, issued demands untouched, joining dates, exceptions, permissions, tenant isolation).
Refuses to run unless MONGO_URL points at a local MongoDB (or a host in TEST_MONGO_ALLOWED_HOSTS).
Run alone: cd backend && python -m pytest tests/test_fees_midsession.py -q
"""
import os
import uuid
from datetime import date
from fractions import Fraction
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
TEST_DB = f"schoolos_test_feemid_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services import fee_midsession as M  # noqa: E402
from app.services import fees as F  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB and TEST_DB.startswith("schoolos_test_"), "refusing to run outside the isolated test DB"
API = "/api/v1/school/fees"
PW, TPW = "SchoolOwner@123", "Staff@12345"
S: dict = {"jar": {}}
YS, YE = "2027-04-01", "2028-03-31"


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
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


# ======================= pure calculation =======================
CFG = dict(F.DEFAULT_MID_SESSION)


def _p(freq, key, ys=YS, ye=YE):
    return next(p for p in F.schedule_periods(freq, ys, ye, 10) if p["key"] == key)


def _amt(policy, freq, key, gross, eff, ys=YS, ye=YE, **cfg):
    return M.charge(policy, {**CFG, **cfg}, freq, _p(freq, key, ys, ye), gross, date.fromisoformat(eff), "INR")["amount"]


def test_01_period_coverage():
    assert (_p("monthly", "2028-02")["start"], _p("monthly", "2028-02")["end"]) == ("2028-02-01", "2028-02-29")
    assert (_p("quarterly", "Q3")["start"], _p("quarterly", "Q3")["end"]) == ("2027-10-01", "2027-12-31")
    assert (_p("annual", "ANNUAL")["start"], _p("annual", "ANNUAL")["end"]) == (YS, YE)
    cust = F.schedule_periods("custom", YS, YE, custom=[{"key": "T1", "due_date": "2027-04-20"}, {"key": "T2", "due_date": "2027-11-20"}])
    assert [(c["start"], c["end"]) for c in cust] == [(YS, "2027-11-19"), ("2027-11-20", YE)]


def test_02_full_year_and_next_period():
    assert _amt("full_year", "monthly", "2027-05", 100000, "2027-10-15") == 100000
    assert _amt("next_period", "monthly", "2027-10", 100000, "2027-10-15") == 0, "period in progress is skipped"
    assert _amt("next_period", "monthly", "2027-11", 100000, "2027-10-15") == 100000
    assert _amt("next_period", "quarterly", "Q3", 300000, "2027-08-20") == 300000, "next period of the head's schedule, not next month"
    assert _amt("next_period", "quarterly", "Q2", 300000, "2027-08-20") == 0
    assert _amt("next_period", "annual", "ANNUAL", 1200000, "2027-10-15") == 0
    assert _amt("next_period", "monthly", "2027-07", 100000, "2027-07-01") == 100000, "joining on a period's first day bills that period"
    assert _amt("next_period", "quarterly", "Q2", 300000, "2027-07-01") == 300000


def test_03_prorate_calendar_months_joining_month_modes():
    assert _amt("prorate", "monthly", "2027-09", 100000, "2027-10-15") == 0
    assert _amt("prorate", "monthly", "2027-10", 100000, "2027-10-15", joining_month="full") == 100000
    assert _amt("prorate", "monthly", "2027-10", 100000, "2027-10-15", joining_month="skip") == 0
    assert _amt("prorate", "monthly", "2027-10", 100000, "2027-10-15", joining_month="days") == 54839, "17/31, rounded half-up"
    assert _amt("prorate", "annual", "ANNUAL", 1200000, "2027-10-15", joining_month="full") == 600000
    assert _amt("prorate", "annual", "ANNUAL", 1200000, "2027-10-15", joining_month="skip") == 500000
    assert _amt("prorate", "annual", "ANNUAL", 1200000, "2027-10-15", joining_month="days") == 554839
    assert _amt("prorate", "quarterly", "Q3", 300000, "2027-10-15", joining_month="days") == 254839
    assert _amt("prorate", "quarterly", "Q3", 300000, "2027-11-01") == 200000, "boundary: Nov 1 leaves 2 of 3 months"
    r = M.charge("prorate", CFG, "annual", _p("annual", "ANNUAL"), 1200000, date(2027, 10, 15), "INR")
    assert "6/12 months" in r["formula"] and r["reduction"] == 600000 and r["effective_date"] == "2027-10-15"


def test_04_leap_years_month_lengths_and_rounding():
    assert _amt("prorate", "monthly", "2028-02", 100000, "2028-02-15", joining_month="days") == 51724, "15/29 in a leap February"
    assert _amt("prorate", "monthly", "2027-02", 100000, "2027-02-15", ys="2026-04-01", ye="2027-03-31", joining_month="days") == 50000, "14/28"
    assert _amt("prorate", "monthly", "2027-04", 100000, "2027-04-30", joining_month="days") == 3333, "1/30 -> 3333.33 rounds down"
    assert _amt("prorate", "monthly", "2027-04", 50, "2027-04-16", joining_month="days") == 25, "15/30 of 50 = 25"
    assert _amt("prorate", "monthly", "2027-05", 3, "2027-05-16", joining_month="days") == 2, "16/31 of 3 = 1.548 -> 2"
    assert M.round_minor(Fraction(5, 2)) == 3 and M.round_minor(Fraction(3, 2)) == 2, "half-up, not banker's rounding"


def test_05_installments_basis_and_custom():
    assert _amt("prorate", "annual", "ANNUAL", 1200000, "2027-10-15", proration_basis="installments") == 1200000
    assert _amt("prorate", "monthly", "2027-10", 100000, "2027-10-15", proration_basis="installments", joining_month="skip") == 100000
    cust = F.schedule_periods("custom", YS, YE, custom=[{"key": "T1", "due_date": "2027-04-20"}, {"key": "T2", "due_date": "2027-11-20"}])
    assert M.charge("prorate", CFG, "custom", cust[0], 50000, date(2027, 10, 1), "INR")["amount"] == 50000, "custom uses installments"
    assert M.charge("prorate", CFG, "custom", cust[0], 50000, date(2027, 12, 1), "INR")["amount"] == 0


def test_06_precedence():
    head, item, exc = {"mid_session_policy": "next_period"}, {"mid_session_policy": "full_year"}, {"policy": "prorate"}
    cfg = {**CFG, "default_policy": "prorate"}
    assert M.resolve(cfg, {}, {}, None) == ("prorate", "school_default")
    assert M.resolve(cfg, head, {}, None) == ("next_period", "fee_head")
    assert M.resolve(cfg, head, item, None) == ("full_year", "structure_item")
    assert M.resolve(cfg, head, item, exc) == ("prorate", "student_exception")


# ======================= API =======================
def _student(first, dob, start, joining=None):
    o = _as("own")
    s = o.post("/api/v1/school/students", json={"first_name": first, "last_name": "Test", "date_of_birth": dob, "force": True}).json()
    assert o.post(f"/api/v1/school/students/{s['id']}/enrollments", json={"academic_year": "2027-28", "class_name": "Class 1", "section": "A",
                                                                          "start_date": start}).status_code == 201
    eid = str(_db().student_enrollments.find_one({"student_id": s["id"]})["_id"])
    if joining:
        r = _as("acc").put(f"{API}/enrollments/{eid}/joining-date", json={"academic_year_id": S["y"], "joining_date": joining, "reason": "Admitted mid-year"})
        assert r.status_code == 200, r.text
    return s["id"], eid


def _settings(**mid):
    cur = _as("acc").get(f"{API}/settings").json()
    r = _as("acc").put(f"{API}/settings", json={"currency": "INR", "approval_threshold": cur["approval_threshold"], "approver_roles": cur["approver_roles"],
                                                "mid_session": {**cur["mid_session"], **mid}})
    assert r.status_code == 200, r.text


def _preview(sids, who="acc"):
    r = _as(who).post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "student_ids": sids, "dry_run": True})
    assert r.status_code == 200, r.text
    return r.json()


def _issue(sids, token, who="acc"):
    return _as(who).post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "student_ids": sids, "preview_token": token})


def _gross(sid):
    return {f"{d['fee_head_code']}:{d['period_key']}": d["gross"] for d in _as("acc").get(f"{API}/demands", params={"academic_year_id": S["y"], "student_id": sid}).json()}


def test_10_setup():
    c = S["c"]; c.cookies.clear()
    slug = f"feemid-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": "Owner", "owner_email": email, "owner_password": PW}).status_code == 201
    _login("own", email, PW)
    o = _as("own")
    S["y"] = o.post("/api/v1/school/academic/years", json={"name": "2027-28", "start_date": YS, "end_date": YE, "is_current": True}).json()["id"]
    S["c1"] = o.post("/api/v1/school/academic/classes", json={"academic_year_id": S["y"], "name": "Class 1", "code": "1"}).json()["id"]
    o.post("/api/v1/school/academic/sections", json={"academic_year_id": S["y"], "class_id": S["c1"], "name": "A"})
    for who, role in (("acc", "accountant"), ("prin", "principal"), ("tch", "teacher")):
        assert o.post("/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"{who} user", "password": TPW, "role": role}).status_code in (200, 201)
        _login(who, f"{who}@{slug}.example.com", TPW)
    acc = _as("acc")
    assert acc.put(f"{API}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]}).status_code == 200
    st = acc.get(f"{API}/settings").json()["mid_session"]
    assert st == F.DEFAULT_MID_SESSION, "default: full academic-year charge, exceptions off"
    S["heads"] = {}
    for code, freq, amt in (("TUI", "monthly", 100000), ("ANN", "annual", 1200000), ("QTR", "quarterly", 300000), ("ADM", "one_time", 500000)):
        S["heads"][code] = acc.post(f"{API}/heads", json={"name": code, "code": code, "category": "tuition", "frequency": freq, "due_day": 10}).json()["id"]
    items = [{"fee_head_id": S["heads"][k], "amount": a} for k, a in (("TUI", 100000), ("ANN", 1200000), ("QTR", 300000), ("ADM", 500000))]
    S["st"] = acc.post(f"{API}/structures", json={"academic_year_id": S["y"], "name": "Std", "class_ids": [S["c1"]], "items": items}).json()["id"]
    S["stb"] = acc.post(f"{API}/structures", json={"academic_year_id": S["y"], "name": "StdB", "class_ids": [S["c1"]], "items": [
        {**i, "mid_session_policy": "full_year"} if i["fee_head_id"] == S["heads"]["TUI"] else i for i in items]}).json()["id"]
    S["reg"] = _student("Reg", "2016-01-01", YS)
    S["mid1"] = _student("MidA", "2016-02-02", "2027-10-15", "2027-10-15")
    S["mid2"] = _student("MidB", "2016-03-03", "2027-10-15", "2027-10-15")
    S["mid3"] = _student("MidC", "2016-04-04", "2027-10-15", "2027-10-15")
    S["leap"] = _student("Leap", "2016-05-05", "2028-02-15", "2028-02-15")
    S["late"] = _student("LateRec", "2016-06-06", "2027-09-01")
    others = [S[k][0] for k in ("reg", "mid1", "mid3", "leap", "late")]
    assert acc.post(f"{API}/structures/{S['st']}/assign", json={"student_ids": others}).json()["created"] == 5
    assert acc.post(f"{API}/structures/{S['stb']}/assign", json={"student_ids": [S["mid2"][0]]}).json()["created"] == 1


def test_11_default_full_year_bills_everything_and_flags_unconfirmed():
    pv = _preview([S["mid1"][0], S["late"][0]])
    rows = [r for r in pv["mid_session"] if r["student_id"] == S["mid1"][0]]
    assert rows and all(r["policy"] == "full_year" and r["source"] == ("one_time" if r["fee_head_name"] == "ADM" else "school_default")
                        and r["amount"] == r["original"] for r in rows)
    assert pv["created"] == 2 * (12 + 1 + 4 + 1)
    assert [r["student_id"] for r in pv["review"]] == [S["late"][0]], "late record without joining date is flagged, not guessed"
    assert not any(r["student_id"] == S["late"][0] for r in pv["mid_session"])


def test_12_prorate_default_preview_equals_issued_and_repeat_safe():
    _settings(default_policy="prorate", proration_basis="calendar_months", joining_month="full")
    sids = [S["reg"][0], S["mid1"][0], S["late"][0]]
    assert _issue(sids, None).status_code == 409 and _code(_issue(sids, None)) == "preview_required"
    pv = _preview(sids)
    mid = {(r["fee_head_name"], r["period_label"]): r for r in pv["mid_session"] if r["student_id"] == S["mid1"][0]}
    assert mid[("ANN", "Annual")]["amount"] == 600000 and "6/12 months" in mid[("ANN", "Annual")]["formula"]
    assert mid[("TUI", "Sep 2027")]["status"] == "excluded" and mid[("TUI", "Oct 2027")]["amount"] == 100000
    assert mid[("QTR", "Quarter 2 (Jul 2027)")]["status"] == "excluded" and mid[("ADM", "One-time")]["amount"] == 500000
    assert all(r["effective_date"] == "2027-10-15" and r["source"] == "school_default" for r in mid.values() if r["fee_head_name"] != "ADM")
    r = _issue(sids, pv["preview_token"])
    assert r.status_code == 200 and r.json()["created"] == pv["created"]
    g = _gross(S["mid1"][0])
    assert g["ANN:ANNUAL"] == 600000 and "TUI:2027-09" not in g and g["TUI:2027-10"] == 100000 and "QTR:Q2" not in g and g["QTR:Q3"] == 300000
    assert sum(1 for k in g if k.startswith("ADM")) == 1
    for (h, lbl), row in mid.items():
        if row["status"] == "new":
            assert any(v == row["amount"] for k, v in g.items() if k.startswith(h)), "issued amounts match the preview"
    reg = _gross(S["reg"][0])
    assert len(reg) == 18 and reg["ANN:ANNUAL"] == 1200000 and reg["TUI:2027-04"] == 100000, "existing students keep the full schedule"
    assert len(_gross(S["late"][0])) == 18
    d = _db().fee_demands.find_one({"student_id": S["mid1"][0], "fee_head_code": "ANN"})
    assert d["mid_session"]["formula"] and d["mid_session"]["policy"] == "prorate"
    again = _preview(sids)
    assert again["created"] == 0 and again["already_issued"] == pv["created"]
    assert _issue(sids, again["preview_token"]).json()["created"] == 0


def test_13_overrides_one_time_and_outdated_preview():
    acc = _as("acc")
    h = acc.get(f"{API}/heads").json()
    ann = next(x for x in h if x["code"] == "ANN")
    body = {k: ann[k] for k in ("name", "code", "category", "frequency", "due_day")} | {"mid_session_policy": "next_period"}
    pv = _preview([S["mid2"][0]])
    assert acc.put(f"{API}/heads/{ann['id']}", json=body).status_code == 200
    r = _issue([S["mid2"][0]], pv["preview_token"])
    assert r.status_code == 409 and _code(r) == "preview_outdated", "setup changed after the preview"
    _settings(one_time="skip")
    pv = _preview([S["mid2"][0]])
    rows = {(r["fee_head_name"], r["period_label"]): r for r in pv["mid_session"]}
    assert rows[("ANN", "Annual")]["status"] == "excluded" and rows[("ANN", "Annual")]["source"] == "fee_head"
    assert rows[("TUI", "Apr 2027")]["amount"] == 100000 and rows[("TUI", "Apr 2027")]["source"] == "structure_item"
    assert rows[("ADM", "One-time")]["status"] == "excluded" and rows[("ADM", "One-time")]["source"] == "one_time"
    assert rows[("QTR", "Quarter 3 (Oct 2027)")]["source"] == "school_default"
    assert _issue([S["mid2"][0]], pv["preview_token"]).status_code == 200
    g = _gross(S["mid2"][0])
    assert "ANN:ANNUAL" not in g and not any(k.startswith("ADM") for k in g) and g["TUI:2027-04"] == 100000
    assert any(k.startswith("ADM") for k in _gross(S["reg"][0])), "regular students still pay one-time fees"
    logs = _db().audit_logs.count_documents({"action": {"$in": ["fees.settings.update", "fees.head.update"]}})
    assert logs >= 3
    assert acc.put(f"{API}/heads/{ann['id']}", json={**body, "mid_session_policy": None}).status_code == 200


def test_14_issued_demands_never_rewritten():
    before = {str(d["_id"]): (d["gross"], d["net"]) for d in _db().fee_demands.find({"student_id": S["mid1"][0]})}
    _settings(default_policy="full_year", one_time="charge")
    pv = _preview([S["mid1"][0]])
    diff = {r["fee_head_name"]: r for r in pv["issued_differs"]}
    assert diff["ANN"]["issued_gross"] == 600000 and diff["ANN"]["calculated_gross"] == 1200000
    _issue([S["mid1"][0]], pv["preview_token"])
    after = {str(d["_id"]): (d["gross"], d["net"]) for d in _db().fee_demands.find({"_id": {"$in": [__import__("bson").ObjectId(k) for k in before]}})}
    assert after == before, "policy changes never recalculate issued demands"
    _settings(default_policy="prorate")


def test_15_leap_year_days_mode_through_api():
    _settings(joining_month="days")
    pv = _preview([S["leap"][0]])
    feb = next(r for r in pv["mid_session"] if r["fee_head_name"] == "TUI" and r["period_label"] == "Feb 2028")
    assert feb["amount"] == 51724 and "15/29" in feb["formula"]
    _issue([S["leap"][0]], pv["preview_token"])
    assert _gross(S["leap"][0])["TUI:2028-02"] == 51724
    _settings(joining_month="full")


def test_16_joining_date_rules_and_permissions():
    sid, eid = _student("Edge", "2016-07-07", YS)
    acc = _as("acc")
    bad = acc.put(f"{API}/enrollments/{eid}/joining-date", json={"academic_year_id": S["y"], "joining_date": "2028-04-01", "reason": "typo date"})
    assert bad.status_code == 422 and _code(bad) == "outside_year"
    assert _as("tch").put(f"{API}/enrollments/{eid}/joining-date", json={"academic_year_id": S["y"], "joining_date": "2027-06-01", "reason": "teacher try"}).status_code == 403
    r = acc.put(f"{API}/enrollments/{eid}/joining-date", json={"academic_year_id": S["y"], "joining_date": YS, "reason": "Joined on day one"}).json()
    assert r["mid_session"] is False, "a joining date on the year start is a regular student"
    e = _db().student_enrollments.find_one({"_id": __import__("bson").ObjectId(eid)})
    assert e["fee_joining_date"] == YS and e["fee_joining_date_set_by"] and e["fee_joining_date_set_at"]
    assert _db().audit_logs.count_documents({"action": "fees.enrollment.joining_date", "resource_id": eid}) == 1
    rows = {x["student_id"]: x for x in acc.get(f"{API}/mid-session/students", params={"academic_year_id": S["y"]}).json()["rows"]}
    assert rows[S["late"][0]]["status"] == "needs_joining_date" and rows[S["mid1"][0]]["status"] == "mid_session"
    assert _as("tch").put(f"{API}/settings", json={"currency": "INR", "mid_session": {"default_policy": "next_period"}}).status_code == 403
    assert _as("tch").post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "dry_run": True}).status_code == 403


def test_17_student_exceptions():
    acc, sid = _as("acc"), S["mid3"][0]
    body = {"student_id": sid, "academic_year_id": S["y"], "policy": "next_period", "reason": "Scholarship committee decision"}
    r = acc.post(f"{API}/mid-session/exceptions", json=body)
    assert r.status_code == 409 and _code(r) == "exceptions_disabled"
    _settings(exceptions_enabled=True, exception_approval="approver")
    x = acc.post(f"{API}/mid-session/exceptions", json=body).json()
    assert x["status"] == "pending" and x["requested_by"]
    assert acc.post(f"{API}/mid-session/exceptions", json=body).status_code == 409, "one active exception per student and head"
    pv = _preview([sid])
    assert all(r["source"] != "student_exception" for r in pv["mid_session"]), "pending exceptions have no effect"
    assert acc.post(f"{API}/mid-session/exceptions/{x['id']}/approve", json={}).status_code == 403
    assert _as("tch").post(f"{API}/mid-session/exceptions", json=body).status_code == 403
    ok = _as("prin").post(f"{API}/mid-session/exceptions/{x['id']}/approve", json={"note": "ok"}).json()
    assert ok["status"] == "approved" and ok["approved_by"] != ok["requested_by"] and ok["approved_at"]
    pv = _preview([sid])
    ann = next(r for r in pv["mid_session"] if r["fee_head_name"] == "ANN")
    assert ann["source"] == "student_exception" and ann["status"] == "excluded", "exception beats the school default"
    assert next(r for r in pv["mid_session"] if r["fee_head_name"] == "TUI" and r["period_label"] == "Oct 2027")["status"] == "excluded"
    _settings(exceptions_enabled=False)
    assert all(r["source"] != "student_exception" for r in _preview([sid])["mid_session"]), "turning the option off disables exceptions"
    _settings(exceptions_enabled=True, exception_approval="direct")
    assert acc.post(f"{API}/mid-session/exceptions/{x['id']}/revoke", json={"note": "replace"}).json()["status"] == "revoked"
    y = acc.post(f"{API}/mid-session/exceptions", json={**body, "fee_head_id": S["heads"]["QTR"], "policy": "full_year"}).json()
    assert y["status"] == "approved" and y["approved_by"] == y["requested_by"] and y["approval_mode"] == "direct"
    pv = _preview([sid])
    q2 = next(r for r in pv["mid_session"] if r["fee_head_name"] == "QTR" and r["period_label"].startswith("Quarter 2"))
    assert q2["source"] == "student_exception" and q2["amount"] == 300000
    assert next(r for r in pv["mid_session"] if r["fee_head_name"] == "ANN")["source"] == "school_default"
    assert _db().audit_logs.count_documents({"action": {"$regex": "^fees.mid_session_exception"}}) == 4


def test_18_tenant_isolation():
    c = S["c"]; c.cookies.clear()
    slug = f"feemid-b-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post("/api/v1/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                       "owner_full_name": "Owner B", "owner_email": email, "owner_password": PW}).status_code == 201
    _login("ownb", email, PW)
    b = _as("ownb")
    r = b.put(f"{API}/enrollments/{S['mid1'][1]}/joining-date", json={"academic_year_id": S["y"], "joining_date": "2027-05-01", "reason": "cross tenant"})
    assert r.status_code == 404
    assert b.get(f"{API}/mid-session/exceptions", params={"academic_year_id": S["y"]}).json() == []
    assert b.get(f"{API}/mid-session/students", params={"academic_year_id": S["y"]}).status_code == 404
    x = _db().fee_mid_session_exceptions.find_one()
    assert b.post(f"{API}/mid-session/exceptions/{x['_id']}/revoke", json={}).status_code == 404
    pv = _preview([S["mid3"][0]])
    b.put(f"{API}/settings", json={"currency": "INR"})
    stolen = b.post(f"{API}/demands/generate", json={"academic_year_id": S["y"], "student_ids": [S["mid3"][0]], "preview_token": pv["preview_token"]})
    assert stolen.status_code in (404, 409)
    assert _db().student_enrollments.find_one({"_id": __import__("bson").ObjectId(S["mid1"][1])})["fee_joining_date"] == "2027-10-15"
