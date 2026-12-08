"""Fees & Billing core: money, schedules, concessions, sibling rule, late fees, ledger and demand maintenance.

All amounts are integers in the currency's minor unit (e.g. paise). Percent values are plain numbers (12.5 = 12.5%).
"""
import calendar
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from bson import ObjectId
from fastapi import HTTPException

CURRENCIES = {"INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "AED": 2, "SAR": 2, "QAR": 2, "OMR": 3, "KWD": 3, "BHD": 3,
              "NPR": 2, "BDT": 2, "LKR": 2, "PKR": 2, "SGD": 2, "MYR": 2, "AUD": 2, "CAD": 2, "NZD": 2, "ZAR": 2,
              "KES": 2, "NGN": 2, "JPY": 0}
FREQUENCIES = ["one_time", "monthly", "quarterly", "half_yearly", "annual", "custom"]
METHODS = ["cash", "cheque", "demand_draft", "bank_transfer", "upi", "card_pos", "other"]
REFUND_METHODS = ["cash", "cheque", "bank_transfer", "upi", "other"]
DEFAULT_APPROVER_ROLES = ["school_owner", "principal", "school_admin"]
DEFAULT_SIBLING = {"enabled": False, "family_basis": "family_id", "require_active": True, "same_academic_year": True,
                   "order": "eldest_first", "eligible_from_rank": 2, "type": "percent", "value": 0,
                   "fee_head_ids": [], "stackable": False}


def err(status: int, code: str, message: str, **extra):
    raise HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def now() -> datetime:
    return datetime.now(timezone.utc)


def oid(v: str) -> ObjectId:
    try:
        return ObjectId(v)
    except Exception:
        err(404, "not_found", "Record not found")


def out(d: dict | None) -> dict | None:
    if d is None:
        return None
    d = {k: v for k, v in d.items()}
    d["id"] = str(d.pop("_id"))
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


