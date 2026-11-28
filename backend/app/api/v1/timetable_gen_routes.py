"""Whole-school timetable generation, school-wide versions and exports.

  GET/PUT /school/timetable/generator/settings
  POST    /school/timetable/generator/runs            (solve -> preview run)
  GET     /school/timetable/generator/runs            + /{id}
  POST    /school/timetable/generator/runs/{id}/apply (write as draft; partial needs explicit consent)
  POST    /school/timetable/school/validate
  POST    /school/timetable/school/publish            (immutable whole-school version)
  GET     /school/timetable/versions                  + /{id}
  POST    /school/timetable/versions/{id}/restore     (copy snapshot back to draft)
  GET     /school/timetable/export                    (csv | xlsx | pdf)
"""
import asyncio
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.api.v1.timetable_routes import (
    _assert_year_editable, _get_working_policy, _get_year, _now, _oid, _out, _resolve_bell, _validate_section,
)
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_TIMETABLE_MANAGE, P_TIMETABLE_PUBLISH, P_TIMETABLE_VIEW
from app.models.academic import WEEKDAYS
from app.models.timetable import GenerationRun, GeneratorSettings, TimetableSectionMeta, TimetableSlot, TimetableVersion
from app.services import half_day as hd
from app.services import timetable_export as tx
from app.services.audit_service import log_event
from app.services.alert_service import create_alert
from app.services.outbox import emit_event
from app.services.timetable_solver import assign_rooms, diagnose, problem_hash, solve

router = APIRouter(prefix="/school/timetable", tags=["timetable-generator"])
SLOT_FIELDS = ["academic_year_id", "class_id", "section_id", "bell_schedule_id", "weekday", "period_no",
               "subject_id", "teacher_user_id", "teacher_employee_id", "room_id", "label", "notes"]


# ---------------- settings ----------------
class _YearLock:
    """Per tenant/year write lock so applies/restores/publishes never interleave."""
    def __init__(self, db, tid: str, yid: str):
        self.db, self.key = db, f"{tid}:{yid}"

    async def __aenter__(self):
        stale = (datetime.now(timezone.utc).timestamp() - 120)
        await self.db.timetable_locks.delete_one({"_id": self.key, "at": {"$lt": stale}})
        try:
            await self.db.timetable_locks.insert_one({"_id": self.key, "at": datetime.now(timezone.utc).timestamp()})
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail={"code": "timetable_busy", "message": "Another timetable change is in progress — try again in a moment"})

    async def __aexit__(self, *exc):
        await self.db.timetable_locks.delete_one({"_id": self.key})


async def _settings(db, tid: str, yid: str) -> dict:
    doc = await db.timetable_generator_settings.find_one({"tenant_id": tid, "academic_year_id": yid})
    return doc or GeneratorSettings(tenant_id=tid, academic_year_id=yid).model_dump(exclude={"id"})


class SubjectRule(BaseModel):
    subject_id: str
    max_per_day: int | None = Field(default=None, ge=1, le=8)
    room_type: str | None = None


class TeacherRule(BaseModel):
    teacher_user_id: str
    max_per_day: int | None = Field(default=None, ge=1, le=12)
    unavailable: list[str] = Field(default_factory=list)


class SettingsIn(BaseModel):
    academic_year_id: str
    default_subject_max_per_day: int = Field(default=2, ge=1, le=8)
    default_teacher_max_per_day: int = Field(default=6, ge=1, le=12)
    subject_rules: list[SubjectRule] = Field(default_factory=list)
    teacher_rules: list[TeacherRule] = Field(default_factory=list)


