"""Whole-school, day-wise Excel review round-trip + day-wise PDF.

  GET  /school/timetable/review-workbook            (xlsx; source=draft|current|<version_id>)
  GET  /school/timetable/day-pdf                    (day-wise matrix PDF, teacher colours)
  POST /school/timetable/review-workbook/upload     (validate + preview; never writes the timetable)
  GET  /school/timetable/review-workbook/imports    + /{id}
  POST /school/timetable/review-workbook/imports/{id}/apply   (explicit confirm -> DRAFT only)
"""
import hashlib
import json
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from pymongo import ReturnDocument

from app.api.v1.timetable_gen_routes import _YearLock, _settings
from app.api.v1.timetable_routes import _assert_year_editable, _get_working_policy, _get_year, _now, _oid, _out, _resolve_bell
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_TIMETABLE_MANAGE, P_TIMETABLE_VIEW
from app.models.academic import WEEKDAYS
from app.models.timetable import TimetableImport, TimetableSectionMeta, TimetableSlot
from app.services import half_day as hd
from app.services import timetable_workbook as twb
from app.services.audit_service import log_event
from app.services.timetable_export import build_day_pdf

router = APIRouter(prefix="/school/timetable", tags=["timetable-review"])
INACTIVE_EMP = {"resigned", "terminated", "retired", "suspended"}


def _secret() -> str:
    return hashlib.sha256(("tt-review:" + os.environ["JWT_SECRET"]).encode()).hexdigest()


def _err(status: int, code: str, message: str, **extra):
    raise HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


# ---------------- shared context ----------------
async def school_ctx(db, tid: str, yid: str) -> dict:
    tenant = await db.tenants.find_one({"_id": _oid(tid)}) or {}
    year = await _get_year(db, tid, yid)
    pol = await _get_working_policy(db, tid, yid)
    days = [d for d in WEEKDAYS if d in pol.get("working_days", []) and d not in pol.get("weekly_off", [])]
    classes = {str(c["_id"]): c for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(1000)}
    secs = sorted(await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000),
                  key=lambda s: (classes.get(s["class_id"], {}).get("order", 0), classes.get(s["class_id"], {}).get("name", ""), s.get("name", ""), str(s["_id"])))
    metas = {m["section_id"]: m for m in await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)}
    sections = []
    for s in secs:
        sid = str(s["_id"])
        bell = await _resolve_bell(db, tid, yid, metas.get(sid), None)
        periods = {int(p["period_no"]): p for p in (bell or {}).get("periods", []) if isinstance(p.get("period_no"), int)}
        sections.append({"id": sid, "class_id": s["class_id"], "name": f"{classes.get(s['class_id'], {}).get('name', '?')} - {s.get('name')}",
                         "room_id": s.get("room_id"), "class_teacher_user_id": s.get("class_teacher_user_id"),
                         "bell_id": str(bell["_id"]) if bell else None, "periods": periods, "locked": bool((metas.get(sid) or {}).get("locked"))})
    users = {str(u["_id"]): u for u in await db.users.find({"tenant_id": tid}, {"password_hash": 0}).to_list(10000)}
    emps = {e["user_id"]: e for e in await db.employees.find({"tenant_id": tid, "user_id": {"$ne": None}}).to_list(5000)}
    return {
        "tenant": tenant, "year": year, "days": days, "sections": sections, "sec": {s["id"]: s for s in sections}, "metas": metas,
        "users": users, "emps": emps, "cutoffs": hd.cutoffs(pol), "half_missing": hd.missing(pol),
        "subjects": {str(s["_id"]): s for s in await db.subjects.find({"tenant_id": tid}).to_list(5000)},
        "rooms": {str(r["_id"]): r for r in await db.rooms.find({"tenant_id": tid}).to_list(5000)},
        "assigns": sorted(await db.teacher_assignments.find({"tenant_id": tid, "academic_year_id": yid}).to_list(10000), key=lambda a: str(a["_id"])),
        "settings": await _settings(db, tid, yid),
    }


async def draft_state(db, tid: str, yid: str) -> tuple[list, dict, dict]:
    slots = await db.timetable_slots.find({"tenant_id": tid, "academic_year_id": yid}).to_list(50000)
    metas = await db.timetable_section_meta.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000)
    return slots, {m["section_id"]: m.get("free_cells") or [] for m in metas}, {m["section_id"]: m.get("unassigned_cells") or [] for m in metas}


def _period_rows(ctx: dict) -> list[dict]:
    allp: dict[int, dict] = {}
    for s in ctx["sections"]:
        for pno, p in s["periods"].items():
            allp.setdefault(pno, p)
    return [{"period_no": pno, "label": p.get("label") or f"P{pno}",
             "time": f"{p.get('start_time', '')}-{p.get('end_time', '')}".strip("-")} for pno, p in sorted(allp.items())]