def pct(amount: int, value) -> int:
    return int((Decimal(amount) * Decimal(str(value)) / Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_date(s: str) -> date:
    try:
        return date.fromisoformat(s[:10])
    except Exception:
        err(422, "invalid_date", f"Invalid date: {s}")


# ---------------- schedules ----------------
def _due(y: int, m: int, day: int) -> str:
    return date(y, m, min(max(day, 1), calendar.monthrange(y, m)[1])).isoformat()


def schedule_periods(freq: str, year_start: str, year_end: str, due_day: int = 10, custom: list | None = None) -> list[dict]:
    """Billing periods for one academic year: [{key, label, due_date, start, end, amount?}] (amount only for custom).

    start/end is the span a period covers: its month(s) for monthly/quarterly/half-yearly, the whole year for annual and
    one-time, and for custom installments from its due date to the day before the next one (first from year start).
    """
    rows = _schedule_periods(freq, year_start, year_end, due_day, custom)
    s, e = parse_date(year_start), parse_date(year_end)
    for i, r in enumerate(rows):
        if freq == "custom":
            r["start"] = year_start if i == 0 else r["due_date"]
            r["end"] = (parse_date(rows[i + 1]["due_date"]) - timedelta(days=1)).isoformat() if i + 1 < len(rows) else year_end
        elif freq in ("annual", "one_time"):
            r["start"], r["end"] = year_start, year_end
        else:
            y, m = r.pop("_ym")
            n = {"monthly": 1, "quarterly": 3, "half_yearly": 6}[freq] - 1
            ey, em = y + (m - 1 + n) // 12, (m - 1 + n) % 12 + 1
            r["start"] = max(date(y, m, 1), s).isoformat()
            r["end"] = min(date(ey, em, calendar.monthrange(ey, em)[1]), e).isoformat()
    return rows


def _schedule_periods(freq: str, year_start: str, year_end: str, due_day: int = 10, custom: list | None = None) -> list[dict]:
    s, e = parse_date(year_start), parse_date(year_end)
    months = []
    y, m = s.year, s.month
    while (y, m) <= (e.year, e.month):
        months.append((y, m)); m += 1
        if m == 13: y, m = y + 1, 1
    if freq == "custom":
        rows, seen = [], set()
        for c in custom or []:
            k = str(c.get("key") or "").strip()
            d = parse_date(c.get("due_date") or "")
            if not k or k in seen:
                err(422, "invalid_schedule", "Custom schedule needs a unique key per installment")
            if not (s <= d <= e):
                err(422, "invalid_schedule", f"Installment {k} due date {d} is outside the academic year")
            seen.add(k)
            rows.append({"key": k, "label": c.get("label") or k, "due_date": d.isoformat(),
                         **({"amount": int(c["amount"])} if c.get("amount") is not None else {})})
        if not rows:
            err(422, "invalid_schedule", "Custom schedule needs at least one installment")
        return sorted(rows, key=lambda r: r["due_date"])
    if freq == "monthly":
        return [{"key": f"{y}-{m:02d}", "label": date(y, m, 1).strftime("%b %Y"), "due_date": _due(y, m, due_day), "_ym": (y, m)} for y, m in months]
    step = {"quarterly": 3, "half_yearly": 6}.get(freq)
    if step:
        tag = "Q" if step == 3 else "H"
        return [{"key": f"{tag}{i + 1}", "label": f"{'Quarter' if step == 3 else 'Half'} {i + 1} ({date(*months[j], 1).strftime('%b %Y')})",
                 "due_date": _due(*months[j], due_day), "_ym": months[j]} for i, j in enumerate(range(0, len(months), step))]
    if freq in ("annual", "one_time"):
        return [{"key": "ANNUAL" if freq == "annual" else "ONCE", "label": "Annual" if freq == "annual" else "One-time",
                 "due_date": _due(*months[0], due_day)}]
    err(422, "invalid_frequency", f"Unknown billing frequency {freq}")


# ---------------- concessions ----------------
def concession_applies(c: dict, head_id: str, due_date: str) -> bool:
    if c.get("status") != "approved":
        return False
    if c.get("fee_head_ids") and head_id not in c["fee_head_ids"]:
        return False
    if c.get("effective_from") and due_date < c["effective_from"]:
        return False
    if c.get("effective_to") and due_date > c["effective_to"]:
        return False
    return True


def concession_amount(c: dict, gross: int) -> int:
    return min(gross, pct(gross, c["value"]) if c["type"] == "percent" else int(c["value"]))


def compute_discount(gross: int, head_id: str, due_date: str, concessions: list[dict]) -> tuple[int, list[dict]]:
    """Stackable concessions add up; a non-stackable one is used alone. The larger of the two options wins; never > gross."""
    lines = [{"concession_id": c.get("id"), "kind": c["kind"], "name": c["name"], "stackable": bool(c.get("stackable")),
              "amount": concession_amount(c, gross)} for c in concessions if concession_applies(c, head_id, due_date)]
    lines = [ln for ln in lines if ln["amount"] > 0]
    stack = [ln for ln in lines if ln["stackable"]]
    solo = max((ln for ln in lines if not ln["stackable"]), key=lambda ln: ln["amount"], default=None)
    stack_total = min(gross, sum(ln["amount"] for ln in stack))
    if solo and solo["amount"] > stack_total:
        return solo["amount"], [solo]
    return stack_total, stack


def sibling_concession(rule: dict, rank: int | None) -> dict | None:
    """Rule-based sibling concession for a child at `rank` (1 = first child in the school's chosen order)."""
    if not rule.get("enabled") or rank is None or rank < int(rule.get("eligible_from_rank") or 2) or not rule.get("value"):
        return None
    return {"id": None, "kind": "sibling", "name": f"Sibling discount (child {rank})", "type": rule["type"], "value": rule["value"],
            "fee_head_ids": rule.get("fee_head_ids") or [], "stackable": bool(rule.get("stackable")), "status": "approved"}


async def sibling_ranks(db, tid: str, yid: str, rule: dict, student_ids: list[str]) -> dict[str, int]:
    """Rank each requested student within their family by date of birth, per the school's sibling rule."""
    if not rule.get("enabled"):
        return {}
    studs = {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "_id": {"$in": [ObjectId(x) for x in student_ids]}}).to_list(20000)}
    fam_of: dict[str, str] = {}
    if rule.get("family_basis") == "fee_guardian":
        links = await db.student_guardians.find({"tenant_id": tid, "has_fee_responsibility": True}).to_list(50000)
        g_of = {}
        for ln in sorted(links, key=lambda x: (not x.get("is_primary"), x.get("guardian_id"))):
            g_of.setdefault(ln["student_id"], ln["guardian_id"])
        groups: dict[str, list[str]] = {}
        for s, g in g_of.items():
            groups.setdefault(g, []).append(s)
        for sid in student_ids:
            if sid in g_of:
                fam_of[sid] = "g:" + g_of[sid]
        members = {k: v for k, v in groups.items()}
        member_ids = {sid for v in members.values() for sid in v}
        pool = {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "_id": {"$in": [ObjectId(x) for x in member_ids]}}).to_list(50000)}
        fam_members = {"g:" + k: [pool[x] for x in v if x in pool] for k, v in members.items()}
    else:
        fids = {s.get("family_id") for s in studs.values() if s.get("family_id")}
        for sid, s in studs.items():
            if s.get("family_id"):
                fam_of[sid] = s["family_id"]
        fam_members = {}
        for s in await db.students.find({"tenant_id": tid, "family_id": {"$in": list(fids)}}).to_list(50000):
            fam_members.setdefault(s["family_id"], []).append(s)
    enrolled = None
    if rule.get("same_academic_year", True):
        enrolled = set(await year_enrollments(db, tid, yid))
    ranks = {}
    for sid, fam in fam_of.items():
        kids = [k for k in fam_members.get(fam, [])
                if (not rule.get("require_active", True) or k.get("status") == "ACTIVE")
                and (enrolled is None or str(k["_id"]) in enrolled)]
        if len(kids) < 2:
            continue
        dated = sorted([k for k in kids if k.get("date_of_birth")], key=lambda k: (k["date_of_birth"], str(k["_id"])),
                       reverse=rule.get("order") == "youngest_first")
        kids = dated + sorted([k for k in kids if not k.get("date_of_birth")], key=lambda k: str(k["_id"]))
        ids = [str(k["_id"]) for k in kids]
        if sid in ids:
            ranks[sid] = ids.index(sid) + 1
    return ranks


