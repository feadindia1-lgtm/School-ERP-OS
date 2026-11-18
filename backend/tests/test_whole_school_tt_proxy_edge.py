"""Edge cases for whole-school generator / versions / daily proxy runs (iteration 20).

Reuses the fixture builder of test_whole_school_tt_proxy (fresh TEST tenant with its own RUN id).
"""
import os
import sys
import uuid

import requests

sys.path.insert(0, os.path.dirname(__file__))
import test_whole_school_tt_proxy as base  # noqa: E402  (module object is not collected by pytest)

API = base.API
E: dict = {}


def _code(r):
    try:
        return base._code(r)
    except Exception:
        return None


# --- setup: fresh tenant, complete generation, apply, publish v1
def test_00_setup_school_generated_and_published():
    base.RUN = "e" + uuid.uuid4().hex[:5]
    base.S = {}
    base.test_00_bootstrap()
    S = base.S; E["S"] = S; s = S["s"]
    run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
    assert run["status"] == "complete", run.get("deficiencies")
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={})
    assert r.status_code == 200, r.text
    r = s.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200, r.text
    E["v1"] = r.json()["version"]


# --- generator fill mode keeps existing cells
def test_10_fill_mode_keeps_existing_cells():
    S = E["S"]; s = S["s"]
    grid = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": S["secs"][0]}).json()
    victim = grid["slots"][0]
    assert s.delete(f"{API}/school/timetable/slots/{victim['id']}").status_code == 200
    kept = {(x["weekday"], x["period_no"], x["teacher_user_id"], x["subject_id"]) for x in grid["slots"][1:]}
    run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"], "mode": "fill"}).json()
    assert run["status"] == "complete", run.get("deficiencies")
    assert run["stats"]["required_periods"] == 1 and len(run["placements"]) == 1
    p = run["placements"][0]
    assert p["section_id"] == S["secs"][0] and p["subject_id"] == victim["subject_id"]
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={})
    assert r.status_code == 200, r.text
    after = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": S["secs"][0]}).json()["slots"]
    assert len(after) == 16
    now = {(x["weekday"], x["period_no"], x["teacher_user_id"], x["subject_id"]) for x in after}
    assert kept <= now, "fill mode must keep the existing cells"


# --- locked section is skipped by the generator; restore blocked while locked
def test_20_locked_section_skipped_and_restore_blocked():
    S = E["S"]; s = S["s"]
    sec_b = S["secs"][1]
    before = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": sec_b}).json()["slots"]
    r = s.post(f"{API}/school/timetable/sections/lock", json={"academic_year_id": S["y"], "section_id": sec_b, "locked": True})
    assert r.status_code == 200, r.text
    try:
        run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
        assert sec_b not in run["section_ids"]
        assert any(d["code"] == "section_locked" and d["section_id"] == sec_b for d in run["diagnostics"])
        assert all(p["section_id"] != sec_b for p in run["placements"])
        rr = s.post(f"{API}/school/timetable/versions/{E['v1']['id']}/restore")
        assert rr.status_code == 409 and _code(rr) == "timetable_locked"
        after = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": sec_b}).json()["slots"]
        assert sorted(x["id"] for x in after) == sorted(x["id"] for x in before)
    finally:
        s.post(f"{API}/school/timetable/sections/lock", json={"academic_year_id": S["y"], "section_id": sec_b, "locked": False})
    assert s.post(f"{API}/school/timetable/versions/{E['v1']['id']}/restore").status_code == 200
    r = s.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200 and r.json()["version"]["version_no"] == 2


# --- proxy run fixture: Thursday with one confirmed absent teacher
def test_30_run_with_absence_and_override():
    S = E["S"]; s = S["s"]
    s.put(f"{API}/school/proxy/config", json={"timezone": "Asia/Kolkata", "cutoff_time": "09:30", "approval_mode": "approval_required"})
    thu = base._last(3); E["thu"] = thu
    for k in S["t"]:
        st = "absent" if k == "t3" else "present"
        s.post(f"{API}/school/attendance/staff/manual", json={"employee_id": S["emp"][k], "date": thu, "status": st, "reason": "scan"})
    r = s.post(f"{API}/school/proxy/runs", json={"date": thu})
    assert r.status_code == 200, r.text
    run = r.json(); E["run"] = run
    assert run["attendance_state"] == "ok"
    assert any(a["teacher_user_id"] == S["t"]["t3"] and a["state"] == "confirmed" for a in run["absences"])
    proposed = [a for a in run["assignments"] if a["state"] == "proposed"]
    assert proposed, f"expected covers, got uncovered={run['uncovered']}"
    target = proposed[0]; E["key"] = target["key"]
    daily = s.get(f"{API}/school/timetable/daily", params={"date": thu, "academic_year_id": S["y"]}).json()["rows"]
    busy = {r["teacher_user_id"] for r in daily if r["period_no"] == target["period_no"] and r["teacher_user_id"]} - {S["t"]["t3"]}
    if busy:
        bad = s.post(f"{API}/school/proxy/runs/{run['id']}/assignments/{target['key']}/override",
                     json={"substitute_teacher_user_id": sorted(busy)[0]})
        assert bad.status_code == 409 and _code(bad) == "substitute_unavailable", bad.text
    taken = {a["substitute_teacher_user_id"] for a in proposed if a["period_no"] == target["period_no"]}
    free = [u for u in S["t"].values() if u not in busy and u != S["t"]["t3"] and u not in taken]
    if not free:
        free = [target["substitute_teacher_user_id"]]
    ok = s.post(f"{API}/school/proxy/runs/{run['id']}/assignments/{target['key']}/override",
                json={"substitute_teacher_user_id": free[0], "note": "TEST override"})
    assert ok.status_code == 200, ok.text
    a = next(x for x in ok.json()["assignments"] if x["key"] == target["key"])
    assert a["substitute_teacher_user_id"] == free[0]
    # invalid substitute (owner, not a teacher) -> 400
    me = s.get(f"{API}/auth/me").json()
    uid = me.get("id") or (me.get("user") or {}).get("id")
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/assignments/{target['key']}/override",
                  json={"substitute_teacher_user_id": uid}).status_code == 400
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/assignments/nokey:9/override",
                  json={"substitute_teacher_user_id": free[0]}).status_code == 404
    E["run"] = ok.json(); E["override_sub"] = free[0]


