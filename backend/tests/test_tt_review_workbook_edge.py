"""Excel review round-trip (export -> edit -> upload -> preview -> apply draft -> publish -> notify).

Runs the FastAPI app IN-PROCESS against a throwaway database (schoolos_test_review_edge_<rand>) that is
dropped at the end. It never calls the preview/production URL or touches the real DB_NAME.
"""
import io
import json
import os
import uuid

import pytest
from dotenv import dotenv_values

_ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for _k, _v in _ENV.items():
    os.environ.setdefault(_k, _v)
TEST_DB = f"schoolos_test_review_edge_{uuid.uuid4().hex[:8]}"
os.environ["DB_NAME"] = TEST_DB

import sys  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import Workbook, load_workbook  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from server import app  # noqa: E402

assert settings.DB_NAME == TEST_DB, "refusing to run outside the isolated test DB"
API = "/api/v1"
PW, TPW = "SchoolOwner@123", "Teacher@123"
S: dict = {}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture(scope="module", autouse=True)
def client():
    with TestClient(app, base_url="https://testserver") as c:
        S["c"] = c
        yield c
    MongoClient(settings.MONGO_URL).drop_database(TEST_DB)


def _as(who: str):
    c = S["c"]; c.cookies.clear()
    for k, v in S["jar"][who].items():
        c.cookies.set(k, v)
    return c