# ---------------- late fees ----------------
def late_fee_target(rule: dict | None, demand: dict, as_of: str) -> int:
    if not rule or not rule.get("enabled"):
        return 0
    base_due = demand["gross"] - demand["discount"] + demand.get("adjustment_total", 0)
    if base_due - demand["paid"] <= 0:
        return 0
    late_days = (parse_date(as_of) - parse_date(demand["due_date"])).days - int(rule.get("grace_days") or 0)
    if late_days <= 0:
        return 0
    v = rule.get("value") or 0
    target = {"flat": int(v), "percent": pct(max(base_due, 0), v), "per_day": int(v) * late_days}.get(rule.get("type"), 0)
    if rule.get("cap") is not None:
        target = min(target, int(rule["cap"]))
    return max(target, 0)


# ---------------- demands + ledger ----------------
def demand_status(d: dict) -> str:
    if d["outstanding"] > 0:
        return "partially_paid" if d["paid"] > 0 else "due"
    return "paid" if d["paid"] > 0 else "waived"


async def refresh_status(db, demand_id) -> dict:
    d = await db.fee_demands.find_one({"_id": demand_id})
    st = demand_status(d)
    if st != d.get("status"):
        await db.fee_demands.update_one({"_id": demand_id}, {"$set": {"status": st}})
        d["status"] = st
    return d


async def school_today(db, tid: str) -> str:
    """Today's date in the school's timezone (tenant.timezone, default UTC)."""
    from zoneinfo import ZoneInfo
    t = await db.tenants.find_one({"_id": oid(tid)}, {"timezone": 1}) or {}
    try:
        tz = ZoneInfo(t.get("timezone") or "UTC")
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).date().isoformat()


