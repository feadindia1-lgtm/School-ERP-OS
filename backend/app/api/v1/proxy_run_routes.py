"""Daily proxy runs (scheduled + manual), daily schedule overlay, targeted alerts, outbox, cron tick.

  POST /school/proxy/runs                         (Run now for a date)
  GET  /school/proxy/runs                         + /by-date, /{id}
  POST /school/proxy/runs/{id}/retry
  POST /school/proxy/runs/{id}/absences           (add a manual absence)
  POST /school/proxy/runs/{id}/absences/{tu}/confirm
  POST /school/proxy/runs/{id}/assignments/{key}/override
  POST /school/proxy/runs/{id}/uncovered/{key}/decide
  POST /school/proxy/runs/{id}/approve | /reject
  GET  /school/timetable/daily                    (published timetable + approved proxies)
  GET  /school/my-alerts  + POST /school/my-alerts/{id}/ack
  GET  /school/outbox-events
  POST /cron/proxy-tick                           (platform cron, bearer secret)
"""
import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.api.v1.timetable_gen_routes import current_version, published_slots
from app.services import half_day as hd
from app.api.v1.timetable_routes import _get_proxy_config, _get_working_policy, _oid, _out, _rank_candidates, _weekday_of
from app.core.db import get_db
from app.core.deps import get_current_user, require_permission
from app.core.permissions import (
    P_PROXY_APPROVE, P_PROXY_CONFIG, P_PROXY_MANAGE, P_PROXY_VIEW, P_TIMETABLE_VIEW, ROLE_PERMISSIONS,
)
from app.models.timetable import ProxyRun, Substitution
from app.services.alert_service import create_alert
from app.services.audit_service import log_event
from app.services.outbox import emit_event

log = logging.getLogger("proxy_runs")
router = APIRouter(prefix="/school", tags=["proxy-runs"])
cron_router = APIRouter(prefix="/cron", tags=["cron"])
ACTIVE_SUB = ["approved", "pending", "recommended"]
PERIOD_DECISIONS = {"free_period", "merge", "cancel"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return ZoneInfo("UTC")


async def _resolve_year(db, tid: str, date: str, yid: str | None) -> dict | None:
    if yid:
        y = await db.academic_years.find_one({"_id": _oid(yid), "tenant_id": tid})
        if not y: raise HTTPException(status_code=404, detail="Academic year not found")
        return y
    y = await db.academic_years.find_one({"tenant_id": tid, "start_date": {"$lte": date}, "end_date": {"$gte": date}},
                                         sort=[("is_current", -1)])
    return y or await db.academic_years.find_one({"tenant_id": tid, "is_current": True})


async def _non_working_reason(db, tid: str, yid: str, date: str) -> str | None:
    wd = _weekday_of(date)
    pol = await _get_working_policy(db, tid, yid)
    if wd in pol.get("weekly_off", []):
        return f"Weekly off ({wd})"
    if wd not in pol.get("working_days", []):
        return f"Non-working day ({wd})"
    hol = await db.holidays.find_one({"tenant_id": tid, "academic_year_id": yid, "start_date": {"$lte": date},
                                      "end_date": {"$gte": date}, "category": {"$ne": "optional"}})
    return f"Holiday: {hol.get('name')}" if hol else None


async def _lookups(db, tid: str, yid: str) -> dict:
    classes = {str(c["_id"]): c.get("name") for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(1000)}
    secs = await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)
    return {
        "sections": {str(s["_id"]): f"{classes.get(s['class_id'], '?')} - {s.get('name')}" for s in secs},
        "class_teacher": {str(s["_id"]): s.get("class_teacher_user_id") for s in secs},
        "subjects": {str(s["_id"]): s.get("name") for s in await db.subjects.find({"tenant_id": tid}).to_list(5000)},
        "users": {str(u["_id"]): u for u in await db.users.find({"tenant_id": tid}, {"password_hash": 0}).to_list(10000)},
        "rooms": {str(r["_id"]): r.get("code") or r.get("name") for r in await db.rooms.find({"tenant_id": tid}).to_list(5000)},
    }


async def _reload(db, oid) -> dict:
    """Internal raw run doc (callers serialise with _out)."""
    found = await db.proxy_runs.find_one({"_id": oid})
    return dict(found)


def _uname(lk: dict, uid: str | None) -> str | None:
    u = lk["users"].get(uid or "")
    return (u.get("full_name") or u.get("email")) if u else None


async def _approver_ids(db, tid: str) -> list[str]:
    roles = [r for r, perms in ROLE_PERMISSIONS.items() if P_PROXY_APPROVE in perms]
    docs = await db.users.find({"tenant_id": tid, "status": "active",
                                "$or": [{"role": {"$in": roles}}, {"extra_permissions": P_PROXY_APPROVE}]}, {"_id": 1}).to_list(500)
    return sorted(str(d["_id"]) for d in docs)


