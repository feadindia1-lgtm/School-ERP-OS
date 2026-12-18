"""Payroll engine (Prompt 10): periods, attendance/leave inputs, LWP and late rules, earnings/deductions, statutory rules.

Money is in integer minor units (paise/cents) with half-up rounding. Only approved leave and recorded attendance feed
the calculation; exceptions (absence without approved leave, missing attendance, pending leave/corrections) are flagged
and deduct pay only through school policy (auto LWP, late rule) or a reviewer's audited attendance adjustment.
"""
import calendar
import hashlib
import json
from datetime import date, timedelta
from fractions import Fraction

from app.services import fees as F

DEFAULT_SETTINGS = {
    "currency": None, "period_start_day": 1, "pay_day": 1, "pay_in_next_month": True, "attendance_cutoff_days": 3,
    "auto_lwp_unexplained": False, "late_rule": {"enabled": False, "grace": 3, "per": 3, "deduct_days": 0.5},
    "reviewed_at": None, "reviewed_by_name": None,
}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TEMPLATES = [
    {"code": "BASIC", "name": "Basic pay", "kind": "earning", "calc_type": "fixed", "prorate_lwp": True, "is_statutory": False},
    {"code": "HRA", "name": "House rent allowance", "kind": "earning", "calc_type": "fixed", "prorate_lwp": True, "is_statutory": False},
    {"code": "PF", "name": "Provident fund", "kind": "deduction", "calc_type": "statutory", "prorate_lwp": False, "is_statutory": True,
     "hint": "Employee/employer % of BASIC; optional wage cap"},
    {"code": "ESI", "name": "Employees' state insurance", "kind": "deduction", "calc_type": "statutory", "prorate_lwp": False, "is_statutory": True,
     "hint": "% of gross; eligibility up to a gross threshold"},
    {"code": "PT", "name": "Professional tax", "kind": "deduction", "calc_type": "statutory", "prorate_lwp": False, "is_statutory": True,
     "hint": "Fixed amount by gross slab (state-specific)"},
    {"code": "TDS", "name": "Income tax (TDS)", "kind": "deduction", "calc_type": "fixed", "prorate_lwp": False, "is_statutory": True,
     "hint": "Monthly amount per employee from their tax computation"},
]


def rnd(x: Fraction) -> int:
    return int(x + Fraction(1, 2)) if x >= 0 else -int(-x + Fraction(1, 2))


def d(s: str) -> date:
    return date.fromisoformat(s)


def period_bounds(st: dict, period_key: str) -> tuple[date, date]:
    """Key YYYY-MM names the month in which the period ends; start day 1 = calendar month."""
    y, m = map(int, period_key.split("-"))
    sd = int(st["period_start_day"])
    if sd == 1:
        return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    return date(py, pm, sd), date(y, m, sd - 1)


def pay_date(st: dict, end: date) -> date:
    y, m = (end.year, end.month)
    if st["pay_in_next_month"]:
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return date(y, m, min(int(st["pay_day"]), calendar.monthrange(y, m)[1]))


def cutoff_date(st: dict, end: date) -> date:
    return end + timedelta(days=int(st["attendance_cutoff_days"]))


async def get_settings(db, tid: str) -> dict:
    doc = await db.payroll_settings.find_one({"tenant_id": tid}) or {}
    st = {**DEFAULT_SETTINGS, **{k: v for k, v in doc.items() if k in DEFAULT_SETTINGS}}
    if not st["currency"]:
        st["currency"] = (await F.get_settings(db, tid)).get("currency") or "INR"
    return st


async def ensure_templates(db, tid: str) -> None:
    if await db.pay_components.count_documents({"tenant_id": tid}, limit=1):
        return
    for t in TEMPLATES:
        await db.pay_components.update_one({"tenant_id": tid, "code": t["code"]}, {"$setOnInsert": {
            **t, "tenant_id": tid, "rules": [], "active": True, "reviewed_at": None, "template": True, "created_at": F.now()}}, upsert=True)


def rule_for(comp: dict, on: date) -> dict | None:
    rules = [r for r in comp.get("rules") or [] if d(r["effective_from"]) <= on and (not r.get("effective_to") or d(r["effective_to"]) >= on)]
    return max(rules, key=lambda r: r["effective_from"]) if rules else None


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:20]


