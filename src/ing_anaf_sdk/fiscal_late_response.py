"""Authenticated late receipts, fenced reconciliation and duplicate-risk incidents."""
from __future__ import annotations
from collections.abc import Mapping
from typing import Any,Protocol,TypedDict,Literal,NotRequired
import re
from .ing_webpay_status_matcher import own_record

class FiscalLateResponseAttempt(TypedDict):
    attemptId: str
    issuerCui: str
    xmlSha256: str
    state: Literal["prepared","call_started","uncertain","needs_operator","accepted","retry_authorized_with_risk","reconciled"]
    uploadIndex: NotRequired[str]

class AuthenticatedFiscalUploadReceipt(TypedDict):
    attemptId: str
    xmlSha256: str
    uploadIndex: str
    origin: Literal["original_authenticated_post"]

class _ObservedReceipt(TypedDict):
    kind: Literal["observed"]
    receipt: AuthenticatedFiscalUploadReceipt

class _UnavailableReceipt(TypedDict):
    kind: Literal["unavailable"]

FiscalOriginalReceiptResult = _ObservedReceipt | _UnavailableReceipt

class FiscalLateReconciliation(TypedDict):
    attemptId: str
    xmlSha256: str
    uploadIndex: str
    expectedState: Literal["uncertain","needs_operator"]

class FiscalDuplicateIncident(TypedDict):
    attemptId: str
    xmlSha256: str
    uploadIndex: str
    reason: Literal["late_after_retry","conflicting_receipt"]

class FiscalLateResponseTransport(Protocol):
    async def original_receipt(self,attempt_id: str)->FiscalOriginalReceiptResult: ...

class FiscalLateResponseStore(Protocol):
    async def read_attempt(self,attempt_id: str)->FiscalLateResponseAttempt | None: ...
    async def reconcile(self,input: FiscalLateReconciliation)->bool: ...
    async def record_incident(self,input: FiscalDuplicateIncident)->bool: ...

def _id(value: object,pattern: str)->bool:
    return type(value) is str and re.fullmatch(pattern,value) is not None

class _FiscalLateReconciled(TypedDict):
    kind: Literal["reconciled"]
    uploadIndex: str

class _FiscalLateWithoutChange(TypedDict):
    kind: Literal["already_recorded","use_active_submission_flow","duplicate_risk_incident"]

class _FiscalLateReview(TypedDict):
    kind: Literal["manual_review"]
    reason: str

FiscalLateResponseOutcome = _FiscalLateReconciled | _FiscalLateWithoutChange | _FiscalLateReview

def _review(reason: str)->_FiscalLateReview:
    return {"kind":"manual_review","reason":reason}

async def reconcile_fiscal_late_response(*,attempt_id: str,transport: FiscalLateResponseTransport,store: FiscalLateResponseStore)->FiscalLateResponseOutcome:
    if not _id(attempt_id,r"[A-Za-z0-9._:-]{1,128}"):
        return _review("invalid_attempt_id")
    try:
        loaded=await store.read_attempt(attempt_id)
    except Exception:
        return _review("ledger_unavailable")
    attempt=own_record(loaded)
    if attempt is None:
        return _review("attempt_identity_unverified")
    if type(attempt.get("attemptId")) is not str or attempt["attemptId"]!=attempt_id or not _id(attempt.get("xmlSha256"),r"[a-f0-9]{64}") or not _id(attempt.get("issuerCui"),r"[0-9]{2,12}"):
        return _review("attempt_identity_unverified")
    try:
        result=await transport.original_receipt(attempt_id)
    except Exception:
        return _review("authenticated_receipt_unavailable")
    result=own_record(result)
    if result is None or type(result.get("kind")) is not str or result["kind"]!="observed":
        return _review("authenticated_receipt_unavailable")
    receipt=own_record(result.get("receipt"))
    if receipt is None or any(type(receipt.get(k)) is not str for k in ("origin","attemptId","xmlSha256")) or receipt["origin"]!="original_authenticated_post" or receipt["attemptId"]!=attempt_id or receipt["xmlSha256"]!=attempt["xmlSha256"] or not _id(receipt.get("uploadIndex"),r"[0-9]{1,32}"):
        return _review("receipt_binding_mismatch")
    index=receipt["uploadIndex"]
    identity={"attemptId":attempt_id,"xmlSha256":attempt["xmlSha256"],"uploadIndex":index}
    state=attempt.get("state")
    if type(state) is not str:
        return _review("unsupported_attempt_state")
    if state=="call_started":
        return {"kind":"use_active_submission_flow"}
    if state in ("accepted","reconciled") and type(attempt.get("uploadIndex")) is str and attempt["uploadIndex"]==index:
        return {"kind":"already_recorded"}
    if state in ("accepted","reconciled","retry_authorized_with_risk"):
        reason="late_after_retry" if state=="retry_authorized_with_risk" else "conflicting_receipt"
        try:
            if await store.record_incident({**identity,"reason":reason}) is True:
                return {"kind":"duplicate_risk_incident"}
        except Exception:
            pass
        return _review("incident_commit_not_confirmed")
    if state in ("uncertain","needs_operator"):
        try:
            if await store.reconcile({**identity,"expectedState":state}) is True:
                return {"kind":"reconciled","uploadIndex":index}
        except Exception:
            pass
        return _review("fenced_reconciliation_conflict")
    return _review("unsupported_attempt_state")
