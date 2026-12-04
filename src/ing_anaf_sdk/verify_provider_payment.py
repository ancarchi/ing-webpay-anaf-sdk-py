"""Durable binding and independent payment verification; read-only registration recovery."""
from __future__ import annotations
from dataclasses import dataclass
from collections.abc import Awaitable,Callable,Mapping
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal
import re
from .payment_status_matcher import PaymentStatusMatcher
from .ing_webpay_status_matcher import bounded_id,safe_integer,own_record

class VerifiedBinding(TypedDict):
    bindingId: str
    intentId: str
    provider: Literal["ing_webpay"]
    environment: Literal["uat","live"]
    accountScope: str
    externalOrderId: str
    providerOrderNumber: str
    amountMinor: int
    currency: Literal["RON","EUR"]

class _BindingFound(TypedDict):
    status: Literal["found"]
    binding: VerifiedBinding

class _BindingUnavailable(TypedDict):
    status: Literal["missing","outcome_unknown"]

BindingReadResult = _BindingFound | _BindingUnavailable

class StatusReadRequest(TypedDict):
    externalOrderId: str
    environment: Literal["uat","live"]
    accountScope: str

class _StatusReceived(TypedDict):
    status: Literal["received"]
    requestedExternalOrderId: str
    response: object

class _StatusUnknown(TypedDict):
    status: Literal["outcome_unknown"]

StatusReadResult = _StatusReceived | _StatusUnknown

class PaymentEvidenceRecord(VerifiedBinding):
    providerStatus: Literal[2]
    depositedAmountMinor: int

class EvidenceRecordResult(TypedDict):
    status: Literal["recorded","replayed","outcome_unknown"]

class VerificationResult(TypedDict):
    status: Literal["verified","pending","not_paid","review_required","invalid_request","outcome_unknown"]

class BindingReader(Protocol):
    async def read(self,binding_id: str)->BindingReadResult: ...

class StatusTransport(Protocol):
    async def read(self,input: StatusReadRequest)->StatusReadResult: ...

class EvidenceStore(Protocol):
    async def record(self,input: PaymentEvidenceRecord)->EvidenceRecordResult: ...

@dataclass(frozen=True,slots=True)
class PaymentVerificationDependencies:
    binding: BindingReader
    transport: StatusTransport
    matcher: PaymentStatusMatcher
    evidence: EvidenceStore

def _valid_binding(value: object,binding_id: str)->bool:
    if type(value) is not dict or any(type(k) is not str for k in value):
        return False
    if any(type(value.get(k)) is not str for k in ("bindingId","provider","environment","currency","providerOrderNumber")):
        return False
    order=value.get("providerOrderNumber")
    return (value.get("bindingId")==binding_id and bounded_id(value.get("intentId")) and value.get("provider")=="ing_webpay" and value.get("environment") in ("uat","live") and bounded_id(value.get("accountScope")) and bounded_id(value.get("externalOrderId")) and isinstance(order,str) and re.fullmatch(r"[A-Za-z0-9._-]{1,32}",order) is not None and safe_integer(value.get("amountMinor")) and value["amountMinor"]>0 and value.get("currency") in ("RON","EUR"))

def _same(a: Any,b: Any)->bool:
    if type(a) in (int,float) and type(b) in (int,float):
        return a==b
    return type(a) is type(b) and type(a) in (str,bool,type(None)) and a==b

class ProviderPaymentVerifier:
    def __init__(self,dependencies: PaymentVerificationDependencies):
        self._deps=dependencies

    async def verify(self,input: object)->VerificationResult:
        unknown={"status":"outcome_unknown"}
        if not bounded_id(input):
            return {"status":"invalid_request"}
        d=self._deps
        try:
            loaded=own_record(await d.binding.read(input))
            if loaded is None or type(loaded.get("status")) is not str or loaded["status"]!="found":
                return unknown
            binding=own_record(loaded.get("binding"))
            if not _valid_binding(binding,input):
                return unknown
            fetched=own_record(await d.transport.read({k:binding[k] for k in ("externalOrderId","environment","accountScope")}))
            if fetched is None or type(fetched.get("status")) is not str or fetched["status"]!="received":
                return unknown
            if not _same(fetched.get("requestedExternalOrderId"),binding["externalOrderId"]):
                return {"status":"review_required"}
            matched=d.matcher.match({"expected":{k:binding[k] for k in ("externalOrderId","amountMinor","currency")},"response":fetched.get("response")})
            matched=own_record(matched)
            if matched is None or type(matched.get("status")) is not str:
                return unknown
            status=matched["status"]
            if status in ("pending","not_paid"):
                return {"status":status}
            if status=="mismatch":
                return {"status":"review_required"}
            if status!="matched_success":
                return unknown
            observed=own_record(matched.get("observation"))
            expected={"provider":binding["provider"],"requestedExternalOrderId":binding["externalOrderId"],"providerOrderNumber":binding["providerOrderNumber"],"providerStatus":2,"amountMinor":binding["amountMinor"],"depositedAmountMinor":binding["amountMinor"],"currency":binding["currency"]}
            if observed is None or any(not _same(observed.get(k),v) for k,v in expected.items()):
                return {"status":"review_required"}
            stored=await d.evidence.record({**{k:binding[k] for k in ("bindingId","intentId","provider","environment","accountScope","externalOrderId","providerOrderNumber","amountMinor","currency")},"providerStatus":2,"depositedAmountMinor":binding["amountMinor"]})
            stored=own_record(stored)
            return {"status":"verified"} if stored is not None and type(stored.get("status")) is str and stored["status"] in ("recorded","replayed") else unknown
        except Exception:
            return unknown