# ---------------- planning ----------------
async def _collect_absences(db, tid: str, run: dict, cfg: dict, tenant: dict, teacher_slots: dict, lk: dict) -> tuple[dict, str]:
    date = run["date"]
    absences: dict[str, dict] = {}
    if cfg.get("use_leave_source", True):
        for lv in await db.leave_applications.find({"tenant_id": tid, "status": "approved", "start_date": {"$lte": date},
                                                    "end_date": {"$gte": date}}).to_list(1000):
            emp = await db.employees.find_one({"_id": _oid(lv["employee_id"]), "tenant_id": tid})
            if not emp or not emp.get("user_id"):
                continue
            absences[emp["user_id"]] = {"teacher_user_id": emp["user_id"], "employee_id": str(emp["_id"]), "state": "confirmed",
                                        "source": "leave", "reason": f"Approved leave{': ' + lv['reason'] if lv.get('reason') else ''}",
                                        "confirmed_by_user_id": lv.get("approved_by_user_id"),
                                        "confirmed_by_name": _uname(lk, lv.get("approved_by_user_id")) or "Leave approval",
                                        "confirmed_at": str(lv.get("updated_at") or ""), "confirm_reason": "Leave approved"}
    tz = _zone(tenant.get("timezone"))
    local = datetime.now(tz)
    cutoff = cfg.get("cutoff_time") or "09:30"
    cutoff_passed = date < local.date().isoformat() or (date == local.date().isoformat() and local.strftime("%H:%M") >= cutoff)
    if not cfg.get("use_attendance_source", True):
        att_state = "disabled"
    elif not cutoff_passed:
        att_state = "pending_cutoff"
    else:
        rows = await db.staff_attendance.find({"tenant_id": tid, "date": date}).to_list(10000)
        if not rows and teacher_slots:
            att_state = "unavailable"
        else:
            att_state = "ok"
            by_emp = {r["employee_id"]: r for r in rows}
            for tu in sorted(teacher_slots):
                if tu in absences:
                    continue
                u = lk["users"].get(tu)
                if not u or u.get("status") != "active":
                    continue
                emp = await db.employees.find_one({"tenant_id": tid, "user_id": tu})
                if not emp:
                    continue
                att = by_emp.get(str(emp["_id"]))
                if att and att.get("status") in {"absent", "on_leave"}:
                    absences[tu] = {"teacher_user_id": tu, "employee_id": str(emp["_id"]), "state": "confirmed",
                                    "source": "attendance", "reason": f"Attendance marked {att['status']}",
                                    "confirmed_by_user_id": att.get("overridden_by_user_id"), "confirmed_by_name": _uname(lk, att.get("overridden_by_user_id")) or "Attendance record",
                                    "confirmed_at": str(att.get("updated_at") or ""), "confirm_reason": f"Recorded as {att['status']}"}
                elif not att:
                    absences[tu] = {"teacher_user_id": tu, "employee_id": str(emp["_id"]), "state": "needs_confirmation",
                                    "source": "unmarked", "reason": f"No attendance marked by cutoff {cutoff}"}
    for prev in run.get("absences", []):
        if prev.get("decided_manually"):
            absences[prev["teacher_user_id"]] = prev
    for tu, a in absences.items():
        a["name"] = _uname(lk, tu)
        a["periods_today"] = len(teacher_slots.get(tu, []))
    return absences, att_state


