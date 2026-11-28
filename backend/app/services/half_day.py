"""Half-day teaching cutoffs from the working-day policy: half_day_last_period = {weekday: last teaching period_no}."""
from app.models.academic import WEEKDAYS

DAY_NAMES = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
             "sat": "Saturday", "sun": "Sunday"}


def half_days(pol: dict) -> list[str]:
    working = set(pol.get("working_days") or []) - set(pol.get("weekly_off") or [])
    return [d for d in WEEKDAYS if d in (pol.get("half_days") or []) and d in working]


def cutoffs(pol: dict) -> dict[str, int]:
    raw = pol.get("half_day_last_period") or {}
    return {d: int(raw[d]) for d in half_days(pol)
            if isinstance(raw.get(d), int) and not isinstance(raw.get(d), bool) and raw[d] > 0}


def missing(pol: dict) -> list[str]:
    c = cutoffs(pol)
    return [d for d in half_days(pol) if d not in c]


def closed(cut: dict, day: str, pno) -> bool:
    c = cut.get(day)
    return c is not None and int(pno) > c


def missing_message(days: list[str]) -> str:
    names = ", ".join(DAY_NAMES.get(d, d) for d in days)
    return (f"{names} {'is' if len(days) == 1 else 'are'} marked as a half-day but no last teaching period is set. "
            "Go to Academic → School calendar and choose the last teaching period for each half-day.")


def keep_open(slots: list[dict], pol: dict) -> list[dict]:
    """Drop slots that fall after a half-day cutoff or on an unconfigured half-day (never treated as teaching)."""
    cut, miss = cutoffs(pol), set(missing(pol))
    return [s for s in slots if s.get("weekday") not in miss and not closed(cut, s.get("weekday"), s.get("period_no") or 0)]
