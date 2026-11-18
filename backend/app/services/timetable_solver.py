"""Whole-school timetable generator — deterministic CP-SAT model.

Pure function: takes a fully-resolved, canonically sorted problem and returns
placements plus explained deficiencies. Same input -> same output (single
worker, fixed seed, deterministic time budget).
"""
import hashlib
import json

from ortools.sat.python import cp_model

SHORTFALL_WEIGHT = 1000
SPREAD_WEIGHT = 10


def problem_hash(problem: dict) -> str:
    return hashlib.sha256(json.dumps(problem, sort_keys=True, default=str).encode()).hexdigest()


def _cell(day: str, p: int) -> str:
    return f"{day}-{p}"


def diagnose(problem: dict) -> list[dict]:
    """Static capacity checks that explain why demand cannot be met."""
    out: list[dict] = []
    sections = {s["id"]: s for s in problem["sections"]}
    t_rules = problem["teacher_rules"]
    by_teacher: dict[str, int] = {}
    by_section: dict[str, int] = {}
    for d in problem["demands"]:
        by_teacher[d["teacher_user_id"]] = by_teacher.get(d["teacher_user_id"], 0) + d["periods"]
        by_section[d["section_id"]] = by_section.get(d["section_id"], 0) + d["periods"]
        days = len({c[0] for c in sections[d["section_id"]]["free_cells"]})
        if d["periods"] > d["max_per_day"] * days:
            out.append({"code": "subject_day_cap", "demand_key": d["key"],
                        "message": f"{d['label']}: needs {d['periods']}/week but max {d['max_per_day']}/day x {days} days allows only {d['max_per_day'] * days}"})
        if d.get("room_type") and not problem["room_capacity"].get(d["room_type"]):
            out.append({"code": "room_type_missing", "demand_key": d["key"],
                        "message": f"{d['label']}: needs a '{d['room_type']}' room but none exist"})
    for sid, need in sorted(by_section.items()):
        free = len(sections[sid]["free_cells"])
        if need > free:
            out.append({"code": "section_overloaded", "section_id": sid,
                        "message": f"{sections[sid]['name']}: {need} periods demanded but only {free} free teaching periods per week"})
    for tu, need in sorted(by_teacher.items()):
        r = t_rules.get(tu, {})
        busy = set(r.get("unavailable", [])) | set(problem["teacher_busy"].get(tu, []))
        cells = {_cell(c[0], c[1]) for s in problem["sections"] for c in s["free_cells"]}
        avail = len(cells - busy)
        days = sorted({c.split("-")[0] for c in cells})
        cap = r.get("max_per_day", problem["default_teacher_max_per_day"]) * len(days)
        limit = min(avail, cap)
        if need > limit:
            out.append({"code": "teacher_overloaded", "teacher_user_id": tu,
                        "message": f"{r.get('name') or tu}: {need} periods assigned but only {limit} can fit (availability / daily cap)"})
    return out


def solve(problem: dict, time_budget: float = 10.0) -> dict:
    m = cp_model.CpModel()
    sections = {s["id"]: s for s in problem["sections"]}
    t_rules = problem["teacher_rules"]
    x: dict[tuple[str, str], cp_model.IntVar] = {}
    shorts: dict[str, cp_model.IntVar] = {}
    by_section_cell: dict[tuple[str, str], list] = {}
    by_teacher_cell: dict[tuple[str, str], list] = {}
    by_teacher_day: dict[tuple[str, str], list] = {}
    by_room_cell: dict[tuple[str, str], list] = {}
    penalties = []

    for d in problem["demands"]:
        sec = sections[d["section_id"]]
        tu = d["teacher_user_id"]
        blocked = set(t_rules.get(tu, {}).get("unavailable", [])) | set(problem["teacher_busy"].get(tu, []))
        vars_by_day: dict[str, list] = {}
        for day, p in sec["free_cells"]:
            c = _cell(day, p)
            if c in blocked:
                continue
            v = m.NewBoolVar(f"x_{d['key']}_{c}")
            x[(d["key"], c)] = v
            by_section_cell.setdefault((sec["id"], c), []).append(v)
            by_teacher_cell.setdefault((tu, c), []).append(v)
            by_teacher_day.setdefault((tu, day), []).append(v)
            if d.get("room_type"):
                by_room_cell.setdefault((d["room_type"], c), []).append(v)
            vars_by_day.setdefault(day, []).append(v)
        short = m.NewIntVar(0, d["periods"], f"short_{d['key']}")
        shorts[d["key"]] = short
        m.Add(sum(v for vs in vars_by_day.values() for v in vs) + short == d["periods"])
        for day, vs in sorted(vars_by_day.items()):
            m.Add(sum(vs) <= d["max_per_day"])
            if len(vs) > 1:
                ex = m.NewIntVar(0, len(vs), f"ex_{d['key']}_{day}")
                m.Add(ex >= sum(vs) - 1)
                penalties.append(ex)

    for vs in by_section_cell.values():
        m.Add(sum(vs) <= 1)
    for vs in by_teacher_cell.values():
        m.Add(sum(vs) <= 1)
    for (tu, day), vs in by_teacher_day.items():
        cap = t_rules.get(tu, {}).get("max_per_day", problem["default_teacher_max_per_day"])
        fixed = problem["teacher_fixed_per_day"].get(tu, {}).get(day, 0)
        m.Add(sum(vs) <= max(0, cap - fixed))
    for (rt, c), vs in by_room_cell.items():
        cap = problem["room_capacity"].get(rt, 0) - problem["room_busy_count"].get(rt, {}).get(c, 0)
        m.Add(sum(vs) <= max(0, cap))

    m.Minimize(SHORTFALL_WEIGHT * sum(shorts.values()) + SPREAD_WEIGHT * sum(penalties))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = problem.get("seed", 42)
    solver.parameters.max_deterministic_time = time_budget
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"solver_status": solver.StatusName(status), "placements": [], "shortfalls": {}, "objective": None}

    demands = {d["key"]: d for d in problem["demands"]}
    placements = []
    for (key, c), v in sorted(x.items()):
        if solver.Value(v):
            d = demands[key]
            day, p = c.split("-")
            placements.append({"section_id": d["section_id"], "class_id": d["class_id"], "subject_id": d["subject_id"],
                               "teacher_user_id": d["teacher_user_id"], "weekday": day, "period_no": int(p),
                               "room_type": d.get("room_type"), "demand_key": key})
    return {
        "solver_status": solver.StatusName(status),
        "placements": placements,
        "shortfalls": {k: solver.Value(v) for k, v in shorts.items() if solver.Value(v)},
        "objective": solver.ObjectiveValue(),
    }


def assign_rooms(placements: list[dict], rooms_by_type: dict[str, list[str]], room_busy: dict[str, list[str]],
                 homerooms: dict[str, str | None]) -> None:
    """Deterministically assign concrete rooms after solving (capacity already guaranteed per type)."""
    used: dict[str, set] = {c: set(v) for c, v in room_busy.items()}
    for pl in sorted(placements, key=lambda p: (p["weekday"], p["period_no"], p["section_id"], p["subject_id"])):
        c = _cell(pl["weekday"], pl["period_no"])
        taken = used.setdefault(c, set())
        if pl.get("room_type"):
            room = next((r for r in rooms_by_type.get(pl["room_type"], []) if r not in taken), None)
        else:
            hr = homerooms.get(pl["section_id"])
            room = hr if hr and hr not in taken else None
        pl["room_id"] = room
        if room:
            taken.add(room)
