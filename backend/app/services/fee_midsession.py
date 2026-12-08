"""Mid-session admission billing: which policy applies to a fee line and what it charges for each billing period.

Policies (per period of the fee head's own schedule; E = the enrollment's effective joining date):
  full_year   - every scheduled period is charged in full.
  next_period - periods that started before E are excluded; periods starting on/after E are charged in full.
  prorate     - periods that ended before E are excluded, periods starting on/after E are charged in full, and the
                period in progress on E is reduced:
                  basis "installments"     -> the in-progress installment is charged in full (remaining installments);
                  basis "calendar_months"  -> amount x (months of the period left from E) / (months in the period),
                                              where the joining month counts as 1 ("full"), 0 ("skip") or
                                              (days from E to month end) / (days in that month) ("days").
                Custom schedules always use the installments basis. Results are rounded half-up to the minor unit.
Precedence: approved student exception > fee-structure item override > fee-head override > school default.
One-time heads are never prorated: settings.one_time is "charge" (bill once in full) or "skip" (not billed to mid-session joiners).
"""
import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from app.services import fees as F

POLICIES = ("full_year", "next_period", "prorate")
LABELS = {"full_year": "Full academic-year charge", "next_period": "Start from next billing period", "prorate": "Prorate from joining date"}
SOURCES = {"student_exception": "Student exception", "structure_item": "Fee structure item override", "fee_head": "Fee head override",
           "school_default": "School default", "one_time": "One-time fee rule"}


def round_minor(x: Fraction) -> int:
    return int((Decimal(x.numerator) / Decimal(x.denominator)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def effective_date(enr: dict, year: dict) -> date | None:
    """The staff-entered joining date when it is after the academic year's start; otherwise None (regular student)."""
    v = enr.get("fee_joining_date")
    if not v:
        return None
    d = F.parse_date(v)
    return d if d > F.parse_date(year["start_date"]) else None


def needs_review(enr: dict, year: dict) -> bool:
    """No joining date recorded, but the enrollment record itself starts after the year began: billed normally, flagged."""
    rec = str(enr.get("start_date") or "")[:10]
    return not enr.get("fee_joining_date") and bool(rec) and rec > year["start_date"]


def resolve(cfg: dict, head: dict, item: dict | None, exc: dict | None) -> tuple[str, str]:
    if exc:
        return exc["policy"], "student_exception"
    if item and item.get("mid_session_policy"):
        return item["mid_session_policy"], "structure_item"
    if head.get("mid_session_policy"):
        return head["mid_session_policy"], "fee_head"
    return cfg["default_policy"], "school_default"


def _frac(x: Fraction) -> str:
    whole, rest = divmod(x.numerator, x.denominator)
    if not rest:
        return str(whole)
    return f"{whole} + {rest}/{x.denominator}" if whole else f"{rest}/{x.denominator}"


def charge(policy: str, cfg: dict, freq: str, period: dict, gross: int, eff: date, currency: str | None) -> dict:
    """Amount for one period under a policy, with a human-readable rule and formula (the same numbers are issued)."""
    ps, pe = F.parse_date(period["start"]), F.parse_date(period["end"])
    m = lambda v: F.money(v, currency)
    out = {"policy": policy, "original": gross, "period_start": ps.isoformat(), "period_end": pe.isoformat(), "effective_date": eff.isoformat()}

    def res(amount, rule, formula=None):
        return {**out, "amount": amount, "reduction": gross - amount, "rule": rule, "formula": formula or (m(amount) if amount else "excluded")}

    if policy == "full_year":
        return res(gross, "Full charge, including periods before the joining date")
    if policy == "next_period":
        if ps >= eff:
            return res(gross, "Period starts on or after the joining date")
        return res(0, f"Period started {ps} before the joining date; billing starts with this fee head's next scheduled period")
    if pe < eff:
        return res(0, f"Period ended {pe}, before the joining date")
    if ps >= eff:
        return res(gross, "Whole period is after the joining date")
    if cfg["proration_basis"] == "installments" or freq == "custom":
        return res(gross, "Remaining installment: the installment in progress on the joining date is charged in full")
    months, n, join_part = [], Fraction(0), None
    y, mo = ps.year, ps.month
    while (y, mo) <= (pe.year, pe.month):
        ms, me = max(date(y, mo, 1), ps), min(date(y, mo, calendar.monthrange(y, mo)[1]), pe)
        months.append((y, mo))
        if ms >= eff:
            n += 1
        elif me >= eff:
            jm = cfg["joining_month"]
            join_part = Fraction(1) if jm == "full" else Fraction(0) if jm == "skip" else Fraction((me - eff).days + 1, (me - ms).days + 1)
            n += join_part
        mo += 1
        if mo == 13:
            y, mo = y + 1, 1
    total = len(months)
    amount = round_minor(Fraction(gross) * n / total)
    how = {"full": "joining month charged in full", "skip": "joining month not charged", "days": "joining month prorated by days"}[cfg["joining_month"]]
    formula = f"{m(gross)} \u00d7 {_frac(n)}/{total} months = {m(amount)}"
    return res(amount, f"Calendar months remaining in the period ({how})", formula)
