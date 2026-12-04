"""Combined basic/extended capture evidence and authorized, at-most-once capture."""
from __future__ import annotations
from collections.abc import Mapping,Callable,Awaitable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal,NotRequired
from .ing_client import OrderStatus
from .extended_status import ExpectedExtendedPayment
import re
from .extended_status import verify_extended_payment_status
from .ing_webpay_status_matcher import create_ing_webpay_status_matcher,bounded_id,safe_integer

class _ExpectedCombinedPayment(ExpectedExtendedPayment):
    externalOrderId: str

class CombinedIngPaymentEvidence(TypedDict):
    expected: _ExpectedCombinedPayment
    extended: OrderStatus
    basic: NotRequired[object]

class _CombinedVerified(TypedDict):
    kind: Literal["verified"]
    captureEvidence: Literal["extended","basic"]

class _CombinedReview(TypedDict):
    kind: Literal["review_required"]
    reason: str

CombinedIngPaymentOutcome = _CombinedVerified | _CombinedReview

class CaptureIdentity(ExpectedExtendedPayment):
    accountScope: str
    externalOrderId: str

CaptureOutcome = Literal["verified","manual_review","not_authorized"]

class _CaptureResult(TypedDict):
    kind: CaptureOutcome

def _review(reason: str)->_CombinedReview:
    return {"kind":"review_required","reason":reason}

def _number_equal(value: object,expected: object)->bool:
    return type(value) in (int,float) and type(expected) in (int,float) and value==expected

def verify_combined_ing_payment(input: Mapping[str,Any])->CombinedIngPaymentOutcome:
    if type(input) not in (dict,MappingProxyType) or any(type(k) is not str for k in input):
        return _review("invalid_evidence")
    input=dict(input)
    expected=input.get("expected")
    extended=input.get("extended")
    if type(expected) not in (dict,MappingProxyType) or type(extended) not in (dict,MappingProxyType):
        return _review("invalid_evidence")
    if any(type(k) is not str for k in expected) or any(type(k) is not str for k in extended):
        return _review("invalid_evidence")
    expected,extended=dict(expected),dict(extended)
    if type(expected.get("currency")) is not str or expected["currency"] not in ("RON","EUR"):
        return _review("invalid_evidence")
    if not bounded_id(expected.get("externalOrderId")):
        return _review("invalid_external_order")
    if not _number_equal(extended.get("orderStatus"),2):
        return _review("not_authorized")
    if type(expected.get("orderNumber")) is not str or not expected["orderNumber"] or type(extended.get("orderNumber")) is not str or extended["orderNumber"]!=expected["orderNumber"]:
        return _review("order_mismatch")
    amount=expected.get("amountMinor")
    if not safe_integer(amount) or amount<=0 or not _number_equal(extended.get("amountMinor"),amount):
        return _review("amount_mismatch")
    if type(extended.get("currency")) is not str or extended["currency"]!=expected["currency"]:
        return _review("currency_mismatch")
    for field,reason in (("bindingId","binding_mismatch"),("recurrenceId","recurrence_mismatch"),("clientId","client_mismatch")):
        if field in expected and type(expected[field]) is not str:
            return _review("invalid_evidence")
        if expected.get(field) and (type(extended.get(field)) is not str or extended[field]!=expected[field]):
            return _review(reason)
    extended_only=verify_extended_payment_status(extended,expected)
    if extended_only["kind"]=="review_required" and extended_only.get("reason")!="deposit_unverified":
        return extended_only
    if verify_extended_payment_status({**extended,"depositAmountMinor":amount},expected)["kind"]!="verified":
        return _review("invalid_evidence")
    # Explicit null or malformed deposit is contradictory, not omitted evidence.
    if "depositAmountMinor" in extended and not _number_equal(extended["depositAmountMinor"],amount):
        return _review("deposit_unverified")
    if "basic" not in input:
        return {"kind":"verified","captureEvidence":"extended"} if extended_only["kind"]=="verified" else _review("deposit_unverified")
    result=create_ing_webpay_status_matcher().match({"expected":{k:expected[k] for k in ("externalOrderId","amountMinor","currency")},"response":input["basic"]})
    if result["status"]!="matched_success":
        return _review("basic_"+result["status"])
    if result["observation"]["providerOrderNumber"]!=expected["orderNumber"]:
        return _review("basic_order_mismatch")
    return {"kind":"verified","captureEvidence":"extended" if extended_only["kind"]=="verified" else "basic"}