async def _plan(db, tid: str, run: dict, actor: dict | None) -> dict:
    """Recompute absences/proposals/uncovered for a run. Keeps manual decisions. Never writes substitutions."""
    cfg = await _get_proxy_config(db, tid)
    tenant = await db.tenants.find_one({"_id": _oid(tid)}) or {}
    date, yid = run["date"], run["academic_year_id"]
    upd: dict = {"timezone": tenant.get("timezone") or "UTC", "issues": []}
    reason = await _non_working_reason(db, tid, yid, date)
    if reason:
        return upd | {"status": "skipped", "skip_reason": reason, "absences": [], "assignments": [], "uncovered": [],
                      "attendance_state": "disabled"}
    wd = _weekday_of(date)
    lk = await _lookups(db, tid, yid)
    slots = sorted(await published_slots(db, tid, yid, wd), key=lambda s: (s["period_no"], s["section_id"]))
    teacher_slots: dict[str, list] = {}
    busy_at: dict[int, set] = {}
    for s in slots:
        if s.get("teacher_user_id"):
            teacher_slots.setdefault(s["teacher_user_id"], []).append(s)
            busy_at.setdefault(s["period_no"], set()).add(s["teacher_user_id"])
    absences, att_state = await _collect_absences(db, tid, run, cfg, tenant, teacher_slots, lk)
    unavailable = {tu for tu, a in absences.items() if a["state"] in {"confirmed", "needs_confirmation"}}
    existing = await db.substitutions.find({"tenant_id": tid, "date": date, "status": {"$in": ACTIVE_SUB}}).to_list(2000)
    by_key = {f"{s['section_id']}:{s['period_no']}": s for s in existing}
    for s in existing:
        busy_at.setdefault(s["period_no"], set()).add(s["substitute_teacher_user_id"])
    load: dict[str, int] = {}
    for s in existing:
        load[s["substitute_teacher_user_id"]] = load.get(s["substitute_teacher_user_id"], 0) + 1
    cap = cfg.get("max_proxy_per_day_per_teacher", 3)
    assignments, uncovered = [], []
    run_id = str(run["_id"])
    for tu in sorted(t for t, a in absences.items() if a["state"] == "confirmed"):
        for sl in teacher_slots.get(tu, []):
            key = f"{sl['section_id']}:{sl['period_no']}"
            base = {"key": key, "section_id": sl["section_id"], "section_name": lk["sections"].get(sl["section_id"]),
                    "class_id": sl["class_id"], "period_no": sl["period_no"], "subject_id": sl.get("subject_id"),
                    "subject_name": lk["subjects"].get(sl.get("subject_id")), "original_teacher_user_id": tu,
                    "original_teacher_name": _uname(lk, tu), "room_id": sl.get("room_id"),
                    "bell_schedule_id": sl["bell_schedule_id"], "timetable_slot_id": str(sl["_id"]) if sl.get("_id") else None}
            ex = by_key.get(key)
            if ex:
                mine = ex.get("proxy_run_id") == run_id and ex["status"] == "approved"
                assignments.append(base | {"substitute_teacher_user_id": ex["substitute_teacher_user_id"],
                                           "substitute_name": _uname(lk, ex["substitute_teacher_user_id"]),
                                           "state": "applied" if mine else "existing", "substitution_id": str(ex["_id"])})
                continue
            dec = run.get("period_decisions", {}).get(key)
            if dec and dec.get("decision") in PERIOD_DECISIONS:
                uncovered.append(base | {"reason": dec.get("original_reason") or "No eligible substitute", "decision": dec["decision"],
                                         "decision_by_name": dec.get("by_name"), "decision_at": dec.get("at"), "decision_note": dec.get("note")})
                continue
            pick, alts = None, []
            ov = run.get("overrides", {}).get(key)
            if ov:
                ot = ov["teacher_user_id"]
                ou = lk["users"].get(ot)
                if ou and ou.get("status") == "active" and ot not in unavailable and ot not in busy_at.get(sl["period_no"], set()) and ot != tu:
                    pick = {"teacher_user_id": ot, "name": _uname(lk, ot), "rank_score": None,
                            "criteria": [{"code": "manual_override", "label": f"Chosen by {ov.get('by_name')}", "delta": 0, "hit": True}]}
                else:
                    upd["issues"].append({"code": "override_invalid", "key": key,
                                          "message": f"{base['section_name']} P{sl['period_no']}: chosen substitute is no longer free — re-ranked"})
            if not pick:
                ranked = await _rank_candidates(db, tid, date, yid, wd, sl, cfg)
                ok = [c for c in ranked if c["teacher_user_id"] not in unavailable
                      and c["teacher_user_id"] not in busy_at.get(sl["period_no"], set())
                      and load.get(c["teacher_user_id"], 0) < cap]
                pick = ok[0] if ok else None
                alts = [{"teacher_user_id": c["teacher_user_id"], "name": c["name"], "rank_score": c["rank_score"]} for c in ok[1:4]]
            if pick:
                busy_at.setdefault(sl["period_no"], set()).add(pick["teacher_user_id"])
                load[pick["teacher_user_id"]] = load.get(pick["teacher_user_id"], 0) + 1
                assignments.append(base | {"substitute_teacher_user_id": pick["teacher_user_id"], "substitute_name": pick["name"],
                                           "rank_score": pick.get("rank_score"), "criteria": pick.get("criteria", []),
                                           "alternatives": alts, "state": "proposed", "overridden": bool(ov and pick.get("rank_score") is None)})
            else:
                uncovered.append(base | {"reason": "No eligible substitute is free at this period", "decision": None})
    needs_conf = [a for a in absences.values() if a["state"] == "needs_confirmation"]
    undecided = [u for u in uncovered if not u.get("decision")]
    if att_state == "unavailable":
        upd["issues"].append({"code": "attendance_unavailable", "message": "No staff attendance has been received for this date yet (may still be syncing). Retry once attendance is in. Not treated as absence."})
    if att_state == "pending_cutoff":
        upd["issues"].append({"code": "pending_cutoff", "message": f"Attendance cutoff {cfg.get('cutoff_time')} has not passed — only approved leave and manually confirmed absences are planned. Retry after the cutoff."})
    if needs_conf:
        upd["issues"].append({"code": "needs_confirmation", "message": f"{len(needs_conf)} teacher(s) have no attendance marked — confirm absent or present"})
    if undecided:
        upd["issues"].append({"code": "uncovered_periods", "message": f"{len(undecided)} period(s) have no eligible substitute — choose what happens"})
    proposed = [a for a in assignments if a["state"] == "proposed"]
    if att_state == "unavailable" or needs_conf or undecided:
        status = "needs_review"
    elif proposed:
        status = "awaiting_approval"
    elif any(u.get("decision") for u in uncovered) and run.get("status") != "applied":
        status = "awaiting_approval"
    elif not assignments and not uncovered:
        status = "no_action"
    else:
        status = "applied"
    return upd | {"status": status, "skip_reason": None, "attendance_state": att_state,
                  "absences": sorted(absences.values(), key=lambda a: (a["state"], a.get("name") or "")),
                  "assignments": assignments, "uncovered": uncovered}


def _content_hash(run: dict) -> str:
    sig = {"s": run["status"], "a": [(a["key"], a.get("substitute_teacher_user_id"), a["state"]) for a in run.get("assignments", [])],
           "u": [(u["key"], u.get("decision")) for u in run.get("uncovered", [])],
           "n": [(a["teacher_user_id"], a["state"]) for a in run.get("absences", [])]}
    return hashlib.sha256(json.dumps(sig, sort_keys=True).encode()).hexdigest()[:16]


async def _notify_review(db, tid: str, run: dict) -> None:
    if run["status"] not in {"needs_review", "awaiting_approval"}:
        return
    title = "Proxy schedule needs review" if run["status"] == "needs_review" else "Proxy schedule awaiting approval"
    msg = f"{run['date']}: {len(run['assignments'])} cover(s), {len(run['uncovered'])} uncovered, " \
          f"{sum(1 for a in run['absences'] if a['state'] == 'needs_confirmation')} absence(s) to confirm"
    h = _content_hash(run)
    for uid in await _approver_ids(db, tid):
        await create_alert(title=title, message=msg, level="warning", tenant_id=tid, resource="proxy_run",
                           resource_id=str(run["_id"]), user_id=uid, dedupe_key=f"proxyrun:{run['_id']}:{h}:{uid}")


