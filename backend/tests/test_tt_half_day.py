"""Half-day (Saturday) cutoff across generation, Master Grid, Excel review, validation/publish, exports and daily view.

In-process FastAPI app against a throwaway database (schoolos_test_halfday_<rand>) that is dropped at the end.
Refuses to run unless MONGO_URL points at a local MongoDB (or a host listed in TEST_MONGO_ALLOWED_HOSTS).
"""
import io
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
TEST_DB = f"schoolos_test_halfday_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB and TEST_DB.startswith("schoolos_test_"), "refusing to run outside the isolated test DB"
API = "/api/v1"
PW = "SchoolOwner@123"
S: dict = {}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SAT = "2026-04-04"
DAYS6 = ["mon", "tue", "wed", "thu", "fri", "sat"]
BELL = [{"period_no": 1, "label": "P1", "start_time": "09:00", "end_time": "09:45"},
        {"period_no": 2, "label": "P2", "start_time": "09:45", "end_time": "10:30"},
        {"period_no": 3, "label": "Break", "start_time": "10:30", "end_time": "10:45", "is_break": True},
        {"period_no": 4, "label": "P3", "start_time": "10:45", "end_time": "11:30"},
        {"period_no": 5, "label": "P4", "start_time": "11:30", "end_time": "12:15"},
        {"period_no": 6, "label": "P5", "start_time": "12:15", "end_time": "13:00"}]


@pytest.fixture(scope="module", autouse=True)
def client():
    with TestClient(app, base_url="https://testserver") as c:
        S["c"] = c
        yield c
    MongoClient(settings.MONGO_URL).drop_database(TEST_DB)


def _db():
    return MongoClient(settings.MONGO_URL)[TEST_DB]


def _as(who: str):
    c = S["c"]; c.cookies.clear()
    for k, v in S["jar"][who].items():
        c.cookies.set(k, v)
    return c


def _code(r):
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _school(who: str, half: bool, per_subject: int) -> dict:
    c = S["c"]; c.cookies.clear()
    slug = f"hd-{who}-{TEST_DB[-6:]}"; email = f"own@{slug}.example.com"
    assert c.post(f"{API}/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                      "owner_full_name": "Owner", "owner_email": email, "owner_password": PW}).status_code == 201
    assert c.post(f"{API}/auth/login", json={"email": email, "password": PW}).status_code == 200
    S.setdefault("jar", {})[who] = dict(c.cookies)
    y = c.post(f"{API}/school/academic/years", json={"name": "HD26", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    cl = c.post(f"{API}/school/academic/classes", json={"academic_year_id": y, "name": "Class 7", "code": "7"}).json()["id"]
    bell = c.post(f"{API}/school/academic/bell-schedules", json={"academic_year_id": y, "name": "Day", "is_default": True, "periods": BELL}).json()["id"]
    days = DAYS6 if half else ["mon", "tue", "wed", "thu", "fri"]
    r = c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y, "working_days": days, "weekly_off": ["sun"] if half else ["sat", "sun"],
                                                                 "half_days": ["sat"] if half else [], "half_day_last_period": {"sat": 4} if half else {}})
    assert r.status_code == 200, r.text
    t = {}
    for k in ("t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8"):
        t[k] = c.post(f"{API}/school/users", json={"email": f"{k}@{slug}.example.com", "full_name": f"Teacher {k}", "password": "Teacher@123", "role": "teacher"}).json()["id"]
    secs = []
    for i, n in enumerate(("A", "B")):
        room = c.post(f"{API}/school/academic/rooms", json={"name": f"Room {n}", "code": f"R{n}"}).json()["id"]
        secs.append(c.post(f"{API}/school/academic/sections", json={"academic_year_id": y, "class_id": cl, "name": n, "room_id": room}).json()["id"])
    subs = {code: c.post(f"{API}/school/academic/subjects", json={"name": code, "code": code}).json()["id"] for code in ("MA", "SC", "EN", "HI")}
    for i, sec in enumerate(secs):
        for j, (code, n) in enumerate((("MA", per_subject), ("SC", per_subject), ("EN", per_subject), ("HI", per_subject))):
            tk = f"t{1 + j + 4 * i}"
            assert c.post(f"{API}/school/academic/teacher-assignments", json={"academic_year_id": y, "teacher_user_id": t[tk], "class_id": cl,
                                                                            "section_id": sec, "subject_id": subs[code], "weekly_periods": n}).status_code in (200, 201)
    return {"y": y, "cl": cl, "bell": bell, "secs": secs, "t": t, "subs": subs}


def test_00_setup_and_policy_rules():
    S["a"] = _school("a", half=True, per_subject=7)
    S["b"] = _school("b", half=False, per_subject=6)
    c = _as("a"); y = S["a"]["y"]
    r = c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y, "working_days": DAYS6, "weekly_off": ["sun"], "half_days": ["sat"]})
    assert r.status_code == 400 and _code(r) == "half_day_cutoff_required"
    r = c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y, "working_days": DAYS6, "weekly_off": ["sun"],
                                                                 "half_days": ["sat"], "half_day_last_period": {"sat": 3}})
    assert r.status_code == 400 and _code(r) == "half_day_cutoff_invalid"
    pol = c.get(f"{API}/school/academic/working-day-policy", params={"academic_year_id": y}).json()
    assert pol["half_day_last_period"] == {"sat": 4} and pol["half_day_setup_missing"] == []