def _teachers(ctx: dict) -> list[dict]:
    ts = sorted((u for u in ctx["users"].values() if u.get("role") in ("teacher", "class_teacher")),
                key=lambda u: ((u.get("full_name") or "").lower(), str(u["_id"])))
    cols = twb.teacher_colours([str(u["_id"]) for u in ts])
    return [{"id": str(u["_id"]), "name": u.get("full_name") or u.get("email"), "tcode": f"T{i + 1:02d}", "colour": cols[str(u["_id"])]}
            for i, u in enumerate(ts)]


def _options(ctx: dict, base_slots: list[dict], teachers: list[dict]) -> dict:
    tmap = {t["id"]: t for t in teachers}
    rules = {r["subject_id"]: r for r in ctx["settings"].get("subject_rules", [])}
    rooms_by_type: dict[str, list] = {}
    for rid, r in sorted(ctx["rooms"].items(), key=lambda kv: (kv[1].get("code") or "", kv[0])):
        rooms_by_type.setdefault(r.get("room_type") or "classroom", []).append(rid)
    out, n = {}, 0
    for s in ctx["sections"]:
        combos: list[tuple] = []
        for a in ctx["assigns"]:
            if not a.get("subject_id") or not a.get("teacher_user_id"):
                continue
            if a.get("section_id") not in (None, s["id"]) or a["class_id"] != s["class_id"]:
                continue
            rt = (rules.get(a["subject_id"]) or {}).get("room_type")
            rooms = rooms_by_type.get(rt, []) if rt else [s["room_id"]]
            for rid in rooms or [None]:
                combos.append((a["subject_id"], a["teacher_user_id"], rid, None))
        for sl in sorted(base_slots, key=lambda x: (x["weekday"], x["period_no"])):
            if sl["section_id"] == s["id"]:
                combos.append((sl.get("subject_id"), sl.get("teacher_user_id"), sl.get("room_id"), sl.get("label")))
        opts, seen = [], set()
        for c in combos:
            if c in seen:
                continue
            seen.add(c); n += 1
            subj = ctx["subjects"].get(c[0] or "", {})
            t = tmap.get(c[1] or "")
            room = ctx["rooms"].get(c[2] or "", {})
            opts.append({"code": f"L{n}", "subject_id": c[0], "teacher_user_id": c[1], "room_id": c[2], "label": c[3],
                         "subject": subj.get("name") or c[3] or "Lesson", "teacher": t["name"] if t else "No teacher",
                         "tcode": t["tcode"] if t else "T--", "room": room.get("code") or room.get("name")})
        out[s["id"]] = opts
    return out


def _key(sl: dict) -> tuple:
    return (sl.get("subject_id"), sl.get("teacher_user_id"), sl.get("room_id"), sl.get("label"))


async def _base(db, tid: str, yid: str, source: str) -> dict:
    if source == "draft":
        slots, free, un = await draft_state(db, tid, yid)
        partial = await db.timetable_section_meta.count_documents({"tenant_id": tid, "academic_year_id": yid, "partial_draft": True})
        return {"kind": "draft", "version_id": "", "version_no": "", "label": "Working draft (unpublished)",
                "status": "partial draft" if partial else "draft", "slots": slots, "free": free, "unassigned": un}
    ver = (await db.timetable_versions.find_one({"tenant_id": tid, "academic_year_id": yid, "is_current": True}, sort=[("version_no", -1)])
           if source == "current" else await db.timetable_versions.find_one({"_id": _oid(source), "tenant_id": tid, "academic_year_id": yid}))
    if not ver:
        _err(404, "version_not_found", "No published version found — export the working draft instead")
    return {"kind": "version", "version_id": str(ver["_id"]), "version_no": str(ver["version_no"]), "label": f"Version {ver['version_no']}",
            "status": "published" if ver.get("is_current") else "superseded", "slots": ver["slots"],
            "free": ver.get("free_cells") or {}, "unassigned": ver.get("unassigned_cells") or {}}


def _stamp(ctx: dict) -> str:
    tz = ctx["tenant"].get("timezone") or "UTC"
    try:
        return datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M ") + tz
    except Exception:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------- export ----------------