@router.get("/generator/settings")
async def get_settings(academic_year_id: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    db = get_db(); tid = user["tenant_id"]
    await _get_year(db, tid, academic_year_id)
    s = await _settings(db, tid, academic_year_id)
    return _out(s) if "_id" in s else s


@router.put("/generator/settings")
async def put_settings(payload: SettingsIn, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    await _assert_year_editable(db, tid, payload.academic_year_id)
    for r in payload.teacher_rules:
        for c in r.unavailable:
            day, _, p = c.partition("-")
            if day not in WEEKDAYS or not p.isdigit():
                raise HTTPException(status_code=400, detail=f"Invalid unavailable cell '{c}' (use e.g. mon-3)")
    body = payload.model_dump()
    body["updated_at"] = _now()
    await db.timetable_generator_settings.update_one(
        {"tenant_id": tid, "academic_year_id": payload.academic_year_id},
        {"$set": body, "$setOnInsert": {"tenant_id": tid, "created_at": _now()}}, upsert=True)
    await log_event(action="timetable.generator.settings", resource="timetable_generator_settings", tenant_id=tid,
                    actor=user, request=request, new_value={"subject_rules": len(payload.subject_rules),
                                                            "teacher_rules": len(payload.teacher_rules)})
    return _out(await db.timetable_generator_settings.find_one({"tenant_id": tid, "academic_year_id": payload.academic_year_id}))


# ---------------- problem building ----------------
async def _build_problem(db, tid: str, yid: str, mode: str, section_ids: list[str]) -> tuple[dict, dict]:
    """Return (canonical problem for the solver, context for labelling/apply)."""
    pol = await _get_working_policy(db, tid, yid)
    days = [d for d in WEEKDAYS if d in pol.get("working_days", []) and d not in pol.get("weekly_off", [])]
    cut, half_missing = hd.cutoffs(pol), hd.missing(pol)
    st = await _settings(db, tid, yid)
    classes = {str(c["_id"]): c for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(1000)}
    sections = sorted(await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000),
                      key=lambda s: (classes.get(s["class_id"], {}).get("order", 0), classes.get(s["class_id"], {}).get("name", ""), s.get("name", ""), str(s["_id"])))
    metas = {m["section_id"]: m for m in await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)}
    slots = await db.timetable_slots.find({"tenant_id": tid, "academic_year_id": yid}).to_list(20000)
    subjects = {str(s["_id"]): s for s in await db.subjects.find({"tenant_id": tid}).to_list(5000)}
    rooms = sorted(await db.rooms.find({"tenant_id": tid}).to_list(5000), key=lambda r: (r.get("code") or "", str(r["_id"])))
    room_type = {str(r["_id"]): r.get("room_type") or "classroom" for r in rooms}
    users = {str(u["_id"]): u for u in await db.users.find({"tenant_id": tid, "role": {"$in": ["teacher", "class_teacher"]}}).to_list(5000)}
    emps = {e.get("user_id"): e for e in await db.employees.find({"tenant_id": tid, "user_id": {"$ne": None}}).to_list(5000)}

    wanted = set(section_ids)
    scope, skipped, ctx_sections, bells = [], [], {}, {}
    for s in sections:
        sid = str(s["_id"])
        name = f"{classes.get(s['class_id'], {}).get('name', '?')} - {s.get('name')}"
        ctx_sections[sid] = {"name": name, "class_id": s["class_id"], "room_id": s.get("room_id")}
        if wanted and sid not in wanted:
            continue
        meta = metas.get(sid)
        if meta and meta.get("locked"):
            skipped.append({"code": "section_locked", "section_id": sid, "message": f"{name}: locked — kept as is"})
            continue
        bell = await _resolve_bell(db, tid, yid, meta, None)
        if not bell:
            skipped.append({"code": "no_bell_schedule", "section_id": sid, "message": f"{name}: no bell schedule"})
            continue
        bells[sid] = bell
        scope.append(sid)

    scope_set = set(scope)
    teacher_busy: dict[str, set] = {}
    teacher_fixed: dict[str, dict] = {}
    room_busy: dict[str, set] = {}
    fixed_by_section: dict[str, set] = {}
    fixed_count: dict[str, int] = {}
    for sl in slots:
        keep = sl["section_id"] not in scope_set or mode == "fill"
        if not keep:
            continue
        c = f"{sl['weekday']}-{sl['period_no']}"
        if sl.get("teacher_user_id"):
            teacher_busy.setdefault(sl["teacher_user_id"], set()).add(c)
            td = teacher_fixed.setdefault(sl["teacher_user_id"], {})
            td[sl["weekday"]] = td.get(sl["weekday"], 0) + 1
        if sl.get("room_id"):
            room_busy.setdefault(c, set()).add(sl["room_id"])
        if sl["section_id"] in scope_set:
            fixed_by_section.setdefault(sl["section_id"], set()).add((sl["weekday"], sl["period_no"]))
            k = f"{sl['section_id']}:{sl.get('subject_id')}:{sl.get('teacher_user_id')}"
            fixed_count[k] = fixed_count.get(k, 0) + 1

    p_sections, half_notes, available = [], [], 0
    for sid in scope:
        teaching = sorted(int(p["period_no"]) for p in bells[sid].get("periods") or []
                          if isinstance(p.get("period_no"), int) and not p.get("is_break"))
        free = []
        for d in days:
            if d in half_missing:
                half_notes.append({"code": "half_day_not_configured", "level": "error", "section_id": sid, "day": d,
                                   "message": f"{ctx_sections[sid]['name']}: {hd.missing_message([d])}"})
                continue
            open_p = [p for p in teaching if not hd.closed(cut, d, p)]
            if len(open_p) < len(teaching):
                gone = [p for p in teaching if p not in open_p]
                half_notes.append({"code": "half_day_cutoff", "level": "info", "section_id": sid, "day": d, "last_period": cut[d],
                                   "unavailable_periods": gone,
                                   "message": f"{ctx_sections[sid]['name']}: {hd.DAY_NAMES[d]} is a half-day — lessons end after {hd.period_name(bells[sid].get('periods'), cut[d])}; "
                                              f"{', '.join(hd.period_name(bells[sid].get('periods'), g).split(' (')[0] for g in gone)} unavailable"})
            available += len(open_p)
            free += [[d, p] for p in open_p if (d, p) not in fixed_by_section.get(sid, set())]
        p_sections.append({"id": sid, "name": ctx_sections[sid]["name"], "free_cells": free})

    subj_rules = {r["subject_id"]: r for r in st.get("subject_rules", [])}
    t_rules = {}
    for r in st.get("teacher_rules", []):
        t_rules[r["teacher_user_id"]] = {k: v for k, v in {"max_per_day": r.get("max_per_day"),
                                                            "unavailable": sorted(r.get("unavailable") or [])}.items() if v}
    diagnostics = list(skipped) + half_notes
    demands: dict[str, dict] = {}
    assigns = sorted(await db.teacher_assignments.find({"tenant_id": tid, "academic_year_id": yid}).to_list(10000),
                     key=lambda a: str(a["_id"]))
    for a in assigns:
        if not a.get("subject_id") or not a.get("weekly_periods") or not a.get("teacher_user_id"):
            continue
        targets = [a["section_id"]] if a.get("section_id") else [sid for sid in scope if ctx_sections[sid]["class_id"] == a["class_id"]]
        tu = a["teacher_user_id"]
        u, emp = users.get(tu), emps.get(tu)
        subj = subjects.get(a["subject_id"], {})
        for sid in targets:
            if sid not in scope_set:
                continue
            label = f"{ctx_sections[sid]['name']} · {subj.get('name', 'Subject')} · {(u or {}).get('full_name', 'Teacher')}"
            if not u or u.get("status") != "active" or (emp and emp.get("status") in {"resigned", "terminated", "retired", "suspended"}):
                diagnostics.append({"code": "teacher_inactive", "section_id": sid, "teacher_user_id": tu,
                                    "message": f"{label}: teacher is inactive — assignment skipped"})
                continue
            key = f"{sid}:{a['subject_id']}:{tu}"
            need = int(a["weekly_periods"]) - (fixed_count.get(key, 0) if mode == "fill" else 0)
            if key in demands:
                demands[key]["periods"] += max(0, need)
                continue
            if need <= 0:
                continue
            rule = subj_rules.get(a["subject_id"], {})
            demands[key] = {"key": key, "section_id": sid, "class_id": ctx_sections[sid]["class_id"],
                            "subject_id": a["subject_id"], "teacher_user_id": tu, "periods": need,
                            "max_per_day": rule.get("max_per_day") or st.get("default_subject_max_per_day", 2),
                            "room_type": rule.get("room_type") or None, "label": label}
            t_rules.setdefault(tu, {})["name"] = u.get("full_name")
    for sid in scope:
        if not any(d["section_id"] == sid for d in demands.values()) and not fixed_by_section.get(sid):
            diagnostics.append({"code": "section_no_demands", "section_id": sid,
                                "message": f"{ctx_sections[sid]['name']}: no Teacher Assignments with weekly periods — nothing to schedule"})

    rooms_by_type: dict[str, list[str]] = {}
    for r in rooms:
        rooms_by_type.setdefault(room_type[str(r["_id"])], []).append(str(r["_id"]))
    room_busy_count: dict[str, dict] = {}
    for c, rs in room_busy.items():
        for rid in rs:
            rt = room_type.get(rid, "classroom")
            room_busy_count.setdefault(rt, {})[c] = room_busy_count.setdefault(rt, {}).get(c, 0) + 1

    problem = {
        "seed": 42, "days": days, "sections": p_sections,
        "demands": sorted(demands.values(), key=lambda d: d["key"]),
        "teacher_rules": {k: t_rules[k] for k in sorted(t_rules)},
        "teacher_busy": {k: sorted(v) for k, v in sorted(teacher_busy.items())},
        "teacher_fixed_per_day": {k: dict(sorted(v.items())) for k, v in sorted(teacher_fixed.items())},
        "room_capacity": {k: len(v) for k, v in sorted(rooms_by_type.items())},
        "room_busy_count": room_busy_count,
        "default_teacher_max_per_day": st.get("default_teacher_max_per_day", 6),
        "half_day_cutoffs": {d: cut[d] for d in sorted(cut)}, "half_day_missing": half_missing,
        "mode": mode,
    }
    ctx = {"sections": ctx_sections, "bells": bells, "scope": scope, "diagnostics": diagnostics, "available_periods": available,
           "rooms_by_type": rooms_by_type, "room_busy": {c: sorted(v) for c, v in room_busy.items()},
           "subjects": subjects, "users": users}
    return problem, ctx


