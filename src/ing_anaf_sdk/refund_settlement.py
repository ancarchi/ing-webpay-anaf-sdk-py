"""Separate refund dispatch acceptance from independent settlement and lost-response recovery."""
from __future__ import annotations
from collections.abc import Mapping,Callable,Awaitable
from datetime import datetime
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal
import re,hashlib,json
from .refund_lifecycle import RefundRequest
from .ing_webpay_status_matcher import safe_integer

class RefundSettlementIdentity(RefundRequest):
    accountScope: str
    environment: Literal["uat","live"]
class AcceptedRefund(RefundSettlementIdentity):
    providerReference: str
    revision: int
class RefundSettlementEvidence(TypedDict):
    status: Literal["settled"]
    refundId: str
    providerOrderId: str
    accountScope: str
    environment: Literal["uat","live"]
    amountMinor: int
    currency: Literal["RON","EUR"]
    providerReference: str
    settlementReference: str
    settledAt: str
class UnknownRefundDispatch(RefundSettlementIdentity):
    state: Literal["outcome_unknown"]
    dispatchAttemptId: str
    providerReference: str|None
    revision: int
class UnknownRefundSettlementEvidence(RefundSettlementEvidence):
    dispatchAttemptId: str
    sourceVersion: str

class RefundDispatchReceipt(TypedDict):
    status: Literal["accepted"]
    providerReference: str

class RefundSettlementUnavailable(TypedDict):
    status: Literal["pending","unavailable"]

class RefundDispatchTransport(Protocol):
    async def submit(self,input: Mapping[str,Any])->RefundDispatchReceipt: ...

class RefundSettlementSource(Protocol):
    async def lookup(self,input: Mapping[str,Any])->RefundSettlementEvidence | RefundSettlementUnavailable: ...

class UnknownRefundSettlementSource(Protocol):
    async def lookup(self,input: Mapping[str,Any])->UnknownRefundSettlementEvidence | RefundSettlementUnavailable: ...

class RefundSettlementStore(Protocol):
    async def reserve(self,input: Mapping[str,Any])->Literal["reserved","existing","conflict"]: ...
    async def mark_executing(self,input: Mapping[str,Any])->bool: ...
    async def record_accepted(self,input: Mapping[str,Any],provider_reference: str)->bool: ...
    async def mark_unknown(self,input: Mapping[str,Any])->None: ...
    async def read_accepted(self,refund_id: str,account_scope: str)->AcceptedRefund|None: ...
    async def record_settlement(self,input: Mapping[str,Any],evidence: Mapping[str,Any],digest: str)->bool: ...
class UnknownRefundStore(Protocol):
    async def read_unknown_dispatch(self,refund_id: str,account_scope: str)->UnknownRefundDispatch|None: ...
    async def record_unknown_settlement(self,original: Mapping[str,Any],evidence: Mapping[str,Any],digest: str)->bool: ...

_IDENTITY=("refundId","providerOrderId","accountScope","environment","amountMinor","currency","reason")
_BINDING=_IDENTITY[:-1]
_EVIDENCE=("status",*_BINDING,"providerReference","settlementReference","settledAt")
RefundDispatchResult=Literal["accepted","existing","not_authorized","manual_review"]
RefundReconcileResult=Literal["settled","pending","not_authorized","manual_review"]