@router.get("/review-workbook")
async def export_review_workbook(academic_year_id: str, request: Request, source: str = "draft",
                                 user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]; yid = academic_year_id
    ctx = await school_ctx(db, tid, yid)
    base = await _base(db, tid, yid, source)
    teachers = _teachers(ctx)
    options = _options(ctx, base["slots"], teachers)
    by_key = {(sid, _key(o)): o for sid, opts in options.items() for o in opts}
    cells = {(s["section_id"], s["weekday"], int(s["period_no"])): by_key.get((s["section_id"], _key(s))) for s in base["slots"]}
    meta = {"tenant_id": tid, "school_slug": ctx["tenant"].get("slug", ""), "academic_year_id": yid,
            "base_kind": base["kind"], "base_version_id": base["version_id"], "base_version_no": base["version_no"],
            "base_fingerprint": twb.fingerprint(base["slots"], base["free"], base["unassigned"]),
            "half_day_cutoffs": _half_sig(ctx["cutoffs"], ctx["half_missing"]),
            "exported_at_utc": datetime.now(timezone.utc).isoformat(), "exported_by_user_id": user.get("id") or ""}
    data = twb.build({
        "school": ctx["tenant"].get("name", "School"), "academic_year": ctx["year"].get("name"), "version_label": base["label"],
        "status": base["status"], "exported_at": _stamp(ctx), "exported_by": user.get("full_name") or user.get("email"),
        "meta": meta, "days": ctx["days"], "periods": _period_rows(ctx), "sections": ctx["sections"], "cells": cells,
        "free": {k: set(v) for k, v in base["free"].items()}, "unassigned": {k: set(v) for k, v in base["unassigned"].items()},
        "options": options, "teachers": teachers, "cutoffs": ctx["cutoffs"], "half_missing": ctx["half_missing"]}, _secret())
    await log_event(action="timetable.review.export", resource="timetable", resource_id=yid, tenant_id=tid, actor=user, request=request,
                    metadata={"base_kind": base["kind"], "base_version_no": base["version_no"], "fingerprint": meta["base_fingerprint"]})
    fname = f"timetable-review-{ctx['tenant'].get('slug', 'school')}-{ctx['year'].get('name', '')}-{base['kind']}{base['version_no']}.xlsx".replace("/", "-")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/day-pdf")