def test_01_missing_cutoff_blocks_generation():
    y = S["a"]["y"]
    db = _db()
    db.working_day_policies.update_one({"academic_year_id": y}, {"$set": {"half_day_last_period": {}}})
    c = _as("a")
    assert c.get(f"{API}/school/academic/working-day-policy", params={"academic_year_id": y}).json()["half_day_setup_missing"] == ["sat"]
    r = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": y})
    assert r.status_code == 409 and _code(r) == "half_day_setup_required", r.text
    body = r.json(); d = body.get("error", {}).get("details") or body.get("detail")
    assert "School calendar" in d["message"] and d["days"] == ["sat"]
    assert {x["section_id"] for x in d["diagnostics"]} == set(S["a"]["secs"]) and all(x["day"] == "sat" for x in d["diagnostics"])
    assert db.timetable_generation_runs.count_documents({"academic_year_id": y}) == 0
    db.working_day_policies.update_one({"academic_year_id": y}, {"$set": {"half_day_last_period": {"sat": 4}}})


def test_02_generation_respects_cutoff():
    c = _as("a"); y = S["a"]["y"]
    run = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": y}).json()
    assert run["status"] == "complete", run
    assert run["stats"]["available_periods"] == 2 * (5 * 5 + 3)
    assert run["stats"]["half_day_cutoffs"] == {"sat": 4}
    sat = [p for p in run["placements"] if p["weekday"] == "sat"]
    assert sat and all(p["period_no"] in (1, 2, 4) for p in sat)
    assert not any(p["weekday"] == "sat" and p["period_no"] > 4 for p in run["placements"])
    assert any(p["weekday"] != "sat" and p["period_no"] in (5, 6) for p in run["placements"]), "full days must still use P4/P5"
    notes = [d for d in run["diagnostics"] if d["code"] == "half_day_cutoff"]
    assert {d["section_id"] for d in notes} == set(S["a"]["secs"]) and all(d["unavailable_periods"] == [5, 6] and d["day"] == "sat" for d in notes)
    assert c.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={}).status_code == 200
    S["run"] = run


def test_03_full_week_school_unchanged():
    c = _as("b"); b = S["b"]
    run = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": b["y"]}).json()
    assert run["status"] == "complete" and run["stats"]["available_periods"] == 2 * 25
    assert not any(d["code"].startswith("half_day") for d in run["diagnostics"])
    assert {p["period_no"] for p in run["placements"]} == {1, 2, 4, 5, 6}


def test_04_master_grid_rejects_after_cutoff():
    c = _as("a"); a = S["a"]
    body = {"academic_year_id": a["y"], "class_id": a["cl"], "section_id": a["secs"][0], "bell_schedule_id": a["bell"],
            "weekday": "sat", "period_no": 5, "subject_id": a["subs"]["MA"], "teacher_user_id": a["t"]["t1"]}
    r = c.post(f"{API}/school/timetable/slots", json=body)
    assert r.status_code == 409 and _code(r) == "after_half_day_cutoff", r.text
    r = c.post(f"{API}/school/timetable/validate", json=body)
    assert r.status_code == 409 and _code(r) == "after_half_day_cutoff"
    ok = dict(body, weekday="fri", period_no=6, teacher_user_id=a["t"]["t1"])
    r = c.post(f"{API}/school/timetable/validate", json=ok)
    assert _code(r) != "after_half_day_cutoff"
    grid = c.get(f"{API}/school/timetable/grid", params={"academic_year_id": a["y"], "section_id": a["secs"][0]}).json()
    assert grid["half_day_cutoffs"] == {"sat": 4}