async def _claim(db, tid: str, date: str, yid: str, trigger: str) -> dict:
    await db.proxy_runs.update_one({"tenant_id": tid, "date": date},
                                   {"$setOnInsert": ProxyRun(tenant_id=tid, date=date, academic_year_id=yid, trigger=trigger).to_mongo()},
                                   upsert=True)
    stale = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    run = await db.proxy_runs.find_one_and_update(
        {"tenant_id": tid, "date": date, "$or": [{"processing": {"$ne": True}}, {"processing_at": {"$lt": stale}}]},
        {"$set": {"processing": True, "processing_at": _now()}}, return_document=ReturnDocument.AFTER)
    if not run:
        raise HTTPException(status_code=409, detail={"code": "run_in_progress", "message": "This date's proxy run is already being processed"})
    return run


async def plan_run(db, tid: str, date: str, yid: str, trigger: str, actor: dict | None, request: Request | None = None,
                   action: str = "planned", extra_set: dict | None = None) -> dict:
    run = await _claim(db, tid, date, yid, trigger)
    try:
        if extra_set:
            run.update(extra_set)
        planned = await _plan(db, tid, run, actor)
        hist = {"at": _now(), "action": action, "trigger": trigger, "by": (actor or {}).get("id"),
                "by_name": (actor or {}).get("full_name") or ("Scheduler" if trigger == "scheduled" else None),
                "status": planned["status"]}
        await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": (extra_set or {}) | planned | {"updated_at": _now(), "academic_year_id": yid},
                                                             "$inc": {"revision": 1}, "$push": {"history": hist}})
        run = await _reload(db, run["_id"])
        await log_event(action=f"proxy.run.{action}", resource="proxy_run", resource_id=str(run["_id"]), tenant_id=tid,
                        actor=actor, request=request, new_value={"date": date, "status": run["status"], "trigger": trigger,
                                                                 "revision": run["revision"]})
        cfg = await _get_proxy_config(db, tid)
        if run["status"] == "awaiting_approval" and cfg.get("approval_mode") == "auto_apply":
            run = await _apply(db, tid, run, actor, request, mode="auto")
        await _notify_review(db, tid, run)
        return run
    except HTTPException:
        raise
    except Exception as e:
        log.exception("proxy run failed")
        await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "failed", "updated_at": _now()},
                                                             "$push": {"history": {"at": _now(), "action": "failed", "trigger": trigger, "error": str(e)[:300]}}})
        raise HTTPException(status_code=500, detail={"code": "proxy_run_failed", "message": "Proxy run failed — it is safe to retry"})
    finally:
        await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": {"processing": False}})


async def _notify_substitution(db, tid: str, sub: dict, lk: dict, event: str) -> None:
    recipients = [u for u in dict.fromkeys([sub["substitute_teacher_user_id"], sub.get("original_teacher_user_id"),
                                            lk["class_teacher"].get(sub["section_id"])]) if u]
    sec = lk["sections"].get(sub["section_id"], "")
    subj = lk["subjects"].get(sub.get("subject_id")) or "class"
    for uid in recipients:
        if uid == sub["substitute_teacher_user_id"]:
            title, msg = ("Proxy duty assigned" if event == "approved" else "Proxy duty cancelled"), f"{sub['date']} P{sub['period_no']} · {sec} · {subj}"
        else:
            title = "Class covered by proxy" if event == "approved" else "Proxy cover cancelled"
            msg = f"{sub['date']} P{sub['period_no']} · {sec} · {subj} — {_uname(lk, sub['substitute_teacher_user_id'])}"
        await create_alert(title=title, message=msg, level="info", tenant_id=tid, resource="substitution",
                           resource_id=str(sub["_id"]), user_id=uid, dedupe_key=f"sub:{sub['_id']}:{event}:{uid}")
    await emit_event(tenant_id=tid, event_type=f"proxy.assignment.{event}", dedupe_key=f"proxy.assignment.{event}:{sub['_id']}",
                     recipients=recipients, payload={"date": sub["date"], "period_no": sub["period_no"], "section": sec, "subject": subj,
                                                     "substitute": _uname(lk, sub["substitute_teacher_user_id"]),
                                                     "original_teacher": _uname(lk, sub.get("original_teacher_user_id"))})