async def get_settings(db, tid: str) -> dict:
    s = await db.fee_settings.find_one({"tenant_id": tid}) or {}
    return {"currency": s.get("currency"), "currency_locked": bool(s.get("currency_locked")),
            "approval_threshold": s.get("approval_threshold"), "approver_roles": s.get("approver_roles") or DEFAULT_APPROVER_ROLES,
            "receipt_prefix": s.get("receipt_prefix") or "RCPT", "default_late_fee": s.get("default_late_fee"),
            "sibling": {**DEFAULT_SIBLING, **(s.get("sibling") or {})}, "updated_at": s.get("updated_at"),
            "mid_session": {**DEFAULT_MID_SESSION, **(s.get("mid_session") or {})}}


DEFAULT_MID_SESSION = {"default_policy": "full_year", "proration_basis": "calendar_months", "joining_month": "full", "one_time": "charge",
                       "exceptions_enabled": False, "exception_approval": "approver"}


def needs_approval(st: dict, amount: int) -> bool:
    t = st.get("approval_threshold")
    return t is None or amount > int(t)


def assert_approver(st: dict, user: dict, requested_by: str | None, what: str) -> None:
    if user.get("role") not in st["approver_roles"]:
        err(403, "not_an_approver", f"Your role cannot approve {what}. Approver roles: {', '.join(st['approver_roles'])}")
    if requested_by and requested_by == user["id"]:
        err(403, "same_person", f"The person who requested this {what} cannot approve it")



def money(amount: int, currency: str | None) -> str:
    dp = CURRENCIES.get(currency or "", 2)
    v = Decimal(amount) / (Decimal(10) ** dp)
    return f"{currency or ''} {v:,.{dp}f}".strip()


def head_applies(head: dict, enrollment: dict) -> bool:
    if head.get("applicable_student_ids") and enrollment["student_id"] not in head["applicable_student_ids"]:
        return False
    if head.get("applicable_class_ids") and enrollment.get("class_id") not in head["applicable_class_ids"]:
        return False
    return True


MATCH_ISSUES = {
    "ambiguous_year": "More than one academic year has this enrollment's year name",
    "class_unmatched": "No class in this academic year has the enrollment's class name",
    "class_ambiguous": "More than one class in this academic year has the enrollment's class name",
    "class_not_in_year": "The linked class does not belong to this academic year",
    "section_unmatched": "The class has no section with the enrollment's section name",
    "section_ambiguous": "The class has more than one section with the enrollment's section name",
    "section_missing": "The class has sections but the enrollment names none",
    "section_not_in_class": "The linked section does not belong to the enrollment's class",
    "multiple_enrollments": "The student has more than one active enrollment in this academic year",
}


def _norm(s) -> str:
    return " ".join(str(s or "").split()).lower()