def test_05_validation_and_publish_reject_post_cutoff_lesson():
    from bson import ObjectId
    a = S["a"]; db = _db()
    tenant = db.academic_years.find_one({"_id": ObjectId(a["y"])})
    ins = db.timetable_slots.insert_one({"tenant_id": tenant["tenant_id"], "academic_year_id": a["y"], "class_id": a["cl"], "section_id": a["secs"][0],
                                         "bell_schedule_id": a["bell"], "weekday": "sat", "period_no": 6, "subject_id": a["subs"]["MA"],
                                         "teacher_user_id": a["t"]["t1"], "room_id": None, "label": None, "notes": "legacy"})
    c = _as("a")
    sv = c.post(f"{API}/school/timetable/sections/validate", json={"academic_year_id": a["y"], "section_id": a["secs"][0]}).json()
    assert any(e["code"] == "after_half_day_cutoff" for e in sv["errors"])
    v = c.post(f"{API}/school/timetable/school/validate", json={"academic_year_id": a["y"]}).json()
    assert not v["ok"] and any(e["code"] == "after_half_day_cutoff" for s in v["sections"] for e in s["errors"])
    r = c.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": a["y"]})
    assert r.status_code == 409 and _code(r) == "validation_failed"
    r = c.post(f"{API}/school/timetable/sections/publish", json={"academic_year_id": a["y"], "section_id": a["secs"][0]})
    assert r.status_code in (409, 422)
    S["legacy_id"] = ins.inserted_id


def test_06_excel_marks_closed_and_rejects_edits():
    c = _as("a"); a = S["a"]
    data = c.get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": a["y"]}).content
    wb = load_workbook(io.BytesIO(data))
    import json
    meta = {r[0]: r[1] for r in wb["_meta"].iter_rows(values_only=True)}
    cols = json.loads(meta["section_cols"]); rows = {int(k): v for k, v in json.loads(meta["period_rows"]).items()}
    ws = wb["Saturday"]
    assert "HALF DAY" in ws.cell(row=1, column=1).value
    for sid in a["secs"]:
        for p in (5, 6):
            cell = ws.cell(row=rows[p], column=cols[sid])
            assert cell.value == "CLOSED (HALF DAY)" and cell.protection.locked
        assert ws.cell(row=rows[4], column=cols[sid]).value != "CLOSED (HALF DAY)"
    assert wb["Friday"].cell(row=rows[6], column=cols[a["secs"][0]]).value != "CLOSED (HALF DAY)"
    up = lambda d: c.post(f"{API}/school/timetable/review-workbook/upload", params={"academic_year_id": a["y"]}, files={"file": ("r.xlsx", d, XLSX)})
    r = up(data).json()
    assert r["summary"]["removed"] == 1 and r["changes"][0]["after"] == "CLOSED (HALF DAY)"
    lesson = next(ws.cell(row=rows[p], column=cols[a["secs"][1]]).value for p in (1, 2, 4) if "[L" in str(ws.cell(row=rows[p], column=cols[a["secs"][1]]).value))
    for val in (lesson, "FREE", "UNASSIGNED"):
        wb2 = load_workbook(io.BytesIO(data))
        wb2["Saturday"].cell(row=rows[5], column=cols[a["secs"][1]]).value = val
        out = io.BytesIO(); wb2.save(out)
        res = up(out.getvalue()).json()
        assert not res["validation"]["ok"] and any(e["code"] == "after_half_day_cutoff" for e in res["validation"]["errors"]), val
    wb3 = load_workbook(io.BytesIO(data))
    wb3["Monday"].cell(row=rows[1], column=cols[a["secs"][1]]).value = "CLOSED (HALF DAY)"
    out = io.BytesIO(); wb3.save(out)
    res = up(out.getvalue()).json()
    assert any(e["code"] == "unknown_value" for e in res["validation"]["errors"])
    S["wb"] = data