def create_provider_payment_verifier(dependencies: PaymentVerificationDependencies)->ProviderPaymentVerifier:
    return ProviderPaymentVerifier(dependencies)

class PaymentRecoveryAttempt(TypedDict):
    attemptId: str
    accountScope: str
    revision: int
    binding: VerifiedBinding | None
    previouslyVerified: bool

@dataclass(frozen=True,slots=True)
class PaymentRecoveryPorts:
    authorize: Callable[[Mapping[str,Any]],Awaitable[bool]]
    read_attempt: Callable[[str,str],Awaitable[PaymentRecoveryAttempt | None]]
    bind_recovered: Callable[[Mapping[str,Any]],Awaitable[str]]
    verification: PaymentVerificationDependencies
    record_observation: Callable[[Mapping[str,Any]],Awaitable[str]]

class PaymentRecoveryResult(TypedDict):
    status: Literal["verified","pending","not_paid","review_required","manual_review_required","not_authorized","outcome_unknown"]

async def reconcile_payment_registration(input: Mapping[str,Any],ports: PaymentRecoveryPorts)->PaymentRecoveryResult:
    unknown={"status":"outcome_unknown"}
    input=own_record(input)
    if input is None or not bounded_id(input.get("attemptId")) or not bounded_id(input.get("accountScope")):
        return {"status":"not_authorized"}
    scope=MappingProxyType({"attemptId":input["attemptId"],"accountScope":input["accountScope"]})
    try:
        if await ports.authorize(scope) is not True:
            return {"status":"not_authorized"}
        row=own_record(await ports.read_attempt(scope["attemptId"],scope["accountScope"]))
        if row is None or not _same(row.get("attemptId"),scope["attemptId"]) or not _same(row.get("accountScope"),scope["accountScope"]) or not safe_integer(row.get("revision")) or row["revision"]<1 or type(row.get("previouslyVerified")) is not bool or "binding" not in row:
            return unknown
        expected=None if row["binding"] is None else own_record(row["binding"])
        if row["binding"] is not None and expected is None:
            return unknown
        attempt=MappingProxyType({**row,"binding":None if expected is None else MappingProxyType(expected)})
        status="manual_review_required"
        if expected is not None:
            if not bounded_id(expected.get("bindingId")) or not _valid_binding(expected,expected["bindingId"]) or expected["accountScope"]!=scope["accountScope"]:
                return unknown
            bound=await ports.bind_recovered(attempt)
            if type(bound) is not str or bound!="bound":
                return unknown
            verification=ports.verification
            class ScopedReader:
                async def read(self,binding_id: str)->BindingReadResult:
                    found=own_record(await verification.binding.read(binding_id))
                    if found is None or type(found.get("status")) is not str or found["status"]!="found":
                        return unknown
                    observed=own_record(found.get("binding"))
                    if not _valid_binding(observed,binding_id) or any(k not in observed or not _same(observed[k],v) for k,v in expected.items()):
                        return unknown
                    return {"status":"found","binding":dict(expected)}
            verifier=create_provider_payment_verifier(PaymentVerificationDependencies(ScopedReader(),verification.transport,verification.matcher,verification.evidence))
            result=await verifier.verify(expected["bindingId"])
            status=result["status"]
            if status=="invalid_request":
                status="outcome_unknown"
        contradiction=attempt["previouslyVerified"] and status in ("pending","not_paid","review_required","manual_review_required")
        if contradiction:
            status="review_required"
        saved=await ports.record_observation({**scope,"expectedRevision":attempt["revision"],"status":status,"contradiction":contradiction})
        return {"status":status} if type(saved) is str and saved in ("recorded","replayed") else unknown
    except Exception:
        return unknown
