"""Bounded structural depth and duplicate decoded-key rejection."""
import json
import math
from typing import Any


def parse_strict_provider_json(text: str) -> Any:
    def invalid(*_args: object) -> None:
        raise ValueError("Invalid or ambiguous provider JSON")

    if type(text) is not str:
        invalid()

    def finite_float(token: str) -> float:
        number = float(token)
        if not math.isfinite(number):
            invalid()
        return number

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                invalid()
            result[key] = value
        return result

    # Reject pathological depth before invoking the standard decoder.
    depth = 0
    quoted = escaped = False
    for ch in text:
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch in "[{":
            depth += 1
            if depth > 65:
                invalid()
        elif ch in "]}":
            depth -= 1
    try:
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite_float)
    except (ValueError, RecursionError):
        raise ValueError("Invalid or ambiguous provider JSON") from None
    stack = [(result, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > 64:
            invalid()
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
    return result