def test_07_clean_publish_and_daily_view():
    c = _as("a"); a = S["a"]
    _db().timetable_slots.delete_one({"_id": S["legacy_id"]})
    r = c.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": a["y"]})
    assert r.status_code == 200, r.text
    day = c.get(f"{API}/school/timetable/daily", params={"date": SAT, "academic_year_id": a["y"]}).json()
    assert day["half_day_last_period"] == 4 and day["rows"] and all(x["period_no"] <= 4 for x in day["rows"])
    db = _db()
    ver = db.timetable_versions.find_one({"academic_year_id": a["y"], "is_current": True})
    legacy = dict(ver["slots"][0], weekday="sat", period_no=6)
    db.timetable_versions.update_one({"_id": ver["_id"]}, {"$push": {"slots": legacy}})
    day = c.get(f"{API}/school/timetable/daily", params={"date": SAT, "academic_year_id": a["y"]}).json()
    assert all(x["period_no"] <= 4 for x in day["rows"]), "after-cutoff periods must never be scheduled teaching"
    db.timetable_versions.update_one({"_id": ver["_id"]}, {"$pull": {"slots": {"weekday": "sat", "period_no": 6}}})


def test_08_exports_show_shortened_day():
    c = _as("a"); a = S["a"]
    x = c.get(f"{API}/school/timetable/export", params={"academic_year_id": a["y"], "format": "xlsx"})
    wb = load_workbook(io.BytesIO(x.content))
    ws = wb[wb.sheetnames[1]]
    heads = [ws.cell(row=3, column=j).value for j in range(2, 8)]
    assert "Saturday (half day, ends after P3)" in heads and "Friday" in heads
    assert any(ws.cell(row=r, column=7).value == "Closed (half day)" for r in range(4, 10))
    fitz = pytest.importorskip("pymupdf")
    pdf = c.get(f"{API}/school/timetable/day-pdf", params={"academic_year_id": a["y"]}).content
    text = "".join(pg.get_text() for pg in fitz.open(stream=pdf, filetype="pdf"))
    assert "HALF DAY (lessons end after P3)" in text and "Closed (half day)" in text
    sec_pdf = c.get(f"{API}/school/timetable/export", params={"academic_year_id": a["y"], "format": "pdf"}).content
    if os.environ.get("HALFDAY_ARTIFACTS"):
        for n, b in (("day.pdf", pdf), ("section.pdf", sec_pdf), ("section.xlsx", x.content), ("review.xlsx", S["wb"])):
            open(os.path.join(os.environ["HALFDAY_ARTIFACTS"], n), "wb").write(b)
    assert "Half-days: Saturday" in "".join(pg.get_text() for pg in fitz.open(stream=sec_pdf, filetype="pdf"))


def test_09_cutoff_change_marks_review_and_stales_workbook():
    c = _as("a"); a = S["a"]
    pending = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": a["y"]}).json()
    r = c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": a["y"], "working_days": DAYS6, "weekly_off": ["sun"],
                                                                 "half_days": ["sat"], "half_day_last_period": {"sat": 5}})
    assert r.status_code == 200
    metas = c.get(f"{API}/school/timetable/sections", params={"academic_year_id": a["y"]}).json()
    assert metas and all(m["status"] == "draft" and m.get("needs_review_reason") == "half_day_policy_changed" for m in metas)
    up = c.post(f"{API}/school/timetable/review-workbook/upload", params={"academic_year_id": a["y"]}, files={"file": ("r.xlsx", S["wb"], XLSX)})
    assert up.status_code == 409 and _code(up) == "stale_workbook"
    r = c.post(f"{API}/school/timetable/generator/runs/{pending['id']}/apply", json={})
    assert r.status_code == 409 and _code(r) == "stale_run"
    v = c.post(f"{API}/school/timetable/school/validate", json={"academic_year_id": a["y"]}).json()
    assert v["ok"], "existing schedule is still valid under the later cutoff and can be revalidated"
    run = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": a["y"]}).json()
    assert run["stats"]["available_periods"] == 2 * (5 * 5 + 4)
    assert all(p["period_no"] <= 5 for p in run["placements"] if p["weekday"] == "sat")