async def period_inputs(db, tid: str, emp: dict, group: dict, start: date, end: date, holidays: set[str]) -> dict:
    """Day-by-day attendance/leave classification for one employee (approved records only)."""
    eid = str(emp["_id"])
    days = [start + timedelta(n) for n in range((end - start).days + 1)]
    work = set(group.get("working_days") or WEEKDAYS[:5])
    is_work = {x: WEEKDAYS[x.weekday()] in work and not (group.get("exclude_holidays", True) and x.isoformat() in holidays) for x in days}
    j = d(emp["joining_date"]) if emp.get("joining_date") else start
    x_ = d(emp["exit_date"]) if emp.get("exit_date") else end
    employed = {x: j <= x <= x_ for x in days}
    leaves = await db.leave_applications.find({"tenant_id": tid, "employee_id": eid, "status": {"$in": ["approved", "pending", "approved_l1"]},
                                                "start_date": {"$lte": end.isoformat()}, "end_date": {"$gte": start.isoformat()}}).to_list(200)
    ltypes = {str(t["_id"]): t for t in await db.leave_types.find({"tenant_id": tid}).to_list(200)}
    att = {a["date"]: a for a in await db.staff_attendance.find({"tenant_id": tid, "employee_id": eid,
                                                                 "date": {"$gte": start.isoformat(), "$lte": end.isoformat()}}).to_list(400)}
    pend_corr = await db.attendance_corrections.count_documents({"tenant_id": tid, "subject_kind": "staff", "subject_id": eid, "status": "pending",
                                                                 "date": {"$gte": start.isoformat(), "$lte": end.isoformat()}})
    c = {"working_days": 0, "present": Fraction(0), "paid_leave": Fraction(0), "unpaid_leave": Fraction(0), "pending_leave": Fraction(0),
         "unexplained": Fraction(0), "missing": 0, "lates": 0, "off_days": 0, "not_employed_calendar": 0, "not_employed_working": 0}
    for x in days:
        iso = x.isoformat()
        if not employed[x]:
            c["not_employed_calendar"] += 1
            c["not_employed_working"] += 1 if is_work[x] else 0
            continue
        if not is_work[x]:
            c["off_days"] += 1
            continue
        c["working_days"] += 1
        need = Fraction(1)
        for lv in leaves:
            if lv["start_date"] <= iso <= lv["end_date"]:
                part = Fraction(1, 2) if lv.get("is_half_day") else Fraction(1)
                if lv["status"] == "approved":
                    c["paid_leave" if ltypes.get(lv["leave_type_id"], {}).get("is_paid", True) else "unpaid_leave"] += part
                    need -= part
                else:
                    c["pending_leave"] += part
        if need <= 0:
            continue
        a = att.get(iso)
        if not a:
            c["missing"] += 1 if need == 1 else 0
            c["unexplained"] += need if need < 1 else 0
        elif a["status"] in ("present", "late", "excused", "holiday", "weekly_off"):
            c["present"] += need
            c["lates"] += 1 if a.get("is_late") else 0
        elif a["status"] == "half_day":
            c["present"] += min(need, Fraction(1, 2))
            c["unexplained"] += max(Fraction(0), need - Fraction(1, 2))
        else:
            c["unexplained"] += need
    c["pending_corrections"] = pend_corr
    c["calendar_days"], c["working_days_in_period"] = len(days), sum(1 for x in days if is_work[x])
    return c


