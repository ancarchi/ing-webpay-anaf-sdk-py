"""Authorized refunds with durable execution markers; acceptance is not settlement."""
from __future__ import annotations
from collections.abc import Mapping,Awaitable,Callable
from types import MappingProxyType
from typing import TypedDict,Literal,Protocol,Any
import re

class RefundRequest(TypedDict):
    refundId: str
    providerOrderId: str
    amountMinor: int
    currency: Literal["RON","EUR"]
    reason: str

class RefundOutcome(TypedDict):
    kind: Literal["not_authorized","manual_review","already_recorded","succeeded"]

class _ReservedRefund(TypedDict):
    kind: Literal["reserved"]

class _ExistingRefund(TypedDict):
    kind: Literal["existing"]
    state: Literal["processing","succeeded","manual_review"]

RefundReservation = _ReservedRefund | _ExistingRefund

class ConfirmedRefundReceipt(TypedDict):
    confirmedReference: str

class RefundStore(Protocol):
    async def reserve(self,input: Mapping[str,Any])->RefundReservation: ...
    async def mark_executing(self,refund_id: str)->bool: ...
    async def mark_succeeded(self,refund_id: str,external_reference: str)->bool: ...
    async def mark_review(self,refund_id: str,reason: str)->None: ...

class AuthorizedRefundTransport(Protocol):
    async def refund(self,input: Mapping[str,Any])->ConfirmedRefundReceipt: ...

def _id(v: object,pattern: str)->bool:
    return type(v) is str and re.fullmatch(pattern,v) is not None

async def execute_authorized_refund(input: RefundRequest,*,authorize: Callable[[Mapping[str,Any]],Awaitable[bool]],store: RefundStore,transport: AuthorizedRefundTransport)->RefundOutcome:
    fields=("refundId","providerOrderId","amountMinor","currency","reason")
    if type(input) is not dict or any(type(k) is not str for k in input) or any(key not in input for key in fields):
        raise ValueError("Invalid refund request")
    request=MappingProxyType({key:input[key] for key in fields})
    amount=request["amountMinor"]
    reason=request["reason"]
    if (not _id(request["refundId"],r"[A-Za-z0-9._:-]{1,128}") or not _id(request["providerOrderId"],r"[A-Za-z0-9._-]{1,128}")
        or type(amount) not in (int,float) or not 0<amount<=9007199254740991 or int(amount)!=amount
        or type(request["currency"]) is not str or request["currency"] not in ("RON","EUR") or type(reason) is not str or not reason.strip()
        or len(reason.encode("utf-16-le",errors="surrogatepass"))//2>256 or re.search(r"[\x00-\x1f\x7f]",reason)):
        raise ValueError("Invalid refund request")
    if await authorize(request) is not True:
        return {"kind":"not_authorized"}
    try:
        reservation=await store.reserve(request)
    except Exception:
        return {"kind":"manual_review"}
    if type(reservation) is not dict or any(type(k) is not str for k in reservation) or type(reservation.get("kind")) is not str:
        return {"kind":"manual_review"}
    if reservation.get("kind")=="existing":
        return {"kind":"already_recorded"}
    if reservation.get("kind")!="reserved":
        return {"kind":"manual_review"}
    rid=request["refundId"]
    try:
        if await store.mark_executing(rid) is not True:
            return {"kind":"manual_review"}
    except Exception:
        return {"kind":"manual_review"}
    async def review(reason: str)->RefundOutcome:
        try:
            await store.mark_review(rid,reason)
        except Exception:
            pass
        return {"kind":"manual_review"}
    try:
        receipt=await transport.refund(request)
        reference=receipt.get("confirmedReference") if type(receipt) is dict and all(type(k) is str for k in receipt) else None
        if not _id(reference,r"[A-Za-z0-9._:-]{1,128}") or await store.mark_succeeded(rid,reference) is not True:
            return await review("refund_receipt_uncommitted")
        return {"kind":"succeeded"}
    except Exception:
        return await review("refund_outcome_unknown")