def _id(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",v) is not None
def _valid(v):
    if type(v) not in (dict,MappingProxyType) or any(type(k) is not str for k in v): return False
    reason=v.get("reason")
    return all(_id(v.get(k)) for k in ("refundId","providerOrderId","accountScope")) and type(v.get("environment")) is str and v["environment"] in ("uat","live") and type(v.get("currency")) is str and v["currency"] in ("RON","EUR") and safe_integer(v.get("amountMinor")) and v["amountMinor"]>0 and type(reason) is str and bool(reason.strip()) and len(reason.encode("utf-16-le",errors="surrogatepass"))//2<=256 and not re.search(r"[\x00-\x1f\x7f]",reason)
def _date(v):
    if type(v) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z",v): return False
    try: return datetime.fromisoformat(v[:-1]+"+00:00").isoformat(timespec="milliseconds").replace("+00:00","Z")==v
    except ValueError: return False
def _same(e,o):
    return safe_integer(e.get("amountMinor")) and all(type(e.get(k)) is str and e[k]==o[k] for k in _BINDING if k!="amountMinor") and e["amountMinor"]==o["amountMinor"]
def _digest(tag,e,fields):
    values=[e[k] for k in fields]
    values[fields.index("amountMinor")]=int(e["amountMinor"])
    return hashlib.sha256(json.dumps([tag,*values],separators=(",",":")).encode()).hexdigest()
def _plain(v,keys):
    return {k:v[k] for k in keys} if type(v) is dict and all(type(k) is str for k in v) and set(v)==set(keys) else None

async def dispatch_refund(input: RefundSettlementIdentity,*,authorize: Callable[[Mapping[str,Any]],Awaitable[bool]],store: RefundSettlementStore,transport: RefundDispatchTransport)->RefundDispatchResult:
    if not _valid(input): raise ValueError("Invalid refund identity")
    request=MappingProxyType({k:input[k] for k in _IDENTITY})
    if await authorize(request) is not True: return "not_authorized"
    try:
        reserved=await store.reserve(request)
    except Exception:
        return "manual_review"
    if type(reserved) is not str:return "manual_review"
    if reserved=="existing": return "existing"
    if reserved!="reserved": return "manual_review"
    try:
        if await store.mark_executing(request) is not True: return "manual_review"
    except Exception:
        return "manual_review"
    try:
        reply=await transport.submit(request)
        if type(reply) is dict and all(type(k) is str for k in reply) and type(reply.get("status")) is str and reply["status"]=="accepted":
            ref=reply.get("providerReference")
            if _id(ref) and await store.record_accepted(request,ref) is True: return "accepted"
    except Exception: pass
    try: await store.mark_unknown(request)
    except Exception: pass
    return "manual_review"

async def reconcile_refund_settlement(input: Mapping[str,Any],*,authorize: Callable[[Mapping[str,Any]],Awaitable[bool]],store: RefundSettlementStore,source: RefundSettlementSource)->RefundReconcileResult:
    if type(input) not in (dict,MappingProxyType) or any(type(k) is not str for k in input) or not _id(input.get("refundId")) or not _id(input.get("accountScope")): raise ValueError("Invalid refund lookup")
    scope=MappingProxyType({k:input[k] for k in ("refundId","accountScope")})
    try:
        if await authorize(scope) is not True: return "not_authorized"
        found=await store.read_accepted(scope["refundId"],scope["accountScope"])
        if not _valid(found) or any(found.get(k)!=v for k,v in scope.items()) or not _id(found.get("providerReference")) or not safe_integer(found.get("revision")) or found["revision"]<1: return "manual_review"
        original=MappingProxyType(dict(found))
        raw=await source.lookup(original)
        if type(raw) is not dict or any(type(k) is not str for k in raw) or type(raw.get("status")) is not str: return "manual_review"
        if raw.get("status")=="pending": return "pending" if set(raw)=={"status"} else "manual_review"
        if set(raw)!=set(_EVIDENCE): return "manual_review"
        e=MappingProxyType(dict(raw))
        if e.get("status")!="settled" or not _same(e,original) or not _id(e.get("providerReference")) or e["providerReference"]!=original["providerReference"] or not _id(e.get("settlementReference")) or not _date(e.get("settledAt")): return "manual_review"
        digest=_digest("refund-settlement:v1",e,(*_BINDING,"providerReference","settlementReference","settledAt"))
        return "settled" if await store.record_settlement(original,e,digest) is True else "manual_review"
    except Exception: return "manual_review"

async def reconcile_unknown_refund_settlement(input: Mapping[str,Any],*,authorize: Callable[[Mapping[str,Any]],Awaitable[bool]],store: UnknownRefundStore,source: UnknownRefundSettlementSource)->RefundReconcileResult:
    try:
        scope=_plain(input,("refundId","accountScope"))
        if not scope or not all(_id(v) for v in scope.values()): return "manual_review"
        scope=MappingProxyType(scope)
        if await authorize(scope) is not True: return "not_authorized"
        row=_plain(await store.read_unknown_dispatch(scope["refundId"],scope["accountScope"]),(*_IDENTITY,"state","dispatchAttemptId","providerReference","revision"))
        if not row or not _valid(row) or type(row["state"]) is not str or row["state"]!="outcome_unknown" or any(row[k]!=v for k,v in scope.items()) or not _id(row["dispatchAttemptId"]) or (row["providerReference"] is not None and not _id(row["providerReference"])) or not safe_integer(row["revision"]) or row["revision"]<1: return "manual_review"
        original=MappingProxyType(row)
        raw=await source.lookup(original)
        pending=_plain(raw,("status",))
        if pending is not None and type(pending["status"]) is str and pending["status"]=="pending": return "pending"
        row=_plain(raw,(*_EVIDENCE,"dispatchAttemptId","sourceVersion"))
        if not row: return "manual_review"
        e=MappingProxyType(row)
        if type(e["status"]) is not str or e["status"]!="settled" or not _same(e,original) or not _id(e["dispatchAttemptId"]) or e["dispatchAttemptId"]!=original["dispatchAttemptId"] or not _id(e["providerReference"]) or (original["providerReference"] is not None and e["providerReference"]!=original["providerReference"]) or not _id(e["settlementReference"]) or not _id(e["sourceVersion"]) or not _date(e["settledAt"]): return "manual_review"
        digest=_digest("unknown-refund-settlement:v1",e,(*_BINDING,"dispatchAttemptId","providerReference","settlementReference","sourceVersion","settledAt"))
        return "settled" if await store.record_unknown_settlement(original,e,digest) is True else "manual_review"
    except Exception: return "manual_review"