def _require_half_day_setup(problem: dict, ctx: dict) -> None:
    if problem["half_day_missing"]:
        raise HTTPException(status_code=409, detail={
            "code": "half_day_setup_required", "days": problem["half_day_missing"],
            "message": hd.missing_message(problem["half_day_missing"]) + " Generation is blocked until this is set.",
            "diagnostics": [d for d in ctx["diagnostics"] if d["code"] == "half_day_not_configured"]})


class GenerateIn(BaseModel):
    academic_year_id: str
    mode: str = Field(default="replace", pattern="^(replace|fill)$")
    section_ids: list[str] = Field(default_factory=list)


@router.post("/generator/runs", status_code=201)
async def generate(payload: GenerateIn, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    await _assert_year_editable(db, tid, payload.academic_year_id)
    problem, ctx = await _build_problem(db, tid, payload.academic_year_id, payload.mode, payload.section_ids)
    _require_half_day_setup(problem, ctx)
    h = problem_hash(problem)
    t0 = time.monotonic()
    static = diagnose(problem) if problem["demands"] else []
    result = await asyncio.to_thread(solve, problem) if problem["demands"] else {"placements": [], "shortfalls": {}, "solver_status": "NO_DEMANDS", "objective": None}
    assign_rooms(result["placements"], ctx["rooms_by_type"], ctx["room_busy"], {s: ctx["sections"][s]["room_id"] for s in ctx["scope"]})
    deficiencies = []
    for d in problem["demands"]:
        miss = result["shortfalls"].get(d["key"], 0)
        if not miss:
            continue
        reasons = [x["message"] for x in static if x.get("demand_key") == d["key"] or x.get("section_id") == d["section_id"]
                   or x.get("teacher_user_id") == d["teacher_user_id"]]
        if not reasons:
            reasons = ["Remaining free periods clash with this teacher's other classes, daily limits or room availability"]
        deficiencies.append({"demand_key": d["key"], "section_id": d["section_id"], "section_name": ctx["sections"][d["section_id"]]["name"],
                             "subject_id": d["subject_id"], "subject_name": ctx["subjects"].get(d["subject_id"], {}).get("name"),
                             "teacher_user_id": d["teacher_user_id"], "teacher_name": ctx["users"].get(d["teacher_user_id"], {}).get("full_name"),
                             "required": d["periods"], "placed": d["periods"] - miss, "missing": miss, "reasons": reasons})
    if not problem["demands"]:
        status = "no_demands"
    else:
        status = "partial" if deficiencies else "complete"
    required = sum(d["periods"] for d in problem["demands"])
    run = GenerationRun(
        tenant_id=tid, academic_year_id=payload.academic_year_id, mode=payload.mode, section_ids=ctx["scope"],
        status=status, input_hash=h, placements=result["placements"], deficiencies=deficiencies,
        diagnostics=ctx["diagnostics"] + static,
        stats={"sections": len(ctx["scope"]), "demands": len(problem["demands"]), "required_periods": required,
               "placed_periods": len(result["placements"]), "solver_status": result["solver_status"],
               "available_periods": ctx["available_periods"], "half_day_cutoffs": problem["half_day_cutoffs"],
               "objective": result["objective"], "seconds": round(time.monotonic() - t0, 2)},
        created_by_user_id=user.get("id"),
    ).to_mongo()
    res = await db.timetable_generation_runs.insert_one(run); run["_id"] = res.inserted_id
    await log_event(action="timetable.generator.run", resource="timetable_generation_run", resource_id=str(res.inserted_id),
                    tenant_id=tid, actor=user, request=request,
                    new_value={"status": status, "mode": payload.mode, "placed": len(result["placements"]), "required": required})
    return _out(run)


@router.get("/generator/runs")
async def list_runs(academic_year_id: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    docs = await get_db().timetable_generation_runs.find(
        {"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id},
        {"placements": 0}).sort("created_at", -1).to_list(30)
    return [_out(d) for d in docs]


@router.get("/generator/runs/{rid}")
async def get_run(rid: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    doc = await get_db().timetable_generation_runs.find_one({"_id": _oid(rid), "tenant_id": user["tenant_id"]})
    if not doc: raise HTTPException(status_code=404, detail="Generation run not found")
    return _out(doc)


class ApplyIn(BaseModel):
    accept_partial: bool = False


@router.post("/generator/runs/{rid}/apply")
async def apply_run(rid: str, payload: ApplyIn, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    run = await db.timetable_generation_runs.find_one({"_id": _oid(rid), "tenant_id": tid})
    if not run: raise HTTPException(status_code=404, detail="Generation run not found")
    if run.get("applied_at"):
        return {"applied": True, "already_applied": True, "run": _out(run)}
    if run["status"] == "no_demands":
        raise HTTPException(status_code=409, detail={"code": "nothing_to_apply", "message": "This run has no lessons to apply"})
    if run["status"] == "partial" and not payload.accept_partial:
        raise HTTPException(status_code=409, detail={"code": "partial_requires_consent",
                            "message": f"{len(run['deficiencies'])} lesson group(s) could not be fully placed. Confirm to save as a partial draft.",
                            "deficiencies": run["deficiencies"]})
    await _assert_year_editable(db, tid, run["academic_year_id"])
    async with _YearLock(db, tid, run["academic_year_id"]):
        return await _apply_locked(db, tid, rid, run, request, user)


async def _apply_locked(db, tid: str, rid: str, run: dict, request: Request, user: dict) -> dict:
    if await db.timetable_generation_runs.find_one({"_id": run["_id"], "applied_at": {"$ne": None}}):
        return {"applied": True, "already_applied": True, "run": _out(run)}
    problem, ctx = await _build_problem(db, tid, run["academic_year_id"], run["mode"], run["section_ids"])
    _require_half_day_setup(problem, ctx)
    if problem_hash(problem) != run["input_hash"] or ctx["scope"] != run["section_ids"]:
        raise HTTPException(status_code=409, detail={"code": "stale_run",
                            "message": "Timetable data changed since this run was generated. Generate again."})
    now = _now(); yid = run["academic_year_id"]
    emps = {e["user_id"]: str(e["_id"]) for e in await db.employees.find({"tenant_id": tid, "user_id": {"$ne": None}}).to_list(5000)}
    by_section: dict[str, list] = {}
    for p in run["placements"]:
        by_section.setdefault(p["section_id"], []).append(p)
    partial_sections = {d["section_id"] for d in run["deficiencies"]}
    for sid in run["section_ids"]:
        bell_id = str(ctx["bells"][sid]["_id"])
        if run["mode"] == "replace":
            await db.timetable_slots.delete_many({"tenant_id": tid, "academic_year_id": yid, "section_id": sid})
        docs = [TimetableSlot(tenant_id=tid, academic_year_id=yid, class_id=p["class_id"], section_id=sid,
                              bell_schedule_id=bell_id, weekday=p["weekday"], period_no=p["period_no"],
                              subject_id=p["subject_id"], teacher_user_id=p["teacher_user_id"],
                              teacher_employee_id=emps.get(p["teacher_user_id"]), room_id=p.get("room_id"),
                              notes="generated").to_mongo() for p in by_section.get(sid, [])]
        if docs:
            await db.timetable_slots.insert_many(docs)
        meta = await db.timetable_section_meta.find_one({"tenant_id": tid, "academic_year_id": yid, "section_id": sid})
        if not meta:
            await db.timetable_section_meta.insert_one(TimetableSectionMeta(
                tenant_id=tid, academic_year_id=yid, class_id=ctx["sections"][sid]["class_id"], section_id=sid,
                bell_schedule_id=bell_id).to_mongo())
        await db.timetable_section_meta.update_one({"tenant_id": tid, "academic_year_id": yid, "section_id": sid}, {"$set": {
            "status": "draft", "has_unpublished_changes": True, "last_validation_ok": None, "updated_at": now,
            "generated_from_run_id": rid, "partial_draft": sid in partial_sections}})
    await db.timetable_generation_runs.update_one({"_id": run["_id"]}, {"$set": {
        "applied_at": now, "applied_by_user_id": user.get("id"), "applied_as_partial": run["status"] == "partial"}})
    await log_event(action="timetable.generator.apply", resource="timetable_generation_run", resource_id=rid, tenant_id=tid,
                    actor=user, request=request, new_value={"sections": len(run["section_ids"]), "partial": run["status"] == "partial",
                                                            "placements": len(run["placements"])})
    return {"applied": True, "already_applied": False, "run": _out(await db.timetable_generation_runs.find_one({"_id": run["_id"]}))}


# ---------------- whole-school validate / publish / versions ----------------
async def _validate_school(db, tid: str, yid: str) -> dict:
    sections = await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)
    classes = {str(c["_id"]): c.get("name") for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(1000)}
    metas = {m["section_id"]: m for m in await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)}
    with_slots = set(await db.timetable_slots.distinct("section_id", {"tenant_id": tid, "academic_year_id": yid}))
    results, blocking, empty = [], 0, []
    for s in sorted(sections, key=lambda s: (classes.get(s["class_id"]) or "", s.get("name") or "")):
        sid = str(s["_id"]); name = f"{classes.get(s['class_id'], '?')} - {s.get('name')}"
        if sid not in with_slots:
            empty.append({"section_id": sid, "section_name": name})
            continue
        r = await _validate_section(db, tid, yid, sid)
        errors = list(r["errors"])
        meta = metas.get(sid) or {}
        if meta.get("partial_draft") and any(w["code"] == "weekly_periods_mismatch" for w in r["warnings"]):
            errors.append({"level": "error", "code": "partial_unresolved",
                           "message": "Generated as a partial draft — some required periods are still missing"})
        if meta.get("unassigned_cells"):
            filled = {f"{x['weekday']}-{x['period_no']}" for x in await db.timetable_slots.find(
                {"tenant_id": tid, "academic_year_id": yid, "section_id": sid}, {"weekday": 1, "period_no": 1}).to_list(500)}
            gaps = [c for c in meta["unassigned_cells"] if c not in filled]
            if gaps:
                errors.append({"level": "error", "code": "unassigned_gaps",
                               "message": f"{len(gaps)} period(s) marked UNASSIGNED ({', '.join(gaps[:6])}) — fill them or mark them FREE"})
        blocking += len(errors)
        results.append({"section_id": sid, "section_name": name, "ok": not errors, "errors": errors,
                        "warnings": r["warnings"], "slot_count": r["slot_count"], "locked": bool(meta.get("locked"))})
    return {"ok": blocking == 0 and bool(results), "sections": results, "empty_sections": empty,
            "error_count": blocking, "warning_count": sum(len(x["warnings"]) for x in results)}


class SchoolPublishIn(BaseModel):
    academic_year_id: str
    notes: str | None = None


@router.post("/school/validate")
async def validate_school(payload: SchoolPublishIn, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    db = get_db(); tid = user["tenant_id"]
    await _get_year(db, tid, payload.academic_year_id)
    return await _validate_school(db, tid, payload.academic_year_id)


@router.post("/school/publish")
async def publish_school(payload: SchoolPublishIn, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_PUBLISH))):
    db = get_db(); tid = user["tenant_id"]; yid = payload.academic_year_id
    await _assert_year_editable(db, tid, yid)
    async with _YearLock(db, tid, yid):
        return await _publish_locked(db, tid, yid, payload, request, user)


async def _publish_locked(db, tid: str, yid: str, payload: SchoolPublishIn, request: Request, user: dict) -> dict:
    v = await _validate_school(db, tid, yid)
    if not v["ok"]:
        raise HTTPException(status_code=409, detail={"code": "validation_failed",
                            "message": f"{v['error_count']} error(s) must be fixed before publishing the whole school" if v["sections"] else "No section has a timetable yet",
                            "validation": v})
    section_ids = [s["section_id"] for s in v["sections"]]
    slots = await db.timetable_slots.find({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": section_ids}}).to_list(50000)
    snap = [{k: s.get(k) for k in SLOT_FIELDS} for s in sorted(slots, key=lambda s: (s["section_id"], s["weekday"], s["period_no"]))]
    last = await db.timetable_versions.find_one({"tenant_id": tid, "academic_year_id": yid}, sort=[("version_no", -1)])
    prev = await current_version(db, tid, yid)
    metas = {m["section_id"]: m for m in await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": section_ids}}).to_list(2000)}
    now = _now()
    doc = TimetableVersion(tenant_id=tid, academic_year_id=yid, version_no=(last["version_no"] + 1) if last else 1,
                           slots=snap, section_ids=section_ids, published_by_user_id=user.get("id"),
                           free_cells={sid: m.get("free_cells") for sid, m in metas.items() if m.get("free_cells")},
                           unassigned_cells={sid: m.get("unassigned_cells") for sid, m in metas.items() if m.get("unassigned_cells")},
                           published_at=now, notes=payload.notes).to_mongo()
    try:
        res = await db.timetable_versions.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail={"code": "publish_in_progress", "message": "Another publish just happened. Refresh and retry."})
    await db.timetable_versions.update_many({"tenant_id": tid, "academic_year_id": yid, "_id": {"$ne": res.inserted_id}},
                                            {"$set": {"is_current": False, "status": "superseded"}})
    await db.timetable_section_meta.update_many({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": section_ids}}, {"$set": {
        "status": "published", "published_at": now, "published_by_user_id": user.get("id"), "has_unpublished_changes": False,
        "last_validated_at": now, "last_validation_ok": True, "version": doc["version_no"], "partial_draft": False, "updated_at": now}})
    await log_event(action="timetable.school.publish", resource="timetable_version", resource_id=str(res.inserted_id), tenant_id=tid,
                    actor=user, request=request, new_value={"version_no": doc["version_no"], "sections": len(section_ids), "slots": len(snap)})
    await emit_event(tenant_id=tid, event_type="timetable.published", dedupe_key=f"timetable.published:{res.inserted_id}",
                     payload={"academic_year_id": yid, "version_no": doc["version_no"], "sections": len(section_ids)})
    notices = await _notify_publish(db, tid, yid, str(res.inserted_id), doc["version_no"], snap, (prev or {}).get("slots"))
    await log_event(action="timetable.publish.notify", resource="timetable_version", resource_id=str(res.inserted_id), tenant_id=tid,
                    actor=user, request=request, metadata=notices)
    return {"version": _out({k: v for k, v in (await db.timetable_versions.find_one({"_id": res.inserted_id})).items() if k != "slots"}),
            "validation": v, "notifications": notices}


EXTERNAL_CHANNELS = ("sms", "whatsapp", "email")


async def _notify_publish(db, tid: str, yid: str, vid: str, vno: int, new: list[dict], old: list[dict] | None) -> dict:
    """In-app alerts to teachers/class teachers whose periods changed; outbox records for later external delivery."""
    key = lambda s: (s["section_id"], s["weekday"], int(s["period_no"]))
    val = lambda s: (s.get("subject_id"), s.get("teacher_user_id"), s.get("room_id"), s.get("label"))
    nm, om = {key(s): s for s in new}, {key(s): s for s in (old or [])}
    changed = [k for k in set(nm) | set(om) if old is None or k not in nm or k not in om or val(nm[k]) != val(om[k])]
    secs = {str(s["_id"]): s for s in await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)}
    cts = {a["section_id"]: a["teacher_user_id"] for a in await db.teacher_assignments.find(
        {"tenant_id": tid, "academic_year_id": yid, "is_class_teacher": True, "section_id": {"$ne": None}}).to_list(2000)}
    per_user: dict[str, dict] = {}
    for k in changed:
        for s in (nm.get(k), om.get(k)):
            if s and s.get("teacher_user_id"):
                per_user.setdefault(s["teacher_user_id"], {"own": set(), "class": set()})["own"].add(k)
        ct = (secs.get(k[0]) or {}).get("class_teacher_user_id") or cts.get(k[0])
        if ct:
            per_user.setdefault(ct, {"own": set(), "class": set()})["class"].add(k[0])
    active = {str(u["_id"]) for u in await db.users.find({"tenant_id": tid, "status": "active", "_id": {"$in": [_oid(u) for u in per_user if len(u) == 24]}}, {"_id": 1}).to_list(5000)}
    alerts = 0
    for uid, info in sorted(per_user.items()):
        if uid not in active:
            continue
        parts = []
        if info["own"]:
            parts.append(f"{len(info['own'])} of your periods changed")
        if info["class"]:
            names = ", ".join(sorted(secs[s].get("name", "") for s in info["class"] if s in secs))
            parts.append(f"your class ({names}) timetable changed")
        msg = f"Timetable version {vno} is published: " + "; ".join(parts) + ". Open Timetable → Daily schedule."
        if await create_alert(title=f"Timetable v{vno} published", message=msg, level="info", tenant_id=tid, resource="timetable_version",
                              resource_id=vid, user_id=uid, dedupe_key=f"ttpub:{vid}:{uid}"):
            alerts += 1
        await emit_event(tenant_id=tid, event_type="timetable.published.notice", dedupe_key=f"ttpub:{vid}:{uid}", recipients=[uid],
                         payload={"version_no": vno, "message": msg, "own_changes": len(info["own"]), "class_sections": sorted(info["class"])},
                         channels=["in_app", *EXTERNAL_CHANNELS],
                         delivery={"in_app": "delivered", **{c: "not_configured" for c in EXTERNAL_CHANNELS}})
    return {"changed_cells": len(changed), "recipients": len([u for u in per_user if u in active]), "in_app_alerts": alerts,
            "external": {c: "not_configured" for c in EXTERNAL_CHANNELS},
            "note": "SMS, WhatsApp and email are not connected yet — these messages are recorded as pending, not sent."}


@router.get("/versions")
async def list_versions(academic_year_id: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    docs = await get_db().timetable_versions.find({"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id},
                                                 {"slots": 0}).sort("version_no", -1).to_list(200)
    return [_out(d) for d in docs]


@router.get("/versions/{vid}")
async def get_version(vid: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    doc = await get_db().timetable_versions.find_one({"_id": _oid(vid), "tenant_id": user["tenant_id"]})
    if not doc: raise HTTPException(status_code=404, detail="Version not found")
    return _out(doc)


@router.post("/versions/{vid}/restore")
async def restore_version(vid: str, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_PUBLISH))):
    db = get_db(); tid = user["tenant_id"]
    ver = await db.timetable_versions.find_one({"_id": _oid(vid), "tenant_id": tid})
    if not ver: raise HTTPException(status_code=404, detail="Version not found")
    yid = ver["academic_year_id"]
    await _assert_year_editable(db, tid, yid)
    locked = await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": ver["section_ids"]},
                                                   "locked": True}).to_list(500)
    if locked:
        raise HTTPException(status_code=409, detail={"code": "timetable_locked", "message": f"Unlock {len(locked)} section(s) before restoring"})
    async with _YearLock(db, tid, yid):
        await db.timetable_slots.delete_many({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": ver["section_ids"]}})
        if ver["slots"]:
            await db.timetable_slots.insert_many([TimetableSlot(tenant_id=tid, **s).to_mongo() for s in ver["slots"]])
    await db.timetable_section_meta.update_many({"tenant_id": tid, "academic_year_id": yid, "section_id": {"$in": ver["section_ids"]}}, {"$set": {
        "status": "draft", "has_unpublished_changes": True, "last_validation_ok": None, "partial_draft": False,
        "restored_from_version_id": vid, "updated_at": _now()}})
    for sid in ver["section_ids"]:
        await db.timetable_section_meta.update_one({"tenant_id": tid, "academic_year_id": yid, "section_id": sid}, {"$set": {
            "free_cells": (ver.get("free_cells") or {}).get(sid, []), "unassigned_cells": (ver.get("unassigned_cells") or {}).get(sid, [])}})
    await log_event(action="timetable.version.restore", resource="timetable_version", resource_id=vid, tenant_id=tid,
                    actor=user, request=request, new_value={"version_no": ver["version_no"], "slots": len(ver["slots"])})
    return {"restored": True, "version_no": ver["version_no"], "sections": len(ver["section_ids"]), "slots": len(ver["slots"])}


async def current_version(db, tid: str, yid: str) -> dict | None:
    return await db.timetable_versions.find_one({"tenant_id": tid, "academic_year_id": yid, "is_current": True}, sort=[("version_no", -1)])


async def published_slots(db, tid: str, yid: str, weekday: str | None = None) -> list[dict]:
    """Slots of the active published whole-school version (legacy fallback: live slots)."""
    ver = await current_version(db, tid, yid)
    pol = await _get_working_policy(db, tid, yid)
    if ver:
        return hd.keep_open([s for s in ver["slots"] if weekday is None or s["weekday"] == weekday], pol)
    q = {"tenant_id": tid, "academic_year_id": yid}
    if weekday: q["weekday"] = weekday
    return hd.keep_open(await db.timetable_slots.find(q).to_list(20000), pol)


# ---------------- exports ----------------
@router.get("/export")
async def export_timetable(academic_year_id: str, format: str = "pdf", source: str = "current", view: str = "section",
                           section_id: str | None = None, teacher_user_id: str | None = None,
                           user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    if format not in {"csv", "xlsx", "pdf"} or view not in {"section", "teacher"}:
        raise HTTPException(status_code=400, detail="format must be csv|xlsx|pdf and view section|teacher")
    db = get_db(); tid = user["tenant_id"]; yid = academic_year_id
    year = await _get_year(db, tid, yid)
    tenant = await db.tenants.find_one({"_id": _oid(tid)}) or {}
    if source == "draft":
        slots = await db.timetable_slots.find({"tenant_id": tid, "academic_year_id": yid}).to_list(50000)
        version_label, status = "working copy", "draft"
    else:
        ver = await current_version(db, tid, yid) if source == "current" else await db.timetable_versions.find_one({"_id": _oid(source), "tenant_id": tid})
        if not ver:
            raise HTTPException(status_code=404, detail="No published version found — export the draft instead")
        slots, version_label = ver["slots"], str(ver["version_no"])
        status = "published" if ver.get("is_current") else "superseded"
    if section_id: slots = [s for s in slots if s["section_id"] == section_id]
    if teacher_user_id: slots = [s for s in slots if s.get("teacher_user_id") == teacher_user_id]
    tz = tenant.get("timezone") or "UTC"
    try:
        gen_at = datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M ") + tz
    except Exception:
        gen_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta = {"school": tenant.get("name", "School"), "academic_year": year.get("name"), "version": version_label,
            "status": status, "generated_at": gen_at}
    classes = {str(c["_id"]): c for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(1000)}
    secs = {str(s["_id"]): f"{classes.get(s['class_id'], {}).get('name', '?')} - {s.get('name')}"
            for s in await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)}
    subj = {str(s["_id"]): s.get("name") for s in await db.subjects.find({"tenant_id": tid}).to_list(5000)}
    rooms = {str(r["_id"]): r.get("code") or r.get("name") for r in await db.rooms.find({"tenant_id": tid}).to_list(5000)}
    teachers = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"tenant_id": tid, "role": {"$in": ["teacher", "class_teacher"]}}).to_list(5000)}
    bell_ids = {s["bell_schedule_id"] for s in slots}
    bells = {str(b["_id"]): b for b in await db.bell_schedules.find({"tenant_id": tid, "_id": {"$in": [_oid(b) for b in bell_ids]}}).to_list(100)}
    pol = await _get_working_policy(db, tid, yid)
    days = [d for d in WEEKDAYS if d in pol.get("working_days", [])]
    cut, half_missing = hd.cutoffs(pol), hd.missing(pol)
    plabel = {p.get("period_no"): p.get("label") for b in bells.values() for p in b.get("periods", [])}
    lab = lambda d: plabel.get(cut[d]) or f"P{cut[d]}"
    day_titles = {d: f"{tx.DAY_LABELS[d]} (half day, ends after {lab(d)})" for d in cut} | {d: f"{tx.DAY_LABELS[d]} (half day — cutoff NOT SET)" for d in half_missing}
    if day_titles:
        meta["half_day_note"] = "Half-days: " + "; ".join(
            [f"{tx.DAY_LABELS[d]} — lessons end after {lab(d)} (period {cut[d]})" for d in cut] + [f"{tx.DAY_LABELS[d]} — cutoff not configured" for d in half_missing])

    def period_info(bid: str, pno: int) -> dict:
        return next((p for p in (bells.get(bid) or {}).get("periods", []) if p.get("period_no") == pno), {})

    rows = []
    for s in sorted(slots, key=lambda s: (secs.get(s["section_id"], ""), WEEKDAYS.index(s["weekday"]) if s["weekday"] in WEEKDAYS else 9, s["period_no"])):
        pi = period_info(s["bell_schedule_id"], s["period_no"])
        rows.append({"section": secs.get(s["section_id"], s["section_id"]), "weekday": s["weekday"], "period_no": s["period_no"],
                     "start_time": pi.get("start_time", ""), "end_time": pi.get("end_time", ""),
                     "subject": subj.get(s.get("subject_id"), ""), "teacher": teachers.get(s.get("teacher_user_id"), ""),
                     "room": rooms.get(s.get("room_id"), ""), "label": s.get("label") or "",
                     "_section_id": s["section_id"], "_teacher": s.get("teacher_user_id"), "_bell": s["bell_schedule_id"]})
    grids = []
    group_key = "_section_id" if view == "section" else "_teacher"
    groups: dict[str, list] = {}
    for r in rows:
        if r[group_key]:
            groups.setdefault(r[group_key], []).append(r)
    for gid, rs in sorted(groups.items(), key=lambda kv: (secs.get(kv[0]) if view == "section" else teachers.get(kv[0])) or ""):
        bell = bells.get(rs[0]["_bell"]) or {}
        periods = []
        for p in sorted(bell.get("periods", []), key=lambda p: p.get("period_no") or 0):
            t = f"{p.get('start_time', '')}-{p.get('end_time', '')}".strip("-")
            periods.append({"period_no": p.get("period_no"), "is_break": p.get("is_break"),
                            "header": f"{p.get('label') or 'P' + str(p.get('period_no'))}\n{t}"})
        cells, closed = {}, set()
        for r in rs:
            third = r["room"] if view == "section" else r["section"]
            second = r["teacher"] if view == "section" else r["room"]
            txt = "\n".join(x for x in [r["subject"] or r["label"], second, third] if x)
            if hd.closed(cut, r["weekday"], r["period_no"]):
                txt = "!! AFTER HALF-DAY CUTOFF\n" + txt
            cells[(r["weekday"], r["period_no"])] = txt
        for d in cut:
            for p in periods:
                if not p.get("is_break") and isinstance(p.get("period_no"), int) and hd.closed(cut, d, p["period_no"]):
                    closed.add((d, p["period_no"]))
                    cells.setdefault((d, p["period_no"]), "Closed (half day)")
        title = (secs.get(gid) if view == "section" else teachers.get(gid)) or gid
        grids.append({"title": f"{'Section' if view == 'section' else 'Teacher'}: {title}", "days": days, "periods": periods, "cells": cells,
                      "closed": closed, "day_titles": day_titles})
    fname = f"timetable-{tenant.get('slug', 'school')}-{year.get('name', '')}-{status}-v{version_label.replace(' ', '')}-{view}".replace("/", "-")
    if format == "csv":
        return Response(tx.build_csv(meta, rows), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{fname}.csv"'})
    if format == "xlsx":
        return Response(tx.build_xlsx(meta, grids, rows), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{fname}.xlsx"'})
    return Response(tx.build_pdf(meta, grids), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}.pdf"'})
