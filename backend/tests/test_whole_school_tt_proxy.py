"""Whole-school generator, versions/exports and daily proxy runs — end-to-end via the API.

Creates throwaway TEST tenants only (cleaned up after the suite by the agent cleanup script).
"""
import os
import time
import uuid
from datetime import date, timedelta

import requests

BASE = os.environ.get("REACT_APP_BACKEND_URL", "https://schoolos-foundation-1.preview.emergentagent.com").rstrip("/")
API = f"{BASE}/api/v1"
RUN = uuid.uuid4().hex[:6]
PW = "SchoolOwner@123"
TPW = "Teacher@123"
S: dict = {}


def _cron_secret() -> str:
    for line in open(os.path.join(os.path.dirname(__file__), "..", ".env")):
        if line.startswith("WEBHOOK_CRON_SECRET="):
            return line.split("=", 1)[1].strip().strip('"')
    raise AssertionError("WEBHOOK_CRON_SECRET missing")


def _code(r):
    b = r.json()
    d = b.get("error", {}).get("details") or b.get("detail")
    return d.get("code") if isinstance(d, dict) else None


def _sess(email=None, pw=PW):
    s = requests.Session(); s.headers.update({"Content-Type": "application/json"})
    if email:
        r = s.post(f"{API}/auth/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text
    return s


def _register(slug, email, name):
    s = _sess()
    r = s.post(f"{API}/auth/register-school", json={"school_name": name, "slug": slug, "contact_email": email,
                                                    "owner_full_name": "Owner Test", "owner_email": email, "owner_password": PW})
    assert r.status_code == 201, r.text
    return s


def _last(weekday: int) -> str:
    d = date.today() - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d.isoformat()


def test_00_bootstrap():
    s = _register(f"wg-a-{RUN}", f"own-{RUN}@wga.example.com", f"TEST WG School {RUN}")
    S["s"] = s
    y = s.post(f"{API}/school/academic/years", json={"name": f"WG{RUN}", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()
    S["y"] = y["id"]
    s.put(f"{API}/school/academic/working-day-policy", json={"academic_year_id": y["id"], "working_days": ["mon", "tue", "wed", "thu", "fri"], "weekly_off": ["sat", "sun"]})
    c = s.post(f"{API}/school/academic/classes", json={"academic_year_id": y["id"], "name": "Class 6", "code": "6"}).json()
    S["c"] = c["id"]
    r1 = s.post(f"{API}/school/academic/rooms", json={"name": "Room A", "code": "RA"}).json()
    r2 = s.post(f"{API}/school/academic/rooms", json={"name": "Room B", "code": "RB"}).json()
    lab = s.post(f"{API}/school/academic/rooms", json={"name": "Lab", "code": "LAB", "room_type": "lab"}).json()
    S["lab"] = lab["id"]
    S["secs"] = []
    for name, room in (("A", r1), ("B", r2)):
        S["secs"].append(s.post(f"{API}/school/academic/sections", json={"academic_year_id": y["id"], "class_id": c["id"], "name": name, "room_id": room["id"]}).json()["id"])
    S["sub"] = {}
    for code, nm in (("M", "Maths"), ("SC", "Science"), ("EN", "English"), ("PH", "Physics")):
        S["sub"][code] = s.post(f"{API}/school/academic/subjects", json={"name": nm, "code": code}).json()["id"]
    bell = s.post(f"{API}/school/academic/bell-schedules", json={"academic_year_id": y["id"], "name": "Day", "is_default": True, "periods": [
        {"period_no": 1, "label": "P1", "start_time": "09:00", "end_time": "09:45"},
        {"period_no": 2, "label": "P2", "start_time": "09:45", "end_time": "10:30"},
        {"period_no": 3, "label": "Break", "start_time": "10:30", "end_time": "10:45", "is_break": True},
        {"period_no": 4, "label": "P3", "start_time": "10:45", "end_time": "11:30"},
        {"period_no": 5, "label": "P4", "start_time": "11:30", "end_time": "12:15"}]})
    assert bell.status_code in (200, 201), bell.text
    S["t"], S["emp"] = {}, {}
    for k in ("t1", "t2", "t3", "t4", "t5"):
        u = s.post(f"{API}/school/users", json={"email": f"{k}-{RUN}@wga.example.com", "full_name": f"Teacher {k.upper()}", "password": TPW, "role": "teacher"}).json()
        S["t"][k] = u["id"]
        e = s.post(f"{API}/school/staff/employees", json={"first_name": "Teacher", "last_name": k.upper(), "user_id": u["id"]}).json()
        S["emp"][k] = e["id"]
    plan = (("t1", "M", 5), ("t2", "SC", 4), ("t3", "EN", 5), ("t5", "PH", 2))
    for sec in S["secs"]:
        for t, sub, n in plan:
            r = s.post(f"{API}/school/academic/teacher-assignments", json={"academic_year_id": y["id"], "teacher_user_id": S["t"][t], "class_id": c["id"],
                                                                         "section_id": sec, "subject_id": S["sub"][sub], "weekly_periods": n})
            assert r.status_code in (200, 201), r.text
    r = s.put(f"{API}/school/timetable/generator/settings", json={"academic_year_id": y["id"], "subject_rules": [{"subject_id": S["sub"]["PH"], "room_type": "lab", "max_per_day": 1}]})
    assert r.status_code == 200, r.text
    S["sB"] = _register(f"wg-b-{RUN}", f"own-{RUN}@wgb.example.com", f"TEST WG Other {RUN}")


def test_10_generate_complete_and_deterministic():
    s = S["s"]
    r = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]})
    assert r.status_code == 201, r.text
    run = r.json(); S["run1"] = run
    assert run["status"] == "complete", run["deficiencies"]
    assert run["stats"]["required_periods"] == 32 and run["stats"]["placed_periods"] == 32
    r2 = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
    assert r2["input_hash"] == run["input_hash"]
    key = lambda p: (p["section_id"], p["weekday"], p["period_no"], p["teacher_user_id"])
    assert sorted(map(key, r2["placements"])) == sorted(map(key, run["placements"]))
    S["run1"] = r2