async def _apply(db, tid: str, run: dict, actor: dict | None, request: Request | None, mode: str) -> dict:
    blockers = []
    if run.get("attendance_state") == "unavailable":
        blockers.append("Attendance data is unavailable")
    if any(a["state"] == "needs_confirmation" for a in run["absences"]):
        blockers.append("Some absences still need confirmation")
    if any(not u.get("decision") for u in run["uncovered"]):
        blockers.append("Some uncovered periods have no decision")
    if run["status"] not in {"awaiting_approval"}:
        blockers.append(f"Run is '{run['status']}', not awaiting approval")
    if blockers:
        raise HTTPException(status_code=409, detail={"code": "run_not_ready", "message": "; ".join(blockers)})
    date = run["date"]; wd = _weekday_of(date)
    pub = await published_slots(db, tid, run["academic_year_id"], wd)
    busy = {(s["period_no"], s["teacher_user_id"]) for s in pub if s.get("teacher_user_id")}
    conflicts = []
    for a in run["assignments"]:
        if a["state"] != "proposed":
            continue
        st = a["substitute_teacher_user_id"]
        if (a["period_no"], st) in busy:
            conflicts.append(f"{a['section_name']} P{a['period_no']}: substitute now has a class")
        other = await db.substitutions.find_one({"tenant_id": tid, "date": date, "status": {"$in": ACTIVE_SUB},
                                                 "$or": [{"section_id": a["section_id"], "period_no": a["period_no"]},
                                                         {"substitute_teacher_user_id": st, "period_no": a["period_no"]}]})
        if other:
            conflicts.append(f"{a['section_name']} P{a['period_no']}: conflicts with another substitution")
    if conflicts:
        await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "needs_review", "issues": run["issues"] + [
            {"code": "apply_conflict", "message": c} for c in conflicts]}, "$push": {"history": {"at": _now(), "action": "apply_blocked",
                                                                                                 "by": (actor or {}).get("id"), "status": "needs_review"}}})
        if mode == "manual":
            raise HTTPException(status_code=409, detail={"code": "apply_conflict", "message": "Schedule changed since planning — retry the run",
                                                         "conflicts": conflicts})
        return await _reload(db, run["_id"])
    lk = await _lookups(db, tid, run["academic_year_id"])
    now = _now(); rid = str(run["_id"])
    approver = (actor or {}).get("id")
    for a in run["assignments"]:
        if a["state"] != "proposed":
            continue
        st = a["substitute_teacher_user_id"]
        emp = await db.employees.find_one({"tenant_id": tid, "user_id": st})
        run_key = f"{rid}:{a['key']}:{st}"
        doc = Substitution(tenant_id=tid, date=date, academic_year_id=run["academic_year_id"], weekday=wd, period_no=a["period_no"],
                           bell_schedule_id=a["bell_schedule_id"], timetable_slot_id=a.get("timetable_slot_id"), class_id=a["class_id"],
                           section_id=a["section_id"], subject_id=a.get("subject_id"), original_teacher_user_id=a["original_teacher_user_id"],
                           substitute_teacher_user_id=st, substitute_employee_id=str(emp["_id"]) if emp else None, status="approved",
                           source="attendance", rank_score=a.get("rank_score"), criteria_used=a.get("criteria", []),
                           requested_by_user_id=approver, approved_by_user_id=approver, approved_at=now,
                           decision_reason="Auto-applied by school policy" if mode == "auto" else "Approved daily proxy schedule",
                           proxy_run_id=rid, run_key=run_key).to_mongo()
        res = await db.substitutions.update_one({"tenant_id": tid, "run_key": run_key}, {"$setOnInsert": doc}, upsert=True)
        sub = await db.substitutions.find_one({"tenant_id": tid, "run_key": run_key})
        a["state"], a["substitution_id"] = "applied", str(sub["_id"])
        if res.upserted_id:
            await log_event(action="proxy.substitution.create", resource="substitution", resource_id=str(sub["_id"]), tenant_id=tid,
                            actor=actor, request=request, new_value={"date": date, "substitute": st, "status": "approved", "proxy_run_id": rid})
            await _notify_substitution(db, tid, sub, lk, "approved")
    for u in run["uncovered"]:
        ct = lk["class_teacher"].get(u["section_id"])
        await emit_event(tenant_id=tid, event_type="proxy.period.uncovered", dedupe_key=f"proxy.period.uncovered:{rid}:{u['key']}:{u['decision']}",
                         recipients=[ct] if ct else [], payload={"date": date, "period_no": u["period_no"], "section": u["section_name"],
                                                                 "decision": u["decision"], "note": u.get("decision_note")})
        if ct:
            await create_alert(title="Period without substitute", message=f"{date} P{u['period_no']} · {u['section_name']}: {u['decision'].replace('_', ' ')}",
                               level="warning", tenant_id=tid, resource="proxy_run", resource_id=rid, user_id=ct,
                               dedupe_key=f"uncov:{rid}:{u['key']}:{u['decision']}:{ct}")
    await emit_event(tenant_id=tid, event_type="proxy.schedule.applied", dedupe_key=f"proxy.schedule.applied:{rid}:{_content_hash(run)}",
                     payload={"date": date, "covers": len(run["assignments"]), "uncovered": len(run["uncovered"]), "mode": mode})
    await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": {
        "status": "applied", "assignments": run["assignments"], "applied_at": now, "applied_by_user_id": approver, "apply_mode": mode},
        "$push": {"history": {"at": now, "action": "applied", "mode": mode, "by": approver,
                              "by_name": (actor or {}).get("full_name") or "School policy (auto-apply)", "status": "applied"}}})
    await log_event(action="proxy.run.apply", resource="proxy_run", resource_id=rid, tenant_id=tid, actor=actor, request=request,
                    new_value={"date": date, "mode": mode, "covers": sum(1 for a in run["assignments"] if a["state"] == "applied")})
    return await _reload(db, run["_id"])


# ---------------- endpoints ----------------
class RunIn(BaseModel):
    date: str
    academic_year_id: str | None = None


async def _get_run(db, tid: str, rid: str) -> dict:
    found = await db.proxy_runs.find_one({"_id": _oid(rid), "tenant_id": tid})
    if not found: raise HTTPException(status_code=404, detail="Proxy run not found")
    return dict(found)


async def _year_for(db, tid: str, date: str, yid: str | None) -> str:
    y = await _resolve_year(db, tid, date, yid)
    if not y: raise HTTPException(status_code=400, detail="No academic year covers this date")
    return str(y["_id"])