async def export_day_pdf(academic_year_id: str, source: str = "current", user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    db = get_db(); tid = user["tenant_id"]; yid = academic_year_id
    ctx = await school_ctx(db, tid, yid)
    base = await _base(db, tid, yid, source)
    teachers = _teachers(ctx); colours = {t["id"]: t["colour"] for t in teachers}; tname = {t["id"]: t["name"] for t in teachers}
    cells: dict = {"_un": {(sid, c.split("-")[0], int(c.split("-")[1])) for sid, cs in base["unassigned"].items() for c in cs}}
    for s in base["slots"]:
        subj = ctx["subjects"].get(s.get("subject_id") or "", {}).get("name") or s.get("label") or ""
        room = ctx["rooms"].get(s.get("room_id") or "", {})
        cells[(s["section_id"], s["weekday"], int(s["period_no"]))] = {
            "teacher_user_id": s.get("teacher_user_id"),
            "text": "\n".join(x for x in [subj, tname.get(s.get("teacher_user_id") or "", ""), room.get("code") or room.get("name") or ""] if x)}
    periods = [{"period_no": p["period_no"], "header": f"{p['label']}\n{p['time']}"} for p in _period_rows(ctx)]
    meta = {"school": ctx["tenant"].get("name", "School"), "academic_year": ctx["year"].get("name"), "version": base["label"],
            "status": base["status"], "generated_at": _stamp(ctx)}
    used = {s.get("teacher_user_id") for s in base["slots"]}
    pdf = build_day_pdf(meta, ctx["days"], periods, ctx["sections"], cells, colours, [t for t in teachers if t["id"] in used],
                        cutoffs=ctx["cutoffs"], half_missing=ctx["half_missing"])
    fname = f"timetable-daywise-{ctx['tenant'].get('slug', 'school')}-{ctx['year'].get('name', '')}-{base['kind']}{base['version_no']}.pdf".replace("/", "-")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ---------------- validation ----------------
def _cell_txt(ctx: dict, sl: dict | None, marker: str | None = None) -> str:
    if not sl:
        return marker or "FREE"
    subj = ctx["subjects"].get(sl.get("subject_id") or "", {}).get("name") or sl.get("label") or "Lesson"
    t = ctx["users"].get(sl.get("teacher_user_id") or "", {}).get("full_name") or "No teacher"
    r = ctx["rooms"].get(sl.get("room_id") or "", {})
    return f"{subj} · {t} · {r.get('code') or r.get('name') or 'No room'}"


def validate_school(ctx: dict, slots: list[dict], unassigned: dict) -> dict:
    errors, warnings = [], []
    st = ctx["settings"]
    t_rules = {r["teacher_user_id"]: r for r in st.get("teacher_rules", [])}
    s_rules = {r["subject_id"]: r for r in st.get("subject_rules", [])}

    def where(sl: dict) -> dict:
        sec = ctx["sec"].get(sl["section_id"], {})
        p = sec.get("periods", {}).get(int(sl["period_no"]), {})
        return {"day": sl["weekday"], "day_name": twb.DAY_NAMES.get(sl["weekday"], sl["weekday"]), "period_no": int(sl["period_no"]),
                "period_label": p.get("label") or f"P{sl['period_no']}", "section_id": sl["section_id"], "section_name": sec.get("name"),
                "teacher_name": ctx["users"].get(sl.get("teacher_user_id") or "", {}).get("full_name"),
                "room": (ctx["rooms"].get(sl.get("room_id") or "") or {}).get("code")}

    def add(lst, code, msg, sl=None, **kw):
        lst.append({"code": code, "message": msg, **(where(sl) if sl else {}), **kw})

    by_t, by_r, t_day, s_day, placed = {}, {}, {}, {}, {}
    for sl in slots:
        sec = ctx["sec"].get(sl["section_id"])
        if not sec:
            continue
        pno = int(sl["period_no"]); w = where(sl); loc = f"{w['day_name']} {w['period_label']} · {w['section_name']}"
        if sl["weekday"] not in ctx["days"]:
            add(errors, "non_working_day", f"{loc}: lesson on a non-working day", sl)
        p = sec["periods"].get(pno)
        if p is None:
            add(errors, "period_not_in_bell", f"{loc}: period is not in this class's bell schedule", sl)
        elif p.get("is_break"):
            add(errors, "lesson_in_break", f"{loc}: lesson placed in a break", sl)
        if sl["weekday"] in ctx["half_missing"]:
            add(errors, "half_day_not_configured", f"{loc}: {hd.missing_message([sl['weekday']])}", sl)
        elif hd.closed(ctx["cutoffs"], sl["weekday"], pno):
            add(errors, "after_half_day_cutoff", f"{loc}: {w['day_name']} is a half-day ending after {hd.period_name(sec['periods'], ctx['cutoffs'][sl['weekday']])} — remove this lesson", sl)
        tu = sl.get("teacher_user_id")
        if sl.get("subject_id") and sl["subject_id"] not in ctx["subjects"]:
            add(errors, "invalid_subject", f"{loc}: subject no longer exists", sl)
        if sl.get("room_id") and sl["room_id"] not in ctx["rooms"]:
            add(errors, "invalid_room", f"{loc}: room no longer exists", sl)
        if tu:
            u, e = ctx["users"].get(tu), ctx["emps"].get(tu)
            if not u:
                add(errors, "invalid_teacher", f"{loc}: teacher no longer exists", sl)
            elif u.get("status") != "active" or (e and e.get("status") in INACTIVE_EMP):
                add(errors, "teacher_inactive", f"{loc}: {u.get('full_name')} is inactive", sl)
            by_t.setdefault((tu, sl["weekday"], pno), []).append(sl)
            t_day[(tu, sl["weekday"])] = t_day.get((tu, sl["weekday"]), 0) + 1
            if f"{sl['weekday']}-{pno}" in set((t_rules.get(tu) or {}).get("unavailable") or []):
                add(errors, "teacher_unavailable", f"{loc}: {w['teacher_name']} is marked unavailable at this period", sl)
            assigned = any(a.get("teacher_user_id") == tu and a.get("subject_id") == sl.get("subject_id") and a["class_id"] == sec["class_id"]
                           and a.get("section_id") in (None, sec["id"]) for a in ctx["assigns"])
            if not assigned:
                add(warnings, "not_assigned", f"{loc}: {w['teacher_name']} has no Teacher Assignment for this subject in this class", sl)
        elif sl.get("subject_id"):
            add(warnings, "no_teacher", f"{loc}: lesson has no teacher", sl)
        if sl.get("room_id"):
            by_r.setdefault((sl["room_id"], sl["weekday"], pno), []).append(sl)
            need = (s_rules.get(sl.get("subject_id") or "") or {}).get("room_type")
            have = (ctx["rooms"].get(sl["room_id"]) or {}).get("room_type") or "classroom"
            if need and need != have:
                add(errors, "room_type_mismatch", f"{loc}: {w['room']} is a '{have}' room but this subject needs '{need}'", sl)
        if sl.get("subject_id"):
            k = (sec["id"], sl["subject_id"], sl["weekday"]); s_day[k] = s_day.get(k, 0) + 1
            pk = (sec["id"], sl["subject_id"], tu); placed[pk] = placed.get(pk, 0) + 1
    for (tu, day, pno), group in by_t.items():
        if len(group) > 1:
            names = ", ".join(sorted(ctx["sec"][g["section_id"]]["name"] for g in group))
            for g in group:
                add(errors, "teacher_clash", f"{twb.DAY_NAMES[day]} P{pno}: {where(g)['teacher_name']} is booked in {names}", g)
    for (rid, day, pno), group in by_r.items():
        if len(group) > 1:
            names = ", ".join(sorted(ctx["sec"][g["section_id"]]["name"] for g in group))
            for g in group:
                add(errors, "room_clash", f"{twb.DAY_NAMES[day]} P{pno}: room {where(g)['room']} is used by {names}", g)
    for (tu, day), n in t_day.items():
        rule_cap = (t_rules.get(tu) or {}).get("max_per_day")
        cap = rule_cap or st.get("default_teacher_max_per_day", 6)
        if n > cap:
            name = ctx["users"].get(tu, {}).get("full_name")
            (errors if rule_cap else warnings).append({"code": "teacher_daily_limit", "day": day, "day_name": twb.DAY_NAMES[day], "teacher_name": name,
                                                      "message": f"{twb.DAY_NAMES[day]}: {name} teaches {n} periods (limit {cap})"})
    for (sid, sub, day), n in s_day.items():
        cap = (s_rules.get(sub) or {}).get("max_per_day") or st.get("default_subject_max_per_day", 2)
        if n > cap:
            warnings.append({"code": "subject_daily_limit", "day": day, "day_name": twb.DAY_NAMES[day], "section_id": sid, "section_name": ctx["sec"][sid]["name"],
                             "message": f"{twb.DAY_NAMES[day]} · {ctx['sec'][sid]['name']}: {ctx['subjects'].get(sub, {}).get('name')} {n} times (max {cap})"})
    partial_sections = set()
    for a in ctx["assigns"]:
        if not a.get("weekly_periods") or not a.get("subject_id") or not a.get("teacher_user_id"):
            continue
        targets = [a["section_id"]] if a.get("section_id") else [s["id"] for s in ctx["sections"] if s["class_id"] == a["class_id"]]
        for sid in targets:
            if sid not in ctx["sec"]:
                continue
            have = placed.get((sid, a["subject_id"], a["teacher_user_id"]), 0)
            need = int(a["weekly_periods"])
            label = f"{ctx['sec'][sid]['name']} · {ctx['subjects'].get(a['subject_id'], {}).get('name')} · {ctx['users'].get(a['teacher_user_id'], {}).get('full_name')}"
            if have < need:
                partial_sections.add(sid)
                warnings.append({"code": "weekly_shortfall", "section_id": sid, "section_name": ctx["sec"][sid]["name"],
                                 "teacher_name": ctx["users"].get(a["teacher_user_id"], {}).get("full_name"),
                                 "message": f"{label}: {have}/{need} weekly periods placed (missing {need - have})"})
            elif have > need:
                warnings.append({"code": "weekly_excess", "section_id": sid, "section_name": ctx["sec"][sid]["name"],
                                 "message": f"{label}: {have} placed but {need} required"})
    filled = {(sl["section_id"], f"{sl['weekday']}-{int(sl['period_no'])}") for sl in slots}
    for sid, cs in unassigned.items():
        for c in cs:
            if (sid, c) in filled or sid not in ctx["sec"]:
                continue
            partial_sections.add(sid)
            d, p = c.split("-")
            warnings.append({"code": "unassigned_period", "day": d, "day_name": twb.DAY_NAMES.get(d, d), "period_no": int(p), "section_id": sid,
                             "section_name": ctx["sec"][sid]["name"], "message": f"{twb.DAY_NAMES.get(d, d)} P{p} · {ctx['sec'][sid]['name']}: marked UNASSIGNED (gap)"})
    return {"ok": not errors, "errors": errors, "warnings": warnings, "partial": bool(partial_sections),
            "partial_section_ids": sorted(partial_sections), "error_count": len(errors), "warning_count": len(warnings)}


# ---------------- upload ----------------
def _half_sig(cut: dict, missing: list[str]) -> str:
    return json.dumps({"cutoffs": cut, "missing": sorted(missing)}, sort_keys=True)


async def _check_fresh(db, tid: str, yid: str, base: dict) -> None:
    pol = await _get_working_policy(db, tid, yid)
    if base.get("half_day_cutoffs", _half_sig({}, [])) != _half_sig(hd.cutoffs(pol), hd.missing(pol)):
        _err(409, "stale_workbook", "The school's half-day settings changed since this workbook was exported. Download a fresh workbook.")
    slots, free, un = await draft_state(db, tid, yid)
    if twb.fingerprint(slots, free, un) != base["fingerprint"]:
        _err(409, "stale_workbook", "The timetable has been edited since this workbook was exported (Master Grid, generator or another upload). Download a fresh workbook and re-apply your changes.")
    newer = await db.timetable_versions.find_one({"tenant_id": tid, "academic_year_id": yid, "published_at": {"$gt": base["exported_at"]}})
    if newer:
        _err(409, "stale_workbook", f"Version {newer['version_no']} was published after this workbook was exported. Download a fresh workbook.")
    if base["kind"] == "version":
        latest = await db.timetable_versions.find_one({"tenant_id": tid, "academic_year_id": yid}, sort=[("version_no", -1)])
        if not latest or str(latest["_id"]) != base["version_id"]:
            _err(409, "stale_workbook", f"This workbook is based on version {base['version_no']}, but a newer version exists. Download a fresh workbook.")


async def _reject(user: dict, request: Request, yid: str, code: str, message: str, status: int = 400, **extra):
    await log_event(action="timetable.import.rejected", resource="timetable_import", tenant_id=user["tenant_id"], actor=user, request=request,
                    metadata={"academic_year_id": yid, "code": code, "message": message})
    _err(status, code, message, **extra)


@router.post("/review-workbook/upload")
async def upload_review_workbook(academic_year_id: str, request: Request, file: UploadFile = File(...),
                                 user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]; yid = academic_year_id
    await _get_year(db, tid, yid)
    if not (file.filename or "").lower().endswith(".xlsx"):
        await _reject(user, request, yid, "unsupported_type", "Only .xlsx review workbooks are accepted")
    data = await file.read(twb.MAX_BYTES + 1)
    try:
        parsed = twb.parse(data, _secret())
    except twb.WorkbookError as e:
        await _reject(user, request, yid, e.code, e.message)
    meta = parsed["meta"]
    if meta.get("tenant_id") != tid:
        await _reject(user, request, yid, "wrong_school", "This workbook belongs to a different school", status=403)
    if meta.get("academic_year_id") != yid:
        await _reject(user, request, yid, "wrong_year", "This workbook is for a different academic year than the one selected")
    base = {"kind": meta["base_kind"], "version_id": meta["base_version_id"], "version_no": meta["base_version_no"],
            "fingerprint": meta["base_fingerprint"], "exported_at": meta["exported_at_utc"], "exported_by_user_id": meta.get("exported_by_user_id"),
            "half_day_cutoffs": meta.get("half_day_cutoffs") or _half_sig({}, [])}
    try:
        await _check_fresh(db, tid, yid, base)
    except HTTPException as e:
        await _reject(user, request, yid, e.detail["code"], e.detail["message"], status=409)
    sha = hashlib.sha256(data).hexdigest()
    dup = await db.timetable_imports.find_one({"tenant_id": tid, "academic_year_id": yid, "file_sha256": sha,
                                               "base.fingerprint": base["fingerprint"], "status": "previewed"})
    if dup:
        return _summary(dup)
    ctx = await school_ctx(db, tid, yid)
    slots, free, un = await draft_state(db, tid, yid)
    import_sections = [sid for sid in sorted(set(k[0] for k in parsed["cells"]))]
    missing = [sid for sid in import_sections if sid not in ctx["sec"]]
    if missing:
        await _reject(user, request, yid, "stale_workbook", "A class-section in this workbook no longer exists. Download a fresh workbook.", status=409)
    base_cells = {(s["section_id"], s["weekday"], int(s["period_no"])): s for s in slots}
    desired = dict(base_cells)
    d_free = {sid: set(free.get(sid, [])) for sid in import_sections}
    d_un = {sid: set(un.get(sid, [])) for sid in import_sections}
    parse_errors, changes, blanks = [], [], 0
    for (sid, day, pno), raw in sorted(parsed["cells"].items()):
        sec = ctx["sec"][sid]; ref = parsed["refs"][(sid, day, pno)]
        bp = sec["periods"].get(pno); ck = f"{day}-{pno}"
        kind, lesson = twb.interpret(raw, sid, parsed["codes"])
        loc = {"day": day, "day_name": twb.DAY_NAMES[day], "period_no": pno, "section_id": sid, "section_name": sec["name"], "cell": ref}
        teaching = bp is not None and not bp.get("is_break")
        after_cut = teaching and hd.closed(ctx["cutoffs"], day, pno)
        if after_cut:
            if kind not in ("blank", "closed"):
                parse_errors.append({"code": "after_half_day_cutoff", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: {twb.DAY_NAMES[day]} is a half-day ending after {hd.period_name(sec['periods'], ctx['cutoffs'][day])} — this cell must stay {twb.CLOSED}", **loc})
            elif (sid, day, pno) in base_cells:
                before = desired.pop((sid, day, pno))
                d_free[sid].discard(ck); d_un[sid].discard(ck)
                changes.append({"type": "removed", **loc, "before": _cell_txt(ctx, before), "after": twb.CLOSED,
                                "note": "Lesson after the half-day cutoff is removed"})
            continue
        if kind == "closed":
            parse_errors.append({"code": "unknown_value", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: '{raw}' is only valid after a half-day cutoff — pick from the dropdown", **loc})
            continue
        if kind == "blank":
            if teaching: blanks += 1
            continue
        if kind in ("break", "na"):
            if teaching:
                parse_errors.append({"code": "unknown_value", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: '{raw}' is not valid in a teaching period — pick from the dropdown", **loc})
            continue
        if not teaching:
            parse_errors.append({"code": "lesson_in_break", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: {'break' if bp else 'this period is not in the class bell schedule'} — must stay {twb.BREAK if bp else twb.NA}", **loc})
            continue
        if kind == "unknown":
            parse_errors.append({"code": "unknown_value", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: '{raw[:60]}' is not one of the dropdown values — pick a lesson, FREE or UNASSIGNED", **loc})
            continue
        before = base_cells.get((sid, day, pno))
        before_mark = "UNASSIGNED" if ck in d_un[sid] else "FREE"
        if kind == "lesson":
            new = {"section_id": sid, "class_id": sec["class_id"], "weekday": day, "period_no": pno, "bell_schedule_id": (before or {}).get("bell_schedule_id") or sec["bell_id"],
                   "subject_id": lesson["subject_id"], "teacher_user_id": lesson["teacher_user_id"], "room_id": lesson["room_id"], "label": lesson.get("label")}
            if lesson["from_other_section"]:
                parse_errors.append({"level": "warning", "code": "copied_from_other_section", "message": f"{twb.DAY_NAMES[day]} P{pno} · {sec['name']}: lesson copied from another class's list — check it is right", **loc})
            if before and _key(before) == _key(new):
                continue
            desired[(sid, day, pno)] = new
            d_free[sid].discard(ck); d_un[sid].discard(ck)
            changes.append({"type": "edited" if before else "added", **loc, "before": _cell_txt(ctx, before, before_mark), "after": _cell_txt(ctx, new)})
        else:
            mark = kind.upper()
            if before is None and before_mark == mark:
                continue
            desired.pop((sid, day, pno), None)
            (d_free if mark == "FREE" else d_un)[sid].add(ck); (d_un if mark == "FREE" else d_free)[sid].discard(ck)
            changes.append({"type": "removed" if before else "marked", **loc, "before": _cell_txt(ctx, before, before_mark), "after": mark})
    desired_slots = list(desired.values())
    all_un = {**un, **{k: sorted(v) for k, v in d_un.items()}}
    validation = validate_school(ctx, desired_slots, all_un)
    validation["errors"] = [e for e in parse_errors if e.get("level") != "warning"] + validation["errors"]
    validation["warnings"] = [e for e in parse_errors if e.get("level") == "warning"] + validation["warnings"]
    changed_secs = sorted({c["section_id"] for c in changes})
    for sid in changed_secs:
        if ctx["sec"][sid]["locked"]:
            validation["errors"].append({"code": "section_locked", "section_id": sid, "section_name": ctx["sec"][sid]["name"],
                                         "message": f"{ctx['sec'][sid]['name']} is locked — unlock it in the Master Grid before changing it"})
    if blanks:
        validation["warnings"].append({"code": "blank_cells_ignored", "message": f"{blanks} blank cell(s) were treated as unchanged"})
    validation["ok"] = not validation["errors"]
    validation["error_count"], validation["warning_count"] = len(validation["errors"]), len(validation["warnings"])
    summary = {"added": sum(c["type"] == "added" for c in changes), "removed": sum(c["type"] == "removed" for c in changes),
               "edited": sum(c["type"] == "edited" for c in changes), "marked": sum(c["type"] == "marked" for c in changes),
               "total": len(changes), "sections_changed": len(changed_secs), "blank_cells": blanks}
    doc = TimetableImport(
        tenant_id=tid, academic_year_id=yid, file_sha256=sha, filename=file.filename, size=len(data), base=base,
        section_ids=changed_secs,
        desired_slots=[{k: v for k, v in s.items() if k not in ("_id", "tenant_id", "created_at", "updated_at", "import_id")}
                       for s in desired_slots if s["section_id"] in changed_secs],
        desired_free={sid: sorted(d_free[sid]) for sid in changed_secs}, desired_unassigned={sid: sorted(d_un[sid]) for sid in changed_secs},
        changes=changes[:3000], summary=summary, validation=validation, partial=validation["partial"],
        uploaded_by_user_id=user.get("id"), uploaded_by_name=user.get("full_name")).to_mongo()
    res = await db.timetable_imports.insert_one(doc); doc["_id"] = res.inserted_id
    await log_event(action="timetable.import.upload", resource="timetable_import", resource_id=str(res.inserted_id), tenant_id=tid,
                    actor=user, request=request, metadata={"base_kind": base["kind"], "base_version_no": base["version_no"], "file_sha256": sha,
                                                           "changes": summary["total"], "errors": validation["error_count"],
                                                           "warnings": validation["warning_count"], "partial": validation["partial"]})
    return _summary(doc)


def _summary(doc: dict) -> dict:
    out = _out({k: v for k, v in doc.items() if k != "desired_slots"})
    return out


@router.get("/review-workbook/imports")
async def list_imports(academic_year_id: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    docs = await get_db().timetable_imports.find({"tenant_id": user["tenant_id"], "academic_year_id": academic_year_id},
                                                 {"desired_slots": 0, "changes": 0}).sort("created_at", -1).to_list(30)
    return [_out(d) for d in docs]


@router.get("/review-workbook/imports/{iid}")
async def get_import(iid: str, user: dict = Depends(require_permission(P_TIMETABLE_VIEW))):
    doc = await get_db().timetable_imports.find_one({"_id": _oid(iid), "tenant_id": user["tenant_id"]})
    if not doc: _err(404, "not_found", "Import not found")
    return _summary(doc)


class ApplyIn(BaseModel):
    confirm: bool = False
    accept_partial: bool = False


@router.post("/review-workbook/imports/{iid}/apply")
async def apply_import(iid: str, payload: ApplyIn, request: Request, user: dict = Depends(require_permission(P_TIMETABLE_MANAGE))):
    db = get_db(); tid = user["tenant_id"]
    imp = await db.timetable_imports.find_one({"_id": _oid(iid), "tenant_id": tid})
    if not imp: _err(404, "not_found", "Import not found")
    if imp["status"] == "applied":
        return {"applied": True, "already_applied": True, "import": _summary(imp)}
    if imp["status"] == "superseded":
        _err(409, "superseded", "This upload is out of date — the timetable changed after it was checked. Upload a fresh workbook.")
    if not payload.confirm:
        _err(400, "confirmation_required", "Confirm that you want to apply these changes to the draft")
    if not imp["validation"]["ok"]:
        _err(409, "validation_failed", f"{imp['validation']['error_count']} blocking error(s) — fix them in the workbook and upload again")
    if imp["partial"] and not payload.accept_partial:
        _err(409, "partial_requires_consent", "This timetable is PARTIAL (missing periods or UNASSIGNED gaps). Confirm to save it as a partial draft.")
    yid = imp["academic_year_id"]
    await _assert_year_editable(db, tid, yid)
    async with _YearLock(db, tid, yid):
        resuming = imp["status"] == "applying"
        if not resuming:
            try:
                await _check_fresh(db, tid, yid, imp["base"])
            except HTTPException:
                await db.timetable_imports.update_one({"_id": imp["_id"]}, {"$set": {"status": "superseded", "updated_at": _now()}})
                raise
        claimed = await db.timetable_imports.find_one_and_update({"_id": imp["_id"], "status": {"$in": ["previewed", "applying"]}},
                                                                 {"$set": {"status": "applying", "updated_at": _now()}},
                                                                 return_document=ReturnDocument.AFTER)
        if not claimed:
            _err(409, "already_processing", "This upload is already being applied")
        emps = {e["user_id"]: str(e["_id"]) for e in await db.employees.find({"tenant_id": tid, "user_id": {"$ne": None}}).to_list(5000)}
        now = _now()
        partial_secs = set(imp["validation"].get("partial_section_ids") or [])
        for sid in imp["section_ids"]:
            await db.timetable_slots.delete_many({"tenant_id": tid, "academic_year_id": yid, "section_id": sid, "import_id": iid})
            docs = [TimetableSlot(tenant_id=tid, academic_year_id=yid, import_id=iid,
                                  teacher_employee_id=emps.get(s.get("teacher_user_id") or ""),
                                  **{k: s.get(k) for k in ("class_id", "section_id", "bell_schedule_id", "weekday", "period_no", "subject_id",
                                                           "teacher_user_id", "room_id", "label", "notes")}).to_mongo()
                    for s in imp["desired_slots"] if s["section_id"] == sid]
            if docs:
                await db.timetable_slots.insert_many(docs)
            await db.timetable_slots.delete_many({"tenant_id": tid, "academic_year_id": yid, "section_id": sid, "import_id": {"$ne": iid}})
            sec = await db.academic_sections.find_one({"_id": _oid(sid), "tenant_id": tid})
            if not await db.timetable_section_meta.find_one({"tenant_id": tid, "academic_year_id": yid, "section_id": sid}):
                bell = await _resolve_bell(db, tid, yid, None, None)
                await db.timetable_section_meta.insert_one(TimetableSectionMeta(tenant_id=tid, academic_year_id=yid, class_id=sec["class_id"],
                                                                                section_id=sid, bell_schedule_id=str(bell["_id"])).to_mongo())
            await db.timetable_section_meta.update_one({"tenant_id": tid, "academic_year_id": yid, "section_id": sid}, {"$set": {
                "status": "draft", "has_unpublished_changes": True, "last_validation_ok": None, "updated_at": now,
                "free_cells": imp["desired_free"].get(sid, []), "unassigned_cells": imp["desired_unassigned"].get(sid, []),
                "partial_draft": sid in partial_secs, "imported_from_id": iid}})
        slots, free, un = await draft_state(db, tid, yid)
        fp = twb.fingerprint(slots, free, un)
        await db.timetable_imports.update_one({"_id": imp["_id"]}, {"$set": {
            "status": "applied", "applied_by_user_id": user.get("id"), "applied_by_name": user.get("full_name"), "applied_at": now,
            "result_fingerprint": fp, "updated_at": now}})
        await db.timetable_imports.update_many({"tenant_id": tid, "academic_year_id": yid, "status": "previewed", "_id": {"$ne": imp["_id"]}},
                                               {"$set": {"status": "superseded", "updated_at": now}})
    await log_event(action="timetable.import.apply", resource="timetable_import", resource_id=iid, tenant_id=tid, actor=user, request=request,
                    metadata={"base_kind": imp["base"]["kind"], "base_version_no": imp["base"]["version_no"], "changes": imp["summary"]["total"],
                              "sections": len(imp["section_ids"]), "partial": imp["partial"], "result": "draft", "result_fingerprint": fp,
                              "uploaded_by_user_id": imp.get("uploaded_by_user_id")})
    return {"applied": True, "already_applied": False, "import": _summary(await db.timetable_imports.find_one({"_id": imp["_id"]}))}
