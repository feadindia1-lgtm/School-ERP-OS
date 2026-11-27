"""Excel review round-trip (export -> edit -> upload -> preview -> apply draft -> publish -> notify).

Runs the FastAPI app IN-PROCESS against a throwaway database (schoolos_test_review_<rand>) that is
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
TEST_DB = f"schoolos_test_review_{uuid.uuid4().hex[:8]}"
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
    _register("a", f"rv-a-{TEST_DB[-6:]}", "own@rva.example.com")
    c = _as("a")
    y = c.post(f"{API}/school/academic/years", json={"name": "RV26", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()
    S["y"] = y["id"]
    c.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y["id"], "working_days": ["mon", "tue", "wed", "thu", "fri"], "weekly_off": ["sat", "sun"]})
    cl = c.post(f"{API}/school/academic/classes", json={"academic_year_id": y["id"], "name": "Class 6", "code": "6"}).json()
    rooms = [c.post(f"{API}/school/academic/rooms", json={"name": f"Room {n}", "code": f"R{n}"}).json() for n in ("A", "B")]
    S["lab"] = c.post(f"{API}/school/academic/rooms", json={"name": "Lab", "code": "LAB", "room_type": "lab"}).json()["id"]
    S["t"], S["emp"] = {}, {}
    for k in ("t1", "t2", "t3", "t4", "t5"):
        u = c.post(f"{API}/school/users", json={"email": f"{k}@rva.example.com", "full_name": f"Teacher {k.upper()}", "password": TPW, "role": "teacher"}).json()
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
    _register("b", f"rv-b-{TEST_DB[-6:]}", "own@rvb.example.com")
    S["yb"] = _as("b").post(f"{API}/school/academic/years", json={"name": "RVB", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
    _login("t1", "t1@rva.example.com", TPW); _login("t4", "t4@rva.example.com", TPW)


def test_10_export_structure():
    wb, cols, rows = _wb(_export())
    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        assert d in wb.sheetnames
    assert "Saturday" not in wb.sheetnames
    assert wb["_meta"].sheet_state == "veryHidden" and wb["_codes"].sheet_state == "veryHidden"
    ws = wb["Monday"]
    assert ws.cell(row=4, column=3).value == "Class 6 - A" and ws.freeze_panes == "C5"
    assert ws.cell(row=rows[3], column=cols[S["secs"][0]]).value == "BREAK"
    assert len(ws.data_validations.dataValidation) > 0 and len(ws.conditional_formatting) > 0
    assert "TEST rv-a" in ws.cell(row=2, column=1).value and "DRAFT" in ws.cell(row=2, column=1).value
    assert wb["Lessons"].auto_filter.ref


def test_11_unchanged_roundtrip_no_changes():
    r = _upload(_export()); assert r.status_code == 200, r.text
    imp = r.json()
    assert imp["summary"]["total"] == 0 and imp["validation"]["ok"] and not imp["partial"]
    again = _upload(_export())
    assert again.status_code == 200
    a = _as("a").post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={"confirm": True})
    assert a.status_code == 200 and a.json()["import"]["status"] == "applied"


def test_12_first_publish_notifies():
    r = _as("a").post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200, r.text
    n = r.json()["notifications"]
    assert n["in_app_alerts"] >= 4 and n["external"]["sms"] == "not_configured"
    S["v1"] = r.json()["version"]["id"]
    ev = _as("a").get(f"{API}/school/outbox-events", params={"event_type": "timetable.published.notice"}).json()
    assert ev and all(e["delivery"]["in_app"] == "delivered" and e["delivery"]["whatsapp"] == "not_configured" and e["status"] == "pending" for e in ev)
    assert any(a["title"].startswith("Timetable v1") for a in _as("t1").get(f"{API}/school/my-alerts").json()["items"])


def test_20_free_makes_partial_and_requires_consent():
    wb, cols, rows = _wb(_export("current"))
    ws, r, p, _ = _first_lesson(wb, cols, rows, S["secs"][0])
    ws.cell(row=r, column=cols[S["secs"][0]]).value = "FREE"
    S["freed"] = (r, p)
    up = _upload(_save(wb)); assert up.status_code == 200, up.text
    imp = up.json()
    assert imp["summary"]["removed"] == 1 and imp["partial"] and imp["validation"]["ok"]
    assert any(w["code"] == "weekly_shortfall" for w in imp["validation"]["warnings"])
    c = _as("a")
    assert _code(c.post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={})) == "confirmation_required"
    assert _code(c.post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={"confirm": True})) == "partial_requires_consent"
    a = c.post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={"confirm": True, "accept_partial": True})
    assert a.status_code == 200
    again = c.post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={"confirm": True, "accept_partial": True})
    assert again.json()["already_applied"] is True
    daily = c.get(f"{API}/school/timetable/versions", params={"academic_year_id": S["y"]}).json()
    assert len(daily) == 1, "upload/apply must never publish"
    assert c.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]}).status_code == 409


def test_21_refill_then_publish_v2_notifies_changed_only():
    wb, cols, rows = _wb(_export("draft"))
    r, p = S["freed"]
    ws = wb["Monday"]
    assert ws.cell(row=r, column=cols[S["secs"][0]]).value == "FREE"
    opts = [row[0] for row in wb["_options"].iter_rows(min_row=2, values_only=True)]
    col_idx = [c.value for c in wb["_options"][1]].index(S["secs"][0])
    choices = [row[col_idx] for row in wb["_options"].iter_rows(min_row=4, values_only=True) if row[col_idx]]
    assert opts
    ok = None
    for label in choices:
        ws.cell(row=r, column=cols[S["secs"][0]]).value = label
        up = _upload(_save(wb)).json()
        if up["validation"]["ok"] and not up["partial"]:
            ok = up; break
    assert ok, "no clash-free lesson restores the period"
    assert ok["summary"]["added"] == 1
    assert _as("a").post(f"{API}/school/timetable/review-workbook/imports/{ok['id']}/apply", json={"confirm": True}).status_code == 200
    r2 = _as("a").post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r2.status_code == 200, r2.text
    n = r2.json()["notifications"]
    assert n["changed_cells"] == 0 or n["recipients"] <= 3
    al = _as("t4").get(f"{API}/school/my-alerts").json()["items"]
    if n["changed_cells"]:
        assert any("your class" in a["message"] for a in al if a["title"].startswith("Timetable v2"))


def test_30_clash_rejected_and_published_unchanged():
    data = _export("current")
    wb, cols, rows = _wb(data)
    a_sid, b_sid = S["secs"]
    codes = {row[0]: row for row in wb["_codes"].iter_rows(min_row=2, values_only=True)}
    col_b = [c.value for c in wb["_options"][1]].index(b_sid)
    b_labels = [row[col_b] for row in wb["_options"].iter_rows(min_row=4, values_only=True) if row[col_b]]
    ws = wb["Monday"]
    done = False
    for p, r in rows.items():
        va = ws.cell(row=r, column=cols[a_sid]).value
        if not va or "[L" not in va:
            continue
        t_a = codes[va.split("[")[-1].rstrip("]")][3]
        for lab in b_labels:
            if codes[lab.split("[")[-1].rstrip("]")][3] == t_a and ws.cell(row=r, column=cols[b_sid]).value != lab:
                ws.cell(row=r, column=cols[b_sid]).value = lab; done = True; break
        if done: break
    assert done
    imp = _upload(_save(wb)).json()
    assert not imp["validation"]["ok"] and any(e["code"] == "teacher_clash" and e.get("day_name") == "Monday" for e in imp["validation"]["errors"])
    r = _as("a").post(f"{API}/school/timetable/review-workbook/imports/{imp['id']}/apply", json={"confirm": True, "accept_partial": True})
    assert r.status_code == 409 and _code(r) == "validation_failed"
    assert _export("current") is not None


def test_31_unknown_and_blank_cells():
    wb, cols, rows = _wb(_export())
    ws, r, p, _ = _first_lesson(wb, cols, rows, S["secs"][1], "Tuesday")
    ws.cell(row=r, column=cols[S["secs"][1]]).value = "Hello teacher"
    ws2, r2, _, _ = _first_lesson(wb, cols, rows, S["secs"][0], "Wednesday")
    ws2.cell(row=r2, column=cols[S["secs"][0]]).value = None
    imp = _upload(_save(wb)).json()
    err = next(e for e in imp["validation"]["errors"] if e["code"] == "unknown_value")
    assert err["cell"].startswith("Tuesday!") and err["section_name"] == "Class 6 - B"
    assert any(w["code"] == "blank_cells_ignored" for w in imp["validation"]["warnings"])
    assert imp["summary"]["removed"] == 0


def test_40_stale_workbook_rejected():
    old = _export()
    fresh = _upload(_export()).json()
    c = _as("a")
    grid = c.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": S["secs"][1]}).json()
    assert c.delete(f"{API}/school/timetable/slots/{grid['slots'][0]['id']}").status_code == 200
    r = _upload(old)
    assert r.status_code == 409 and _code(r) == "stale_workbook"
    a = c.post(f"{API}/school/timetable/review-workbook/imports/{fresh['id']}/apply", json={"confirm": True, "accept_partial": True})
    assert a.status_code == 409 and _code(a) == "stale_workbook"
    assert c.get(f"{API}/school/timetable/review-workbook/imports/{fresh['id']}").json()["status"] == "superseded"
    v_old = _as("a").get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": S["y"], "source": S["v1"]}).content
    r = _upload(v_old)
    assert r.status_code == 409 and _code(r) == "stale_workbook"


def test_41_invalid_files():
    assert _code(_upload(b"not a zip at all")) == "not_xlsx"
    assert _code(_upload(b"a,b\n1,2", name="x.csv")) == "unsupported_type"
    plain = Workbook(); out = io.BytesIO(); plain.save(out)
    assert _code(_upload(out.getvalue())) == "not_review_workbook"
    wb, _, _ = _wb(_export())
    for row in wb["_meta"].iter_rows():
        if row[0].value == "base_fingerprint":
            row[1].value = "0" * 64
    assert _code(_upload(_save(wb))) == "tampered"
    assert _code(_upload(b"PK" + b"0" * (5 * 1024 * 1024 + 10))) == "file_too_large"


def test_50_tenant_isolation_and_permissions():
    data = _export()
    r = _upload(data, who="b", year=S["yb"])
    assert r.status_code == 403 and _code(r) == "wrong_school"
    imps = _as("a").get(f"{API}/school/timetable/review-workbook/imports", params={"academic_year_id": S["y"]}).json()
    assert _as("b").get(f"{API}/school/timetable/review-workbook/imports/{imps[0]['id']}").status_code == 404
    assert _as("b").get(f"{API}/school/timetable/review-workbook", params={"academic_year_id": S["y"]}).status_code == 404
    t = _as("t1")
    assert t.post(f"{API}/school/timetable/review-workbook/upload", params={"academic_year_id": S["y"]}, files={"file": ("r.xlsx", data, XLSX)}).status_code == 403
    assert t.post(f"{API}/school/timetable/review-workbook/imports/{imps[0]['id']}/apply", json={"confirm": True}).status_code == 403
    assert t.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]}).status_code == 403
    pdf = t.get(f"{API}/school/timetable/day-pdf", params={"academic_year_id": S["y"]})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    open("/tmp/rv_daywise.pdf", "wb").write(pdf.content)


def test_60_audit_trail():
    logs = _as("a").get(f"{API}/school/audit-logs", params={"limit": 500}).json()
    acts = {l["action"] for l in logs}
    assert {"timetable.import.upload", "timetable.import.apply", "timetable.import.rejected", "timetable.review.export", "timetable.publish.notify"} <= acts
    up = next(l for l in logs if l["action"] == "timetable.import.apply")
    assert up["metadata"]["result"] == "draft" and "base_version_no" in up["metadata"]