def _login(who: str, email: str, pw: str):
    c = S["c"]; c.cookies.clear()
    r = c.post(f"{API}/auth/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text
    S.setdefault("jar", {})[who] = dict(c.cookies)


def _register(who, slug, email):
    c = S["c"]; c.cookies.clear()
    r = c.post(f"{API}/auth/register-school", json={"school_name": f"TEST {slug}", "slug": slug, "contact_email": email,
                                                    "owner_full_name": "Owner Test", "owner_email": email, "owner_password": PW})
    assert r.status_code == 201, r.text
    _login(who, email, PW)


def _code(r):
    b = r.json(); d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _export(source="draft", who="a"):
    r = _as(who).get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": S["y"], "source": source})
    assert r.status_code == 200, r.text
    return r.content


def _upload(data: bytes, who="a", name="review.xlsx", year=None):
    return _as(who).post(f"{API}/school/timetable/review-workbook/upload", params={"academic_year_id": year or S["y"]},
                         files={"file": (name, data, XLSX)})


def _wb(data):
    wb = load_workbook(io.BytesIO(data))
    meta = {r[0]: r[1] for r in wb["_meta"].iter_rows(values_only=True)}
    return wb, json.loads(meta["section_cols"]), {int(k): v for k, v in json.loads(meta["period_rows"]).items()}


def _save(wb) -> bytes:
    out = io.BytesIO(); wb.save(out); return out.getvalue()


def _first_lesson(wb, cols, rows, sid, sheet="Monday"):
    ws = wb[sheet]
    for p, r in sorted(rows.items()):
        v = ws.cell(row=r, column=cols[sid]).value
        if v and "[L" in str(v):
            return ws, r, p, v
    raise AssertionError("no lesson found")


def test_00_bootstrap():
    _register("a", f"rve-a-{TEST_DB[-6:]}", "own@rvea.example.com")
    c = _as("a")
    y = c.post(f"{API}/school/academic/years", json={"name": "RV26", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()
    S["y"] = y["id"]
    c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y["id"], "working_days": ["mon", "tue", "wed", "thu", "fri"], "weekly_off": ["sat", "sun"]})
    cl = c.post(f"{API}/school/academic/classes", json={"academic_year_id": y["id"], "name": "Class 6", "code": "6"}).json()
    rooms = [c.post(f"{API}/school/academic/rooms", json={"name": f"Room {n}", "code": f"R{n}"}).json() for n in ("A", "B")]
    S["lab"] = c.post(f"{API}/school/academic/rooms", json={"name": "Lab", "code": "LAB", "room_type": "lab"}).json()["id"]
    S["t"], S["emp"] = {}, {}
    for k in ("t1", "t2", "t3", "t4", "t5"):
        u = c.post(f"{API}/school/users", json={"email": f"{k}@rvea.example.com", "full_name": f"Teacher {k.upper()}", "password": TPW, "role": "teacher"}).json()
        S["t"][k] = u["id"]
        S["emp"][k] = c.post(f"{API}/school/staff/employees", json={"first_name": "Teacher", "last_name": k.upper(), "user_id": u["id"]}).json()["id"]
    S["secs"] = []
    for name, room, ct in (("A", rooms[0], "t4"), ("B", rooms[1], None)):
        body = {"academic_year_id": y["id"], "class_id": cl["id"], "name": name, "room_id": room["id"]}
        if ct: body["class_teacher_user_id"] = S["t"][ct]
        r = c.post(f"{API}/school/academic/sections", json=body); assert r.status_code in (200, 201), r.text
        S["secs"].append(r.json()["id"])
    S["sub"] = {code: c.post(f"{API}/school/academic/subjects", json={"name": nm, "code": code}).json()["id"]
                for code, nm in (("M", "Maths"), ("SC", "Science"), ("EN", "English"), ("PH", "Physics"))}
    assert c.post(f"{API}/school/academic/bell-schedules", json={"academic_year_id": y["id"], "name": "Day", "is_default": True, "periods": [
        {"period_no": 1, "label": "P1", "start_time": "09:00", "end_time": "09:45"},
        {"period_no": 2, "label": "P2", "start_time": "09:45", "end_time": "10:30"},
        {"period_no": 3, "label": "Break", "start_time": "10:30", "end_time": "10:45", "is_break": True},
        {"period_no": 4, "label": "P3", "start_time": "10:45", "end_time": "11:30"},
        {"period_no": 5, "label": "P4", "start_time": "11:30", "end_time": "12:15"}]}).status_code in (200, 201)
    for sec in S["secs"]:
        for t, sub, n in (("t1", "M", 5), ("t2", "SC", 4), ("t3", "EN", 5), ("t5", "PH", 2)):
            assert c.post(f"{API}/school/academic/teacher-assignments", json={"academic_year_id": y["id"], "teacher_user_id": S["t"][t], "class_id": cl["id"],
                                                                            "section_id": sec, "subject_id": S["sub"][sub], "weekly_periods": n}).status_code in (200, 201)
    c.put(f"{API}/school/timetable/generator/settings", json={"academic_year_id": y["id"], "subject_rules": [{"subject_id": S["sub"]["PH"], "room_type": "lab", "max_per_day": 1}]})
    run = c.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": y["id"]}).json()
    assert run["status"] == "complete"
    assert c.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={}).status_code == 200
    _register("b", f"rve-b-{TEST_DB[-6:]}", "own@rveb.example.com")
    S["yb"] = _as("b").post(f"{API}/school/academic/years", json={"name": "RVB", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    _login("t1", "t1@rvea.example.com", TPW); _login("t4", "t4@rvea.example.com", TPW)


    c = _as("a")
    S["y2"] = c.post(f"{API}/school/academic/years", json={"name": "RV27", "start_date": "2027-04-01", "end_date": "2028-03-31"}).json()["id"]
    r = c.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": y["id"]}); assert r.status_code == 200, r.text
    S["v1"] = r.json()["version"]["id"]


# ---- edge cases added by testing agent (iteration 21) ----
def _codes(wb):
    return {row[0]: row for row in wb["_codes"].iter_rows(min_row=2, values_only=True)}


def _labels(wb, sid):
    idx = [c.value for c in wb["_options"][1]].index(sid)
    return [row[idx] for row in wb["_options"].iter_rows(min_row=4, values_only=True) if row[idx]]


def _apply(iid, **kw):
    return _as("a").post(f"{API}/school/timetable/review-workbook/imports/{iid}/apply", json={"confirm": True, **kw})


def test_e10_publish_without_changes_alerts_nobody_and_old_draft_wb_stale():
    S["pre_pub_draft"] = _export("draft")
    r = _as("a").post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200, r.text
    n = r.json()["notifications"]
    assert n["changed_cells"] == 0 and n["in_app_alerts"] == 0 and n["recipients"] == 0, n
    S["v2"] = r.json()["version"]["id"]
    up = _upload(S["pre_pub_draft"])
    assert up.status_code == 409 and _code(up) == "stale_workbook", up.text


def test_e20_duplicate_identical_bytes_same_import():
    wb, cols, rows = _wb(_export())
    ws, r, p, _ = _first_lesson(wb, cols, rows, S["secs"][0], "Tuesday")
    ws.cell(row=r, column=cols[S["secs"][0]]).value = "FREE"
    data = _save(wb)
    a, b = _upload(data).json(), _upload(data).json()
    assert a["id"] == b["id"]


def test_e21_copied_from_other_section_warning():
    wb, cols, rows = _wb(_export())
    a_sid, b_sid = S["secs"]
    ws, r, p, cur = _first_lesson(wb, cols, rows, a_sid, "Thursday")
    ws.cell(row=r, column=cols[a_sid]).value = _labels(wb, b_sid)[0]
    imp = _upload(_save(wb)).json()
    w = [x for x in imp["validation"]["warnings"] if x["code"] == "copied_from_other_section"]
    assert w and w[0]["section_id"] == a_sid and w[0]["cell"].startswith("Thursday!"), imp["validation"]


def test_e22_break_overwritten_rejected():
    wb, cols, rows = _wb(_export())
    a_sid = S["secs"][0]
    ws = wb["Monday"]
    assert ws.cell(row=rows[3], column=cols[a_sid]).value == "BREAK"
    ws.cell(row=rows[3], column=cols[a_sid]).value = _labels(wb, a_sid)[0]
    imp = _upload(_save(wb)).json()
    assert not imp["validation"]["ok"] and any(e["code"] == "lesson_in_break" for e in imp["validation"]["errors"])
    assert _code(_apply(imp["id"], accept_partial=True)) == "validation_failed"


def test_e23_room_clash():
    wb, cols, rows = _wb(_export())
    a_sid, b_sid = S["secs"]; codes = _codes(wb)
    done = None
    for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        ws = wb[day]
        for p, r in rows.items():
            va = ws.cell(row=r, column=cols[a_sid]).value
            if not va or "[L" not in va: continue
            room_a = codes[va.split("[")[-1].rstrip("]")][4]
            for lab in _labels(wb, b_sid):
                if codes[lab.split("[")[-1].rstrip("]")][4] == room_a and ws.cell(row=r, column=cols[b_sid]).value != lab:
                    ws.cell(row=r, column=cols[b_sid]).value = lab; done = day; break
            if done: break
        if done: break
    assert done, "no shared room (lab) lesson found"
    imp = _upload(_save(wb)).json()
    assert any(e["code"] == "room_clash" for e in imp["validation"]["errors"]), imp["validation"]["errors"]


def test_e24_locked_section_blocks_change():
    c = _as("a"); a_sid = S["secs"][0]
    assert c.post(f"{API}/school/timetable/sections/lock", json={"academic_year_id": S["y"], "section_id": a_sid, "locked": True}).status_code == 200
    try:
        wb, cols, rows = _wb(_export())
        ws, r, p, _ = _first_lesson(wb, cols, rows, a_sid, "Friday")
        ws.cell(row=r, column=cols[a_sid]).value = "FREE"
        imp = _upload(_save(wb)).json()
        assert any(e["code"] == "section_locked" for e in imp["validation"]["errors"]), imp["validation"]
        assert _code(_apply(imp["id"], accept_partial=True)) == "validation_failed"
    finally:
        c.post(f"{API}/school/timetable/sections/lock", json={"academic_year_id": S["y"], "section_id": a_sid, "locked": False})


def test_e25_wrong_year():
    r = _upload(_export(), year=S["y2"])
    assert r.status_code == 400 and _code(r) == "wrong_year", r.text


def test_e26_other_preview_superseded_after_apply():
    wb, cols, rows = _wb(_export())
    ws, r, p, _ = _first_lesson(wb, cols, rows, S["secs"][1], "Wednesday")
    ws.cell(row=r, column=cols[S["secs"][1]]).value = "FREE"
    first = _upload(_save(wb)).json()
    ws.cell(row=r, column=cols[S["secs"][1]]).value = "UNASSIGNED"
    second = _upload(_save(wb)).json()
    assert second["summary"]["marked"] + second["summary"]["removed"] == 1
    assert _apply(first["id"], accept_partial=True).status_code == 200
    r2 = _apply(second["id"], accept_partial=True)
    assert r2.status_code == 409 and _code(r2) in ("superseded", "stale_workbook"), r2.text
    S["freed_b"] = (r, "Wednesday")


def test_e27_unassigned_blocks_publish():
    wb, cols, rows = _wb(_export())
    ws, r, p, _ = _first_lesson(wb, cols, rows, S["secs"][0], "Monday")
    ws.cell(row=r, column=cols[S["secs"][0]]).value = "UNASSIGNED"
    imp = _upload(_save(wb)).json()
    assert imp["partial"] and any(w["code"] == "unassigned_period" for w in imp["validation"]["warnings"])
    assert _apply(imp["id"], accept_partial=True).status_code == 200
    v = _as("a").post(f"{API}/school/timetable/school/validate", json={"academic_year_id": S["y"]}).json()
    codes = {e["code"] for s in v["sections"] for e in s["errors"]}
    assert not v["ok"] and "unassigned_gaps" in codes, codes
    assert _as("a").post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]}).status_code == 409
    wb2, cols2, rows2 = _wb(_export("draft"))
    assert wb2["Monday"].cell(row=r, column=cols2[S["secs"][0]]).value == "UNASSIGNED"


def test_e30_restore_then_roundtrip():
    c = _as("a")
    assert c.post(f"{API}/school/timetable/versions/{S['v1']}/restore").status_code == 200
    imp = _upload(_export()).json()
    assert imp["summary"]["total"] == 0 and imp["validation"]["ok"] and not imp["partial"], imp["validation"]
    assert _apply(imp["id"]).status_code == 200
    old_v = _as("a").get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": S["y"], "source": S["v1"]}).content
    assert _code(_upload(old_v)) == "stale_workbook"
    r = c.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200 and r.json()["notifications"]["changed_cells"] == 0


def test_e40_wrong_school_on_unknown_import_and_bad_id():
    assert _as("a").get(f"{API}/school/timetable/review-workbook/imports/000000000000000000000000").status_code == 404
    r = _as("a").get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": S["y"], "source": "000000000000000000000000"})
    assert r.status_code == 404