def test_11_constraints_hold():
    pl = S["run1"]["placements"]
    cells = [(p["teacher_user_id"], p["weekday"], p["period_no"]) for p in pl]
    assert len(cells) == len(set(cells)), "teacher double-booked"
    sec_cells = [(p["section_id"], p["weekday"], p["period_no"]) for p in pl]
    assert len(sec_cells) == len(set(sec_cells))
    labs = [(p["weekday"], p["period_no"]) for p in pl if p["subject_id"] == S["sub"]["PH"]]
    assert len(labs) == len(set(labs)) and all(p["room_id"] == S["lab"] for p in pl if p["subject_id"] == S["sub"]["PH"])
    per_day = {}
    for p in pl:
        k = (p["section_id"], p["subject_id"], p["weekday"]); per_day[k] = per_day.get(k, 0) + 1
    assert max(per_day.values()) <= 2
    assert all(v <= 1 for (sec, sub, d), v in per_day.items() if sub == S["sub"]["PH"])


def test_12_partial_needs_consent_and_blocks_publish():
    s = S["s"]
    unavailable = [f"{d}-{p}" for d in ("mon", "tue", "wed", "thu") for p in (1, 2, 4, 5)]
    s.put(f"{API}/school/timetable/generator/settings", json={"academic_year_id": S["y"], "subject_rules": [{"subject_id": S["sub"]["PH"], "room_type": "lab", "max_per_day": 1}],
                                                               "teacher_rules": [{"teacher_user_id": S["t"]["t1"], "unavailable": unavailable}]})
    run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
    assert run["status"] == "partial"
    d = run["deficiencies"][0]
    assert d["missing"] > 0 and d["reasons"] and d["teacher_user_id"] == S["t"]["t1"]
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={})
    assert r.status_code == 409 and _code(r) == "partial_requires_consent"
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={"accept_partial": True})
    assert r.status_code == 200, r.text
    v = s.post(f"{API}/school/timetable/school/validate", json={"academic_year_id": S["y"]}).json()
    assert not v["ok"] and any(e["code"] == "partial_unresolved" for sec in v["sections"] for e in sec["errors"])
    r = s.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 409


def test_13_stale_run_rejected_then_complete_apply():
    s = S["s"]
    s.put(f"{API}/school/timetable/generator/settings", json={"academic_year_id": S["y"], "subject_rules": [{"subject_id": S["sub"]["PH"], "room_type": "lab", "max_per_day": 1}]})
    run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
    assert run["status"] == "complete"
    s.put(f"{API}/school/timetable/generator/settings", json={"academic_year_id": S["y"], "default_teacher_max_per_day": 5,
                                                               "subject_rules": [{"subject_id": S["sub"]["PH"], "room_type": "lab", "max_per_day": 1}]})
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={})
    assert r.status_code == 409 and _code(r) == "stale_run"
    run = s.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).json()
    r = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={})
    assert r.status_code == 200 and r.json()["applied"]
    again = s.post(f"{API}/school/timetable/generator/runs/{run['id']}/apply", json={}).json()
    assert again["already_applied"] is True
    grid = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": S["secs"][0]}).json()
    assert len(grid["slots"]) == 16 and grid["meta"]["status"] == "draft"