class CaptureStore(Protocol):
    async def begin(self,input: Mapping[str,Any])->Literal["started","existing","conflict"]: ...
    async def record_verified(self,input: Mapping[str,Any],evidence: Mapping[str,Any])->bool: ...
    async def mark_unknown(self,input: Mapping[str,Any])->None: ...

class CaptureRequest(TypedDict):
    orderId: str
    amountMinor: int

class CaptureTransport(Protocol):
    async def status(self,order_id: str)->Mapping[str,Any]: ...
    async def capture(self,input: CaptureRequest)->None: ...

@dataclass(frozen=True,slots=True)
class CapturePorts:
    authorize: Callable[[Mapping[str,Any]],Awaitable[bool]]
    store: CaptureStore
    transport: CaptureTransport

def _id(value: object,pattern: str)->bool:
    return type(value) is str and re.fullmatch(pattern,value) is not None

async def ensure_authorized_capture(input: Mapping[str,Any],ports: CapturePorts)->_CaptureResult:
    review={"kind":"manual_review"}
    if type(input) not in (dict,MappingProxyType) or any(type(k) is not str for k in input):
        return review
    input=dict(input)
    if not _id(input.get("accountScope"),r"[A-Za-z0-9._:@-]{1,128}") or not _id(input.get("externalOrderId"),r"[A-Za-z0-9._-]{1,64}") or not _id(input.get("orderNumber"),r"[A-Za-z0-9._:@-]{1,128}") or not safe_integer(input.get("amountMinor")) or input["amountMinor"]<=0 or type(input.get("currency")) is not str or input["currency"] not in ("RON","EUR"):
        return review
    order=MappingProxyType({k:input[k] for k in ("accountScope","externalOrderId","orderNumber","amountMinor","currency","bindingId","recurrenceId","clientId") if k in input})
    if verify_extended_payment_status({**order,"orderStatus":2,"depositAmountMinor":order["amountMinor"]},order)["kind"]!="verified":
        return review
    async def observe()->Mapping[str,Any]:
        raw=await ports.transport.status(order["externalOrderId"])
        if type(raw) not in (dict,MappingProxyType) or any(type(k) is not str for k in raw):
            raise ValueError("Invalid capture evidence")
        return MappingProxyType(dict(raw))
    async def persist(evidence: Mapping[str,Any])->_CaptureResult:
        if verify_extended_payment_status(evidence,order)["kind"]!="verified":
            return review
        return {"kind":"verified"} if await ports.store.record_verified(order,evidence) is True else review
    started=False
    try:
        if await ports.authorize(order) is not True:
            return {"kind":"not_authorized"}
        before=await observe()
        if _number_equal(before.get("orderStatus"),2):
            return await persist(before)
        if not _number_equal(before.get("orderStatus"),1) or ("depositAmountMinor" in before and not _number_equal(before["depositAmountMinor"],0)):
            return review
        if verify_extended_payment_status({**before,"orderStatus":2,"depositAmountMinor":order["amountMinor"]},order)["kind"]!="verified":
            return review
        ack=await ports.store.begin(order)
        if type(ack) is not str or ack!="started":
            return review
        started=True
        await ports.transport.capture({"orderId":order["externalOrderId"],"amountMinor":order["amountMinor"]})
        result=await persist(await observe())
        if result["kind"]=="verified":
            return result
    except Exception:
        pass
    if started:
        try:
            await ports.store.mark_unknown(order)
        except Exception:
            pass
    return review