def compute_item(st: dict, emp: dict, group: dict, struct: dict, comps: dict, inp: dict, adj: dict, end: date) -> dict:
    flags, formulas = [], []
    basis = group.get("lwp_basis", "calendar")
    basis_days = {"calendar": inp["calendar_days"], "working": inp["working_days_in_period"]}.get(basis, Fraction(str(group.get("fixed_days") or 30)))
    basis_days = Fraction(basis_days)
    ne = {"calendar": inp["not_employed_calendar"], "working": inp["not_employed_working"]}.get(
        basis, Fraction(inp["not_employed_calendar"]) * basis_days / inp["calendar_days"])
    adj_lwp, excused, waived = Fraction(str(adj["lwp_days"])), Fraction(str(adj["excused_days"])), int(adj["late_waived"])
    unexplained, missing = inp["unexplained"], Fraction(inp["missing"])
    if st["auto_lwp_unexplained"]:
        auto = max(Fraction(0), unexplained - excused)
        unresolved = max(Fraction(0), missing - adj_lwp - max(Fraction(0), excused - unexplained))
    else:
        auto, unresolved = Fraction(0), max(Fraction(0), unexplained + missing - adj_lwp - excused)
    lr = st["late_rule"]
    late_pen = Fraction(0)
    if lr.get("enabled"):
        over = max(0, inp["lates"] - waived - int(lr["grace"]))
        late_pen = (over // max(1, int(lr["per"]))) * Fraction(str(lr["deduct_days"]))
        if late_pen:
            formulas.append(f"Late rule: ({inp['lates']} lates − {waived} waived − {lr['grace']} grace) ÷ {lr['per']} → {over // max(1, int(lr['per']))} × {lr['deduct_days']} = {float(late_pen)} day(s)")
    lwp = inp["unpaid_leave"] + auto + adj_lwp + late_pen
    unpaid = min(basis_days, lwp + Fraction(ne))
    if missing:
        flags.append(f"{int(missing)} working day(s) with no attendance record")
    if unresolved:
        flags.append(f"{float(unresolved)} day(s) of absence/missing attendance not reviewed (no deduction applied)")
    if inp["pending_leave"]:
        flags.append(f"{float(inp['pending_leave'])} day(s) of leave still pending approval (not deducted)")
    if inp["pending_corrections"]:
        flags.append(f"{inp['pending_corrections']} attendance correction(s) pending")
    full, earnings, deductions, employer = {}, [], [], []
    for ln in struct["lines"]:
        comp = comps.get(ln["code"])
        if not comp or not comp.get("active", True):
            flags.append(f"Component {ln['code']} is missing or inactive"); continue
        amt = ln.get("amount") if ln.get("amount") is not None else rnd(Fraction(full.get(ln.get("of"), 0)) * Fraction(str(ln.get("pct") or 0)) / 100)
        full[ln["code"]] = amt
        if comp["kind"] == "earning":
            final, f = amt, f"{comp['name']}: {F.money(amt, st['currency'])}"
            if comp.get("prorate_lwp") and unpaid:
                final = amt - rnd(Fraction(amt) * unpaid / basis_days)
                f = f"{comp['name']}: {F.money(amt, st['currency'])} × ({float(basis_days)} − {float(unpaid)}) ÷ {float(basis_days)} = {F.money(final, st['currency'])}"
            earnings.append({"code": ln["code"], "name": comp["name"], "full": amt, "amount": final}); formulas.append(f)
        else:
            deductions.append({"code": ln["code"], "name": comp["name"], "amount": amt})
    gross = sum(e["amount"] for e in earnings)
    by_code = {e["code"]: e["amount"] for e in earnings}
    for code in struct.get("statutory") or []:
        comp = comps.get(code)
        rule = comp and comp.get("active", True) and rule_for(comp, end)
        if not rule:
            flags.append(f"{code}: no rule in effect on {end.isoformat()} — set the rate before finalizing")
            deductions.append({"code": code, "name": comp["name"] if comp else code, "amount": 0, "unconfigured": True}); continue
        if (rule.get("max_gross") is not None and gross > rule["max_gross"]) or (rule.get("min_gross") is not None and gross < rule["min_gross"]):
            formulas.append(f"{comp['name']}: not eligible at gross {F.money(gross, st['currency'])}"); continue
        if rule.get("slabs"):
            slab = next((s for s in rule["slabs"] if s.get("min_gross", 0) <= gross and (s.get("max_gross") is None or gross <= s["max_gross"])), None)
            amt = slab["employee_amount"] if slab else 0
            deductions.append({"code": code, "name": comp["name"], "amount": amt})
            formulas.append(f"{comp['name']}: slab for gross {F.money(gross, st['currency'])} = {F.money(amt, st['currency'])}"); continue
        base = gross if (rule.get("base") or "gross") == "gross" else sum(by_code.get(c, 0) for c in rule.get("base_components") or [])
        capped = min(base, rule["base_cap"]) if rule.get("base_cap") else base
        ee = rnd(Fraction(capped) * Fraction(str(rule.get("employee_pct") or 0)) / 100)
        er = rnd(Fraction(capped) * Fraction(str(rule.get("employer_pct") or 0)) / 100)
        deductions.append({"code": code, "name": comp["name"], "amount": ee})
        if er:
            employer.append({"code": code, "name": comp["name"], "amount": er})
        formulas.append(f"{comp['name']}: {rule.get('employee_pct') or 0}% (employee) / {rule.get('employer_pct') or 0}% (employer) of "
                        f"{F.money(capped, st['currency'])}{' (capped)' if capped != base else ''} = {F.money(ee, st['currency'])} / {F.money(er, st['currency'])}")
    total_ded = sum(x["amount"] for x in deductions)
    net = gross - total_ded
    if net < 0:
        flags.append("Deductions exceed gross pay")
    pay = struct.get("payment") or {}
    if pay.get("method", "bank") == "bank" and not (pay.get("account_no") and pay.get("ifsc")):
        flags.append("Bank details missing")
    fx = lambda v: float(v) if isinstance(v, Fraction) else v
    inputs = {k: fx(v) for k, v in inp.items()} | {"basis": basis, "basis_days": float(basis_days), "not_employed_days": float(ne),
                                                  "lwp_unpaid_leave": float(inp["unpaid_leave"]), "lwp_auto_absence": float(auto),
                                                  "lwp_adjusted": float(adj_lwp), "excused_days": float(excused), "late_waived": waived,
                                                  "lwp_late_rule": float(late_pen), "lwp_days": float(lwp), "unpaid_days": float(unpaid),
                                                  "unresolved_days": float(unresolved)}
    formulas.insert(0, f"Unpaid days = unpaid leave {float(inp['unpaid_leave'])} + auto LWP {float(auto)} + reviewer LWP {float(adj_lwp)} + late rule "
                       f"{float(late_pen)} + not employed {float(ne)} = {float(unpaid)} of {float(basis_days)} {basis} day(s)")
    item = {"employee_id": str(emp["_id"]), "employee_code": emp.get("employee_code"), "employee_name": " ".join(x for x in [emp.get("first_name"), emp.get("last_name")] if x),
            "structure_id": str(struct["_id"]), "pay_group_id": str(group["_id"]), "inputs": inputs, "earnings": earnings, "deductions": deductions,
            "employer_contributions": employer, "gross": gross, "total_deductions": total_ded, "net": net, "flags": flags, "formulas": formulas,
            "blocking": any("no rule in effect" in f or "exceed" in f or "missing or inactive" in f for f in flags)}
    item["input_hash"] = _hash({k: item[k] for k in ("inputs", "earnings", "deductions", "net", "flags")})
    return item