# --- manual record absence
def test_31_manual_record_absence():
    S = E["S"]; s = S["s"]; run = E["run"]
    r = s.post(f"{API}/school/proxy/runs/{run['id']}/absences", json={"teacher_user_id": S["t"]["t5"], "reason": "TEST went home sick"})
    assert r.status_code == 200, r.text
    a = next(x for x in r.json()["absences"] if x["teacher_user_id"] == S["t"]["t5"])
    assert a["state"] == "confirmed" and a["source"] == "manual" and a["confirmed_by_name"] and a["confirm_reason"].startswith("TEST")
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/absences", json={"teacher_user_id": S["t"]["t5"], "reason": "x"}).status_code == 422
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/absences", json={"teacher_user_id": "0" * 24, "reason": "nobody"}).status_code == 400
    E["run"] = r.json()


# --- reject run then retry; nothing applied
def test_32_reject_then_retry():
    S = E["S"]; s = S["s"]; run = E["run"]
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/reject", json={"reason": "no"}).status_code == 422
    r = s.post(f"{API}/school/proxy/runs/{run['id']}/reject", json={"reason": "TEST wrong plan"})
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/approve", json={}).status_code == 409
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/reject", json={"reason": "TEST again"}).status_code == 409
    assert s.get(f"{API}/school/proxy/substitutions", params={"date": E["thu"]}).json() == []
    again = s.post(f"{API}/school/proxy/runs/{run['id']}/retry")
    assert again.status_code == 200
    run = again.json()
    assert run["status"] in {"awaiting_approval", "needs_review"}
    # manual absence + override survive the retry
    assert any(a["teacher_user_id"] == S["t"]["t5"] and a["source"] == "manual" for a in run["absences"])
    for u in run["uncovered"]:
        run = s.post(f"{API}/school/proxy/runs/{run['id']}/uncovered/{u['key']}/decide", json={"decision": "free_period"}).json()
    assert run["status"] == "awaiting_approval", run["issues"]
    ap = s.post(f"{API}/school/proxy/runs/{run['id']}/approve", json={})
    assert ap.status_code == 200 and ap.json()["status"] == "applied"
    n = len([a for a in ap.json()["assignments"] if a["state"] == "applied"])
    s.post(f"{API}/school/proxy/runs/{run['id']}/retry")
    subs = s.get(f"{API}/school/proxy/substitutions", params={"date": E["thu"]}).json()
    assert len(subs) == n
    E["run"] = ap.json()


# --- teacher role forbidden on admin actions
def test_40_teacher_forbidden():
    S = E["S"]
    ts = base._sess(f"t2-{base.RUN}@wga.example.com", base.TPW)
    assert ts.post(f"{API}/school/proxy/runs", json={"date": E["thu"]}).status_code == 403
    assert ts.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]}).status_code == 403
    assert ts.post(f"{API}/school/timetable/versions/{E['v1']['id']}/restore").status_code == 403
    assert ts.post(f"{API}/school/proxy/runs/{E['run']['id']}/reject", json={"reason": "TEST nope"}).status_code == 403
    assert ts.get(f"{API}/school/outbox-events").status_code == 403


# --- cross-tenant isolation
def test_50_cross_tenant_404():
    S = E["S"]; b = S["sB"]; rid = E["run"]["id"]
    assert b.post(f"{API}/school/proxy/runs/{rid}/retry").status_code == 404
    assert b.post(f"{API}/school/proxy/runs/{rid}/approve", json={}).status_code == 404
    assert b.post(f"{API}/school/proxy/runs/{rid}/reject", json={"reason": "TEST cross"}).status_code == 404
    assert b.post(f"{API}/school/proxy/runs/{rid}/absences", json={"teacher_user_id": S["t"]["t1"], "reason": "TEST cross"}).status_code == 404
    assert b.post(f"{API}/school/timetable/versions/{E['v1']['id']}/restore").status_code == 404
    assert b.get(f"{API}/school/timetable/export", params={"academic_year_id": S["y"], "format": "csv"}).status_code == 404
    assert b.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]}).status_code == 404


# --- proxy config validation
def test_60_proxy_config_timezone_validation():
    s = E["S"]["s"]
    r = s.put(f"{API}/school/proxy/config", json={"timezone": "Mars/Olympus"})
    assert r.status_code == 400
    r = s.put(f"{API}/school/proxy/config", json={"approval_mode": "yolo"})
    assert r.status_code in (400, 422)
    cfg = s.get(f"{API}/school/proxy/config").json()
    assert cfg.get("approval_mode") == "approval_required"
