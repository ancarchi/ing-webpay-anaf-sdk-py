"""Match authenticated extended ING status against immutable economic facts."""
from collections.abc import Mapping
from types import MappingProxyType
import re
from typing import Any,TypedDict,Literal,NotRequired


class ExpectedExtendedPayment(TypedDict):
    orderNumber: str
    amountMinor: int
    currency: Literal["RON","EUR"]
    bindingId: NotRequired[str]
    recurrenceId: NotRequired[str]
    clientId: NotRequired[str]

class _VerifiedExtendedPayment(TypedDict):
    kind: Literal["verified"]

class _ExtendedPaymentReview(TypedDict):
    kind: Literal["review_required"]
    reason: str

ExtendedPaymentVerification = _VerifiedExtendedPayment | _ExtendedPaymentReview

def _identifier(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) is not None


def _safe_positive(value: object) -> bool:
    return type(value) in (int, float) and 0 < value <= 9007199254740991 and int(value) == value


def verify_extended_payment_status(response: Mapping[str, Any], expected: Mapping[str, Any]) -> ExtendedPaymentVerification:
    def review(reason: str) -> _ExtendedPaymentReview:
        return {"kind": "review_required", "reason": reason}

    # Plain dictionaries and SDK-owned read-only snapshots are supported.
    # Do not compare arbitrary runtime objects using overloaded equality.
    if type(response) not in (dict,MappingProxyType) or type(expected) not in (dict,MappingProxyType):
        return review("invalid_evidence")
    if any(type(k) is not str for k in response) or any(type(k) is not str for k in expected):
        return review("invalid_evidence")
    response,expected=dict(response),dict(expected)
    if type(expected.get("currency")) is not str or expected["currency"] not in ("RON","EUR"):
        return review("invalid_evidence")
    order = expected.get("orderNumber")
    if not _identifier(order):
        return review("order_mismatch")
    for field in ("bindingId", "recurrenceId", "clientId"):
        if field in expected and not _identifier(expected[field]):
            return review("invalid_evidence")
    status = response.get("orderStatus")
    if type(status) not in (int, float) or status != 2:
        return review("not_authorized")
    if type(response.get("orderNumber")) is not str or response["orderNumber"] != order:
        return review("order_mismatch")
    amount = expected.get("amountMinor")
    received = response.get("amountMinor")
    if not _safe_positive(amount) or type(received) not in (int, float) or received != amount:
        return review("amount_mismatch")
    if type(response.get("currency")) is not str or response["currency"] != expected["currency"]:
        return review("currency_mismatch")
    deposit = response.get("depositAmountMinor")
    if type(deposit) not in (int, float) or deposit != amount:
        return review("deposit_unverified")
    for field, reason in (("bindingId", "binding_mismatch"), ("recurrenceId", "recurrence_mismatch"), ("clientId", "customer_mismatch")):
        if field in expected and (type(response.get(field)) is not str or response[field] != expected[field]):
            return review(reason)
    return {"kind": "verified"}
