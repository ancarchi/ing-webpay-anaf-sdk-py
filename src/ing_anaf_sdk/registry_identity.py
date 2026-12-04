"""Structural ONRC/EUID parsing only; no authenticity or conversion claim."""
import re
from typing import Literal, TypedDict


TradeRegisterFormat = Literal["legacy", "modern"] | None


class RegistryIdentifiers(TypedDict):
    tradeRegisterNumber: str | None
    tradeRegisterFormat: TradeRegisterFormat
    euid: str | None


def parse_registry_identifiers(raw: object) -> RegistryIdentifiers:
    empty: RegistryIdentifiers = {"tradeRegisterNumber": None, "tradeRegisterFormat": None, "euid": None}
    if type(raw) is not str or len(raw)>256:
        return empty
    value = raw.strip().upper()
    if not value or len(value) > 64:
        return empty
    has_euid = value.startswith("ROONRC.")
    number = value[7:] if has_euid else value
    legacy = re.fullmatch(r"[JFC][0-9]{1,2}/[0-9]{1,6}/[0-9]{4}", number)
    modern = re.fullmatch(r"[JFC][0-9]{13}", number)
    if not legacy and not modern:
        return empty
    return {"tradeRegisterNumber": number, "tradeRegisterFormat": "legacy" if legacy else "modern", "euid": value if has_euid else None}
