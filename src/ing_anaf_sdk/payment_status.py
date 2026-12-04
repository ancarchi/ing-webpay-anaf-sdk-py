"""ING WebPay status classification; only code 2 is paid."""
from types import MappingProxyType
from typing import Literal

PaymentVerdict = Literal["paid", "unpaid"]
PaymentOutcome = Literal["paid", "failed", "pending"]

ORDER_STATUS_LABELS = MappingProxyType({
    0: "Registered but unpaid", 1: "Preauthorized", 2: "Authorized",
    3: "Cancelled", 4: "Reversed", 5: "Authentication in progress", 6: "Rejected",
})
PAID_ORDER_STATUS = 2


def _status(value: object) -> int | None:
    if type(value) in (int, float) and value in range(7):
        return int(value)
    if type(value) is str and len(value) == 1 and value in "0123456":
        return int(value)
    return None


def payment_verdict(order_status: object) -> PaymentVerdict:
    return "paid" if _status(order_status) == 2 else "unpaid"


def order_status_label(order_status: object) -> str:
    return ORDER_STATUS_LABELS.get(_status(order_status), "Unknown")


def classify_payment_outcome(order_status: object) -> PaymentOutcome:
    value = _status(order_status)
    return "paid" if value == 2 else "failed" if value in (3, 4, 6) else "pending"
