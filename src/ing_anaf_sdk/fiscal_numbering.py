"""Invoice sequence allocation; the host MUST provide a durable atomic store."""
import re
from typing import Protocol, TypedDict


class FiscalSequenceRequest(TypedDict):
    series: str
    year: int


class FiscalSequenceStore(Protocol):
    async def next(self, request: FiscalSequenceRequest) -> int: ...


async def allocate_fiscal_number(store: FiscalSequenceStore, series: str, year: int) -> str:
    if type(series) is not str:
        raise ValueError("Invalid fiscal invoice numbering parameters")
    normalized = series.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{1,16}", normalized) or type(year) not in (int, float) or not 2000 <= year <= 9999 or int(year) != year:
        raise ValueError("Invalid fiscal invoice numbering parameters")
    value = await store.next({"series": normalized, "year": int(year)})
    if type(value) not in (int, float) or not 1 <= value <= 999_999_999 or int(value) != value:
        raise ValueError("Invalid persistent sequence value")
    return f"{normalized}-{int(year)}-{int(value):06d}"