async def year_enrollments(db, tid: str, yid: str, student_ids: list[str] | None = None, active_only: bool = True) -> dict[str, dict]:
    """Enrollments for an academic year keyed by student_id, matched by year id or (older records) year name.

    Records that predate the academic FKs are linked to a class/section by name only when exactly one candidate exists.
    Anything unmatched or ambiguous is returned with `match_issues` (and no class/section id) so callers never guess.
    """
    year = await db.academic_years.find_one({"_id": oid(yid), "tenant_id": tid})
    if not year:
        err(404, "not_found", "Academic year not found")
    q = {"tenant_id": tid, "$or": [{"academic_year_id": yid}, {"academic_year_id": None, "academic_year": year["name"]}]}
    if active_only:
        q["enrollment_status"] = "active"
    if student_ids is not None:
        q["student_id"] = {"$in": list(student_ids)}
    rows = await db.student_enrollments.find(q).sort("_id", 1).to_list(50000)
    same_name_years = await db.academic_years.count_documents({"tenant_id": tid, "name": year["name"]})
    classes: dict[str, list[str]] = {}
    class_ids = set()
    for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).to_list(2000):
        classes.setdefault(_norm(c["name"]), []).append(str(c["_id"])); class_ids.add(str(c["_id"]))
    sections: dict[tuple, list[str]] = {}
    section_class: dict[str, str] = {}
    for s in await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).to_list(5000):
        sections.setdefault((s["class_id"], _norm(s["name"])), []).append(str(s["_id"])); section_class[str(s["_id"])] = s["class_id"]
    has_sections = set(section_class.values())
    by_student: dict[str, list[dict]] = {}
    for e in rows:
        issues = []
        if not e.get("academic_year_id") and same_name_years > 1:
            issues.append("ambiguous_year")
        cid = e.get("class_id")
        if cid and cid not in class_ids:
            issues.append("class_not_in_year"); cid = None
        elif not cid:
            cands = classes.get(_norm(e.get("class_name")), [])
            if len(cands) == 1:
                cid = cands[0]
            else:
                issues.append("class_ambiguous" if cands else "class_unmatched")
        sec = e.get("section_id")
        if cid and sec and section_class.get(sec) != cid:
            issues.append("section_not_in_class"); sec = None
        elif cid and not sec:
            name = _norm(e.get("section"))
            cands = sections.get((cid, name), []) if name else []
            if len(cands) == 1:
                sec = cands[0]
            elif len(cands) > 1:
                issues.append("section_ambiguous")
            elif name:
                issues.append("section_unmatched")
            elif cid in has_sections:
                issues.append("section_missing")
        e["match_source"] = "linked" if e.get("class_id") and not issues else "name_match"
        e["class_id"], e["section_id"] = (cid, sec) if not issues else (None, None)
        e["match_issues"] = issues
        by_student.setdefault(e["student_id"], []).append(e)
    out = {}
    for sid, es in by_student.items():
        active = [e for e in es if e.get("enrollment_status") == "active"]
        pick = (active or es)[-1]
        if len(active) > 1:
            pick["match_issues"] = pick["match_issues"] + ["multiple_enrollments"]
            pick["class_id"] = pick["section_id"] = None
            pick["duplicate_enrollment_ids"] = [str(e["_id"]) for e in active]
        out[sid] = pick
    return out