def test_20_publish_whole_school_and_versions():
    s = S["s"]
    r = s.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"], "notes": "first"})
    assert r.status_code == 200, r.text
    v1 = r.json()["version"]; S["v1"] = v1
    assert v1["version_no"] == 1 and v1["is_current"]
    vs = s.get(f"{API}/school/timetable/versions", params={"academic_year_id": S["y"]}).json()
    assert len(vs) == 1 and "slots" not in vs[0]


def test_21_exports():
    s = S["s"]
    r = s.get(f"{API}/school/timetable/export", params={"academic_year_id": S["y"], "format": "csv"})
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    txt = r.content.decode("utf-8-sig")
    assert txt.splitlines()[0].startswith("school,academic_year,version,status")
    assert f"TEST WG School {RUN}" in txt and ",published," in txt and f"WG{RUN}" in txt
    x = s.get(f"{API}/school/timetable/export", params={"academic_year_id": S["y"], "format": "xlsx", "view": "teacher"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    p = s.get(f"{API}/school/timetable/export", params={"academic_year_id": S["y"], "format": "pdf"})
    assert p.status_code == 200 and p.content[:4] == b"%PDF"
    open("/tmp/wg_export.pdf", "wb").write(p.content)
    d = s.get(f"{API}/school/timetable/export", params={"academic_year_id": S["y"], "format": "csv", "source": "draft"})
    assert ",draft," in d.content.decode("utf-8-sig")


def test_22_edit_keeps_published_then_restore():
    s = S["s"]
    grid = s.get(f"{API}/school/timetable/grid", params={"academic_year_id": S["y"], "section_id": S["secs"][0]}).json()
    victim = grid["slots"][0]
    assert s.delete(f"{API}/school/timetable/slots/{victim['id']}").status_code == 200
    daily = s.get(f"{API}/school/timetable/daily", params={"date": _last(victim_wd_index(victim["weekday"])), "academic_year_id": S["y"], "section_id": S["secs"][0]}).json()
    assert daily["source"] == "published_version" and any(r["period_no"] == victim["period_no"] for r in daily["rows"])
    r = s.post(f"{API}/school/timetable/versions/{S['v1']['id']}/restore")
    assert r.status_code == 200 and r.json()["slots"] == 32
    r = s.post(f"{API}/school/timetable/school/publish", json={"academic_year_id": S["y"]})
    assert r.status_code == 200 and r.json()["version"]["version_no"] == 2
    vs = s.get(f"{API}/school/timetable/versions", params={"academic_year_id": S["y"]}).json()
    assert [v["is_current"] for v in vs] == [True, False]


def victim_wd_index(wd: str) -> int:
    return ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(wd)


def _teachers_on(date_iso: str) -> set:
    rows = S["s"].get(f"{API}/school/timetable/daily", params={"date": date_iso, "academic_year_id": S["y"]}).json()["rows"]
    return {r["teacher_user_id"] for r in rows if r["teacher_user_id"]}


def test_30_attendance_unavailable_needs_review():
    s = S["s"]
    s.put(f"{API}/school/proxy/config", json={"timezone": "Asia/Kolkata", "cutoff_time": "09:30"})
    S["mon"] = _last(0)
    lt = s.post(f"{API}/school/staff/leave-types", json={"name": "Casual", "code": "CL", "is_paid": True, "approval_steps": 1}).json()
    la = s.post(f"{API}/school/staff/leave-applications", json={"employee_id": S["emp"]["t1"], "leave_type_id": lt["id"], "start_date": S["mon"],
                                                                "end_date": S["mon"], "days": 1, "reason": "fever"}).json()
    assert s.post(f"{API}/school/staff/leave-applications/{la['id']}/approve", json={}).status_code == 200
    r = s.post(f"{API}/school/proxy/runs", json={"date": S["mon"]})
    assert r.status_code == 200, r.text
    run = r.json(); S["run"] = run
    assert run["status"] == "needs_review" and run["attendance_state"] == "unavailable"
    assert any(a["teacher_user_id"] == S["t"]["t1"] and a["state"] == "confirmed" and a["source"] == "leave" for a in run["absences"])
    assert s.post(f"{API}/school/proxy/runs/{run['id']}/approve", json={}).status_code == 409
    assert s.get(f"{API}/school/proxy/substitutions", params={"date": S["mon"]}).json() == []


def test_31_unmarked_flagged_and_confirmed():
    s = S["s"]
    on = _teachers_on(S["mon"]) - {S["t"]["t1"]}
    S["unmarked"] = sorted(on)[0]
    for k, uid in S["t"].items():
        if uid in (S["t"]["t1"], S["unmarked"]):
            continue
        s.post(f"{API}/school/attendance/staff/manual", json={"employee_id": S["emp"][k], "date": S["mon"], "status": "present", "reason": "scan"})
    run = s.post(f"{API}/school/proxy/runs/{S['run']['id']}/retry").json()
    assert run["attendance_state"] == "ok" and run["status"] == "needs_review"
    flag = next(a for a in run["absences"] if a["teacher_user_id"] == S["unmarked"])
    assert flag["state"] == "needs_confirmation"
    assert not any(a["original_teacher_user_id"] == S["unmarked"] for a in run["assignments"])
    r = s.post(f"{API}/school/proxy/runs/{run['id']}/absences/{S['unmarked']}/confirm", json={"decision": "present", "reason": "Scanner offline, seen at assembly"})
    assert r.status_code == 200, r.text
    a = next(a for a in r.json()["absences"] if a["teacher_user_id"] == S["unmarked"])
    assert a["state"] == "dismissed" and a["confirmed_by_name"] and a["confirmed_at"] and a["confirm_reason"].startswith("Scanner")
    logs = s.get(f"{API}/school/audit-logs", params={"action": "proxy.absence.confirm"}).json()
    assert any((l.get("metadata") or {}).get("teacher_user_id") == S["unmarked"] for l in logs)
    S["run"] = r.json()


def test_32_decide_uncovered_and_approve_idempotent():
    s = S["s"]; run = S["run"]
    for u in run["uncovered"]:
        run = s.post(f"{API}/school/proxy/runs/{run['id']}/uncovered/{u['key']}/decide", json={"decision": "free_period", "note": "library"}).json()
    assert run["status"] == "awaiting_approval", run["issues"]
    covers = [a for a in run["assignments"] if a["state"] == "proposed"]
    assert covers and all(a["substitute_teacher_user_id"] not in (S["t"]["t1"],) for a in covers)
    busy = [(a["substitute_teacher_user_id"], a["period_no"]) for a in covers]
    assert len(busy) == len(set(busy))
    r = s.post(f"{API}/school/proxy/runs/{run['id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied" and r.json()["apply_mode"] == "manual"
    subs = s.get(f"{API}/school/proxy/substitutions", params={"date": S["mon"]}).json()
    assert len(subs) == len(covers) and all(x["proxy_run_id"] == run["id"] and x["status"] == "approved" for x in subs)
    S["covers"] = covers
    ev1 = s.get(f"{API}/school/outbox-events").json()
    s.post(f"{API}/school/proxy/runs/{run['id']}/approve", json={})
    again = s.post(f"{API}/school/proxy/runs/{run['id']}/retry").json()
    assert again["status"] == "applied"
    assert len(s.get(f"{API}/school/proxy/substitutions", params={"date": S["mon"]}).json()) == len(covers)
    assert len(s.get(f"{API}/school/outbox-events").json()) == len(ev1)
    assert any(e["event_type"] == "proxy.assignment.approved" for e in ev1)


def test_33_targeted_alerts_and_daily_view():
    sub_tu = S["covers"][0]["substitute_teacher_user_id"]
    k = next(k for k, v in S["t"].items() if v == sub_tu)
    ts = _sess(f"{k}-{RUN}@wga.example.com", TPW)
    al = ts.get(f"{API}/school/my-alerts").json()
    mine = [a for a in al["items"] if a["title"] == "Proxy duty assigned"]
    assert len(mine) == sum(1 for c in S["covers"] if c["substitute_teacher_user_id"] == sub_tu)
    day = ts.get(f"{API}/school/timetable/daily", params={"date": S["mon"], "academic_year_id": S["y"], "mine": True}).json()
    assert any(r["kind"] == "proxy_duty" for r in day["rows"])
    full = S["s"].get(f"{API}/school/timetable/daily", params={"date": S["mon"], "academic_year_id": S["y"]}).json()
    assert any(r["substitute_name"] for r in full["rows"]) and full["run"]["status"] == "applied"
    assert ts.post(f"{API}/school/timetable/generator/runs", json={"academic_year_id": S["y"]}).status_code == 403
    assert ts.post(f"{API}/school/proxy/runs/{S['run']['id']}/approve", json={}).status_code == 403
    assert ts.post(f"{API}/school/my-alerts/{mine[0]['id']}/ack").status_code == 200


def test_34_correction_cancels_applied():
    s = S["s"]
    r = s.post(f"{API}/school/proxy/runs/{S['run']['id']}/absences/{S['t']['t1']}/confirm", json={"decision": "present", "reason": "Returned early"})
    assert r.status_code == 200
    subs = s.get(f"{API}/school/proxy/substitutions", params={"date": S["mon"]}).json()
    assert subs and all(x["status"] == "cancelled" for x in subs)


def test_40_skip_weekend_and_holiday():
    s = S["s"]
    sun = s.post(f"{API}/school/proxy/runs", json={"date": _last(6)}).json()
    assert sun["status"] == "skipped" and "Weekly off" in sun["skip_reason"]
    wed = _last(2)
    s.post(f"{API}/school/academic/holidays", json={"academic_year_id": S["y"], "name": "Founders Day", "start_date": wed, "end_date": wed})
    h = s.post(f"{API}/school/proxy/runs", json={"date": wed}).json()
    assert h["status"] == "skipped" and "Founders Day" in h["skip_reason"]


def test_41_auto_apply_respects_safeguards():
    s = S["s"]
    s.put(f"{API}/school/proxy/config", json={"approval_mode": "auto_apply"})
    tue = _last(1)
    for k in S["t"]:
        s.post(f"{API}/school/attendance/staff/manual", json={"employee_id": S["emp"][k], "date": tue, "status": "present", "reason": "scan"})
    on = sorted(_teachers_on(tue))
    s.post(f"{API}/school/attendance/staff/manual", json={"employee_id": next(S["emp"][k] for k, v in S["t"].items() if v == on[0]), "date": tue, "status": "absent", "reason": "sick"})
    run = s.post(f"{API}/school/proxy/runs", json={"date": tue}).json()
    if run["uncovered"]:
        assert run["status"] == "needs_review" and not run.get("applied_at")
    else:
        assert run["status"] == "applied" and run["apply_mode"] == "auto"
    s.put(f"{API}/school/proxy/config", json={"approval_mode": "approval_required"})


def test_50_cron_tick_auth_idempotent():
    s = S["s"]
    assert requests.post(f"{API}/cron/proxy-tick", json={}).status_code == 401
    assert requests.post(f"{API}/cron/proxy-tick", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    s.put(f"{API}/school/proxy/config", json={"auto_run_enabled": True, "auto_run_time": "00:00", "cutoff_time": "00:00"})
    h = {"Authorization": f"Bearer {_cron_secret()}", "X-Webhook-Id": f"test-{RUN}-1"}
    r = requests.post(f"{API}/cron/proxy-tick", json={"event": "schedule.triggered", "schedule_id": "proxy-daily-tick", "run_id": f"test-{RUN}-1", "data": None}, headers=h)
    assert r.status_code == 202 and r.json()["duplicate"] is False
    assert requests.post(f"{API}/cron/proxy-tick", json={}, headers=h).json()["duplicate"] is True
    time.sleep(6)
    runs = s.get(f"{API}/school/proxy/runs").json()
    sched = [x for x in runs if x["trigger"] == "scheduled"]
    assert len(sched) == 1
    h2 = {"Authorization": h["Authorization"], "X-Webhook-Id": f"test-{RUN}-2"}
    requests.post(f"{API}/cron/proxy-tick", json={}, headers=h2)
    time.sleep(4)
    assert len([x for x in s.get(f"{API}/school/proxy/runs").json() if x["trigger"] == "scheduled"]) == 1
    s.put(f"{API}/school/proxy/config", json={"auto_run_enabled": False})


def test_60_tenant_isolation():
    b = S["sB"]
    assert b.get(f"{API}/school/proxy/runs/{S['run']['id']}").status_code == 404
    assert b.get(f"{API}/school/timetable/versions/{S['v1']['id']}").status_code == 404
    assert b.post(f"{API}/school/timetable/generator/runs/{S['run1']['id']}/apply", json={}).status_code == 404
    assert b.get(f"{API}/school/proxy/runs").json() == []
