"""Calendar-based deadlines. Applicable policy is supplied by the host."""
from datetime import date, timedelta
import re
from collections.abc import Sequence


def _parse(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Invalid fiscal calendar date")
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid fiscal calendar date") from None
    if result.year < 2000:
        raise ValueError("Invalid fiscal calendar date")
    return result


def calculate_fiscal_due_date(*, issue_date: str, days: int, basis: str,
                              holidays: Sequence[str] | None = None) -> str:
    if type(days) not in (int, float) or not 1 <= days <= 366 or int(days) != days or basis not in ("calendar", "business"):
        raise ValueError("Invalid fiscal deadline policy")
    if basis == "business" and not isinstance(holidays, (list, tuple)):
        raise ValueError("Explicit holiday calendar required")
    if holidays is not None and (not isinstance(holidays, (list, tuple)) or len(holidays) > 3660):
        raise ValueError("Invalid holiday calendar")
    excluded = {_parse(x) for x in (holidays or ())}
    current = _parse(issue_date)
    remaining = int(days)
    try:
        for _ in range(5000):
            if not remaining:
                return current.isoformat()
            current += timedelta(days=1)
            if basis == "calendar" or (current.weekday() < 5 and current not in excluded):
                remaining -= 1
    except OverflowError:
        raise ValueError("Fiscal deadline outside supported range") from None
    if remaining:
        raise ValueError("Fiscal deadline outside supported range")
    return current.isoformat()