async def expected_items(db, tid: str, yid: str, student_ids: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Every (student, fee head, billing period) the school's setup says should be billed this year.

    Returns (items, skipped). Item: student_id, enrollment, head, source, source_id, period{key,label,due_date,start,end}, gross,
    and `mid_session` (policy, source, formula...) when a mid-session policy changed or confirmed the amount.
    Skipped also carries `mid_session_excluded` periods and `joining_date_unconfirmed` review flags.
    """
    from app.services import fee_midsession as M
    year = await db.academic_years.find_one({"_id": oid(yid), "tenant_id": tid})
    if not year:
        err(404, "not_found", "Academic year not found")
    enrolls = await year_enrollments(db, tid, yid, student_ids)
    heads = {str(h["_id"]): h for h in await db.fee_heads.find({"tenant_id": tid}).to_list(2000)}
    fst = await get_settings(db, tid)
    cfg = fst["mid_session"]
    excs = {}
    if cfg["exceptions_enabled"]:
        for x in await db.fee_mid_session_exceptions.find({"tenant_id": tid, "academic_year_id": yid, "status": "approved",
                                                            "student_id": {"$in": list(enrolls)}}).to_list(20000):
            excs[(x["student_id"], x.get("fee_head_id"))] = x
    items, skipped, flagged = [], [], set()

    def add(enr, head, source, source_id, periods, amount, extra=None, item=None):
        sid, hid = enr["student_id"], str(head["_id"])
        eff, freq = M.effective_date(enr, year), (item or {}).get("frequency") or head["frequency"]
        if not eff and M.needs_review(enr, year) and sid not in flagged:
            flagged.add(sid)
            skipped.append({"student_id": sid, "enrollment_id": str(enr["_id"]), "reason": "joining_date_unconfirmed",
                            "recorded_start": str(enr.get("start_date"))[:10],
                            "message": "Enrollment record starts after the year began but has no joining date; billed on the normal schedule"})
        policy = src = None
        if eff and source == "structure":
            if freq == "one_time":
                policy, src = ("full_year" if cfg["one_time"] == "charge" else "skip"), "one_time"
            else:
                exc = excs.get((sid, hid)) or excs.get((sid, None))
                policy, src = M.resolve(cfg, head, item, exc)
        for p in periods:
            gross = int(p.get("amount", amount))
            if gross <= 0:
                continue
            ms = None
            if policy == "skip":
                ms = {"policy": "skip", "original": gross, "amount": 0, "reduction": gross, "effective_date": eff.isoformat(),
                      "rule": "One-time fee not billed to mid-session joiners (school setting)", "formula": "excluded"}
            elif policy:
                ms = M.charge(policy, cfg, freq, p, gross, eff, fst["currency"])
            if ms:
                ms.update({"source": src, "source_label": M.SOURCES[src], "policy_label": M.LABELS.get(ms["policy"], "Not billed"),
                           "exception_id": str(exc["_id"]) if src == "student_exception" else None})
                if ms["amount"] <= 0:
                    skipped.append({"student_id": sid, "fee_head_id": hid, "reason": "mid_session_excluded", "period": p, "mid_session": ms,
                                    "fee_head_name": head["name"]})
                    continue
                gross = ms["amount"]
            items.append({"student_id": sid, "enrollment": enr, "head": head, "source": source,
                          "source_id": source_id, "period": p, "gross": gross, "mid_session": ms, **(extra or {})})

    aq = {"tenant_id": tid, "academic_year_id": yid, "status": "active", "student_id": {"$in": list(enrolls)}}
    assigns = await db.fee_assignments.find(aq).to_list(50000)
    structs = {str(s["_id"]): s for s in await db.fee_structures.find(
        {"tenant_id": tid, "_id": {"$in": list({oid(a["structure_id"]) for a in assigns})}}).to_list(2000)}
    for sid, enr in enrolls.items():
        if enr["match_issues"]:
            skipped.append({"student_id": sid, "enrollment_id": str(enr["_id"]), "reason": "enrollment_needs_mapping",
                            "issues": enr["match_issues"], "message": "; ".join(MATCH_ISSUES[i] for i in enr["match_issues"])})
    for a in assigns:
        st, enr = structs.get(a["structure_id"]), enrolls[a["student_id"]]
        if not st or st.get("status") != "active" or enr["match_issues"]:
            continue
        for it in st.get("items", []):
            head = heads.get(it["fee_head_id"])
            if not head or not head.get("is_active", True):
                skipped.append({"student_id": a["student_id"], "fee_head_id": it["fee_head_id"], "reason": "fee_head_inactive"})
                continue
            if not head_applies(head, enr):
                continue
            freq = it.get("frequency") or head["frequency"]
            periods = schedule_periods(freq, year["start_date"], year["end_date"], it.get("due_day") or head.get("due_day") or 10,
                                       it.get("custom_schedule") or head.get("custom_schedule"))
            add(enr, head, "structure", a["structure_id"], periods, it["amount"], item=it)
    subs = await db.fee_transport_subscriptions.find({"tenant_id": tid, "academic_year_id": yid, "status": "active",
                                                      "student_id": {"$in": list(enrolls)}}).to_list(50000)
    for s in subs:
        if enrolls[s["student_id"]]["match_issues"]:
            continue
        head = heads.get(s["fee_head_id"])
        if not head or not head.get("is_active", True):
            skipped.append({"student_id": s["student_id"], "fee_head_id": s["fee_head_id"], "reason": "fee_head_inactive"})
            continue
        periods = schedule_periods(head["frequency"], year["start_date"], year["end_date"], head.get("due_day") or 10, head.get("custom_schedule"))
        periods = [p for p in periods if p["due_date"] >= s["start_date"] and (not s.get("end_date") or p["due_date"] <= s["end_date"])]
        add(enrolls[s["student_id"]], head, "transport", str(s["_id"]), periods, s["amount"],
            {"service": {"route_id": s["route_id"], "route_name": s.get("route_name"), "stop_name": s["stop_name"]}})
    return items, skipped