@router.post("/proxy/runs")
async def run_now(payload: RunIn, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    _weekday_of(payload.date)
    yid = await _year_for(db, tid, payload.date, payload.academic_year_id)
    return _out(await plan_run(db, tid, payload.date, yid, "manual", user, request))


@router.get("/proxy/runs")
async def list_runs(limit: int = 30, user: dict = Depends(require_permission(P_PROXY_VIEW))):
    docs = await get_db().proxy_runs.find({"tenant_id": user["tenant_id"]}).sort("date", -1).to_list(min(limit, 100))
    return [_out(d) for d in docs]


@router.get("/proxy/runs/by-date")
async def run_by_date(date: str, user: dict = Depends(require_permission(P_PROXY_VIEW))):
    doc = await get_db().proxy_runs.find_one({"tenant_id": user["tenant_id"], "date": date})
    return _out(doc) if doc else None


@router.get("/proxy/runs/{rid}")
async def get_run(rid: str, user: dict = Depends(require_permission(P_PROXY_VIEW))):
    return _out(await _get_run(get_db(), user["tenant_id"], rid))


@router.post("/proxy/runs/{rid}/retry")
async def retry_run(rid: str, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    return _out(await plan_run(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"), user, request, action="retried"))


class ConfirmIn(BaseModel):
    decision: str = Field(pattern="^(absent|present)$")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/proxy/runs/{rid}/absences/{tu}/confirm")
async def confirm_absence(rid: str, tu: str, payload: ConfirmIn, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    if not any(a["teacher_user_id"] == tu for a in run["absences"]):
        raise HTTPException(status_code=404, detail="Teacher is not listed in this run")
    now = _now()
    absences = [a | ({"state": "confirmed" if payload.decision == "absent" else "dismissed", "decided_manually": True,
                      "confirmed_by_user_id": user.get("id"), "confirmed_by_name": user.get("full_name"),
                      "confirmed_at": now, "confirm_reason": payload.reason} if a["teacher_user_id"] == tu else {})
                for a in run["absences"]]
    await log_event(action="proxy.absence.confirm", resource="proxy_run", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    metadata={"teacher_user_id": tu, "decision": payload.decision, "reason": payload.reason, "date": run["date"]})
    if payload.decision == "present":
        lk = await _lookups(db, tid, run["academic_year_id"])
        for sub in await db.substitutions.find({"tenant_id": tid, "proxy_run_id": rid, "original_teacher_user_id": tu,
                                                "status": "approved"}).to_list(100):
            await db.substitutions.update_one({"_id": sub["_id"]}, {"$set": {"status": "cancelled", "cancelled_at": now,
                                                                             "decision_reason": f"Absence corrected: {payload.reason}"}})
            await log_event(action="proxy.substitution.cancel", resource="substitution", resource_id=str(sub["_id"]), tenant_id=tid,
                            actor=user, request=request, new_value={"reason": "absence_corrected"})
            await _notify_substitution(db, tid, sub, lk, "cancelled")
    return _out(await plan_run(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"), user, request,
                               action="absence_confirmed", extra_set={"absences": absences}))


class ManualAbsenceIn(BaseModel):
    teacher_user_id: str
    reason: str = Field(min_length=3, max_length=500)


@router.post("/proxy/runs/{rid}/absences")
async def add_absence(rid: str, payload: ManualAbsenceIn, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    t = await db.users.find_one({"_id": _oid(payload.teacher_user_id), "tenant_id": tid, "role": {"$in": ["teacher", "class_teacher"]}})
    if not t: raise HTTPException(status_code=400, detail="teacher_user_id must reference a teacher in this school")
    entry = {"teacher_user_id": payload.teacher_user_id, "state": "confirmed", "source": "manual", "reason": payload.reason,
             "decided_manually": True, "confirmed_by_user_id": user.get("id"), "confirmed_by_name": user.get("full_name"),
             "confirmed_at": _now(), "confirm_reason": payload.reason}
    absences = [a for a in run["absences"] if a["teacher_user_id"] != payload.teacher_user_id] + [entry]
    await log_event(action="proxy.absence.confirm", resource="proxy_run", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    metadata={"teacher_user_id": payload.teacher_user_id, "decision": "absent", "reason": payload.reason, "manual": True})
    return _out(await plan_run(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"), user, request,
                               action="absence_added", extra_set={"absences": absences}))


class OverrideIn(BaseModel):
    substitute_teacher_user_id: str
    note: str | None = None


@router.post("/proxy/runs/{rid}/assignments/{key}/override")
async def override_assignment(rid: str, key: str, payload: OverrideIn, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    if not any(x["key"] == key and x["state"] == "proposed" for x in run["assignments"]) and not any(u["key"] == key for u in run["uncovered"]):
        raise HTTPException(status_code=404, detail="No pending period with this key in the run")
    t = await db.users.find_one({"_id": _oid(payload.substitute_teacher_user_id), "tenant_id": tid, "role": {"$in": ["teacher", "class_teacher"]}})
    if not t: raise HTTPException(status_code=400, detail="substitute must be a teacher in this school")
    st = payload.substitute_teacher_user_id
    row = next((x for x in run["assignments"] + run["uncovered"] if x["key"] == key), None)
    period = row["period_no"]
    pub = await published_slots(db, tid, run["academic_year_id"], _weekday_of(run["date"]))
    other_sub = await db.substitutions.find_one({"tenant_id": tid, "date": run["date"], "status": {"$in": ACTIVE_SUB},
                                                 "substitute_teacher_user_id": st, "period_no": period})
    in_plan = any(a["substitute_teacher_user_id"] == st and a["period_no"] == period and a["key"] != key for a in run["assignments"])
    absent = any(a["teacher_user_id"] == st and a["state"] in {"confirmed", "needs_confirmation"} for a in run["absences"])
    if (t.get("status") != "active" or st == row["original_teacher_user_id"] or absent or other_sub or in_plan
            or any(s.get("teacher_user_id") == st and s["period_no"] == period for s in pub)):
        raise HTTPException(status_code=409, detail={"code": "substitute_unavailable", "message": "That teacher is not free at this period"})
    ov = dict(run.get("overrides", {})); ov[key] = {"teacher_user_id": payload.substitute_teacher_user_id, "by": user.get("id"),
                                                    "by_name": user.get("full_name"), "at": _now(), "note": payload.note}
    dec = {k: v for k, v in run.get("period_decisions", {}).items() if k != key}
    out = await plan_run(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"), user, request,
                         action="override", extra_set={"overrides": ov, "period_decisions": dec})
    if any(i.get("code") == "override_invalid" and i.get("key") == key for i in out.get("issues", [])):
        raise HTTPException(status_code=409, detail={"code": "substitute_unavailable", "message": "That teacher is not free at this period"})
    return _out(out)


class DecideIn(BaseModel):
    decision: str = Field(pattern="^(free_period|merge|cancel)$")
    note: str | None = Field(default=None, max_length=500)


@router.post("/proxy/runs/{rid}/uncovered/{key}/decide")
async def decide_uncovered(rid: str, key: str, payload: DecideIn, request: Request, user: dict = Depends(require_permission(P_PROXY_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    unc = next((u for u in run["uncovered"] if u["key"] == key), None)
    if not unc: raise HTTPException(status_code=404, detail="No uncovered period with this key")
    dec = dict(run.get("period_decisions", {})); dec[key] = {"decision": payload.decision, "note": payload.note, "by": user.get("id"),
                                                             "by_name": user.get("full_name"), "at": _now(), "original_reason": unc.get("reason")}
    await log_event(action="proxy.uncovered.decide", resource="proxy_run", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    new_value={"key": key, "decision": payload.decision, "note": payload.note})
    return _out(await plan_run(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"), user, request,
                               action="period_decided", extra_set={"period_decisions": dec}))


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


@router.post("/proxy/runs/{rid}/approve")
async def approve_run(rid: str, payload: NoteIn, request: Request, user: dict = Depends(require_permission(P_PROXY_APPROVE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    if run["status"] == "applied":
        return _out(run)
    claimed = await _claim(db, tid, run["date"], run["academic_year_id"], run.get("trigger", "manual"))
    try:
        return _out(await _apply(db, tid, claimed, user, request, mode="manual"))
    finally:
        await db.proxy_runs.update_one({"_id": claimed["_id"]}, {"$set": {"processing": False}})


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


@router.post("/proxy/runs/{rid}/reject")
async def reject_run(rid: str, payload: RejectIn, request: Request, user: dict = Depends(require_permission(P_PROXY_APPROVE))):
    db = get_db(); tid = user["tenant_id"]
    run = await _get_run(db, tid, rid)
    if run["status"] not in {"awaiting_approval", "needs_review"}:
        raise HTTPException(status_code=409, detail={"code": "invalid_state", "message": f"Cannot reject a run that is '{run['status']}'"})
    await db.proxy_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "rejected", "updated_at": _now()},
                                                         "$push": {"history": {"at": _now(), "action": "rejected", "by": user.get("id"),
                                                                               "by_name": user.get("full_name"), "note": payload.reason,
                                                                               "status": "rejected"}}})
    await log_event(action="proxy.run.reject", resource="proxy_run", resource_id=rid, tenant_id=tid, actor=user, request=request,
                    new_value={"reason": payload.reason})
    return _out(await db.proxy_runs.find_one({"_id": run["_id"]}))


@router.get("/timetable/daily")
async def daily_schedule(date: str, academic_year_id: str, section_id: str | None = None, teacher_user_id: str | None = None,
                         mine: bool = False, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    db = get_db(); tid = user["tenant_id"]; yid = academic_year_id
    wd = _weekday_of(date)
    if mine:
        teacher_user_id = user.get("id")
    reason = await _non_working_reason(db, tid, yid, date)
    lk = await _lookups(db, tid, yid)
    ver = await current_version(db, tid, yid)
    slots = await published_slots(db, tid, yid, wd)
    subs = await db.substitutions.find({"tenant_id": tid, "date": date, "status": "approved"}).to_list(2000)
    run = await db.proxy_runs.find_one({"tenant_id": tid, "date": date})
    decisions = {u["key"]: u for u in (run or {}).get("uncovered", []) if run and run["status"] == "applied" and u.get("decision")}
    sub_by = {(s["section_id"], s["period_no"]): s for s in subs}
    slot_by = {(s["section_id"], s["period_no"]): s for s in slots}
    bells = {str(b["_id"]): b for b in await db.bell_schedules.find({"tenant_id": tid, "academic_year_id": yid}).to_list(100)}

    def times(bid: str, p: int) -> dict:
        bp = next((x for x in (bells.get(bid) or {}).get("periods", []) if x.get("period_no") == p), {})
        return {"start_time": bp.get("start_time"), "end_time": bp.get("end_time"), "period_label": bp.get("label")}

    def row(s: dict, kind: str) -> dict:
        sub = sub_by.get((s["section_id"], s["period_no"]))
        dec = decisions.get(f"{s['section_id']}:{s['period_no']}")
        room = s.get("room_id") or (slot_by.get((s["section_id"], s["period_no"])) or {}).get("room_id")
        return {"kind": kind, "section_id": s["section_id"], "section_name": lk["sections"].get(s["section_id"]),
                "period_no": s["period_no"], **times(s["bell_schedule_id"], s["period_no"]),
                "subject_name": lk["subjects"].get(s.get("subject_id")) or s.get("label"),
                "teacher_user_id": s.get("teacher_user_id"), "teacher_name": _uname(lk, s.get("teacher_user_id")),
                "room": lk["rooms"].get(room),
                "substitute_user_id": sub["substitute_teacher_user_id"] if sub else None,
                "substitute_name": _uname(lk, sub["substitute_teacher_user_id"]) if sub else None,
                "substitution_id": str(sub["_id"]) if sub else None,
                "period_decision": dec["decision"] if dec else None}
    rows = []
    for s in slots:
        if section_id and s["section_id"] != section_id:
            continue
        if teacher_user_id and s.get("teacher_user_id") != teacher_user_id:
            continue
        rows.append(row(s, "lesson"))
    if teacher_user_id:
        for sub in subs:
            if sub["substitute_teacher_user_id"] == teacher_user_id:
                r = row({"section_id": sub["section_id"], "period_no": sub["period_no"], "bell_schedule_id": sub["bell_schedule_id"],
                         "subject_id": sub.get("subject_id"), "teacher_user_id": sub.get("original_teacher_user_id")}, "proxy_duty")
                rows.append(r)
    rows.sort(key=lambda r: (r["period_no"], r["section_name"] or ""))
    pol = await _get_working_policy(db, tid, yid)
    return {"date": date, "weekday": wd, "non_working_reason": reason, "version_no": ver["version_no"] if ver else None,
            "half_day_last_period": hd.cutoffs(pol).get(wd), "half_day_not_configured": wd in hd.missing(pol),
            "half_day_last_label": hd.period_name([p for b in bells.values() for p in b.get("periods", [])], hd.cutoffs(pol)[wd]) if wd in hd.cutoffs(pol) else None,
            "source": "published_version" if ver else "live_timetable",
            "run": {"id": str(run["_id"]), "status": run["status"], "applied_at": run.get("applied_at")} if run else None,
            "rows": rows}


@router.get("/my-alerts")
async def my_alerts(unread_only: bool = False, user: dict = Depends(get_current_user)):
    q = {"tenant_id": user.get("tenant_id"), "user_id": user.get("id")}
    if unread_only: q["acknowledged"] = False
    docs = await get_db().alerts.find(q).sort("created_at", -1).to_list(50)
    unread = await get_db().alerts.count_documents({**q, "acknowledged": False})
    return {"unread": unread, "items": [_out(d) for d in docs]}


@router.post("/my-alerts/{aid}/ack")
async def ack_alert(aid: str, user: dict = Depends(get_current_user)):
    res = await get_db().alerts.update_one({"_id": _oid(aid), "tenant_id": user.get("tenant_id"), "user_id": user.get("id")},
                                           {"$set": {"acknowledged": True}})
    if not res.matched_count: raise HTTPException(status_code=404, detail="Alert not found")
    return {"ok": True}


@router.get("/outbox-events")
async def outbox_events(event_type: str | None = None, user: dict = Depends(require_permission(P_PROXY_CONFIG))):
    q = {"tenant_id": user["tenant_id"]}
    if event_type: q["event_type"] = event_type
    return [_out(d) for d in await get_db().outbox_events.find(q).sort("created_at", -1).to_list(200)]


# ---------------- cron ----------------
async def run_scheduled_proxy(delivery_id: str) -> None:
    db = get_db()
    done = []
    for cfg in await db.proxy_configs.find({"auto_run_enabled": True}).to_list(5000):
        tid = cfg["tenant_id"]
        try:
            tenant = await db.tenants.find_one({"_id": _oid(tid)})
            if not tenant or tenant.get("status") not in {"active", "trial"}:
                continue
            local = datetime.now(_zone(tenant.get("timezone")))
            date, hhmm = local.date().isoformat(), local.strftime("%H:%M")
            if hhmm < max(cfg.get("auto_run_time") or "09:45", cfg.get("cutoff_time") or "09:30"):
                continue
            if await db.proxy_runs.find_one({"tenant_id": tid, "date": date}):
                continue
            y = await _resolve_year(db, tid, date, None)
            if not y:
                continue
            run = await plan_run(db, tid, date, str(y["_id"]), "scheduled", None)
            done.append({"tenant_id": tid, "date": date, "status": run["status"]})
        except Exception:
            log.exception("scheduled proxy run failed for tenant %s", tid)
            done.append({"tenant_id": tid, "error": True})
    await db.cron_deliveries.update_one({"_id": delivery_id}, {"$set": {"finished_at": _now(), "results": done}})


@cron_router.post("/proxy-tick", status_code=202)
async def proxy_tick(request: Request, background: BackgroundTasks):
    # Cron endpoints must ack 2xx immediately; enqueue/background the actual work.
    secret = os.environ.get("WEBHOOK_CRON_SECRET") or ""
    auth = request.headers.get("authorization") or ""
    token = auth[7:] if auth.startswith("Bearer ") else ""
    if not secret or not token or not hmac.compare_digest(token.encode(), secret.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        body = await request.json()
    except Exception:
        body = None
    if body is not None and not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid body")
    delivery = request.headers.get("x-webhook-id") or (body or {}).get("run_id")
    if not delivery:
        raise HTTPException(status_code=400, detail="Missing run id")
    try:
        await get_db().cron_deliveries.insert_one({"_id": delivery, "schedule_id": (body or {}).get("schedule_id"), "received_at": _now()})
    except DuplicateKeyError:
        return {"accepted": True, "duplicate": True}
    background.add_task(run_scheduled_proxy, delivery)
    return {"accepted": True, "duplicate": False}
