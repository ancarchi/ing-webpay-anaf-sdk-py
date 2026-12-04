"""Two-person, single-use fiscal retry approval. Never sends an external POST."""
from __future__ import annotations
from collections.abc import Mapping,Callable,Awaitable
from datetime import datetime,timezone
from typing import Any,Protocol,TypedDict,Literal
import hashlib,re
from .ing_webpay_status_matcher import own_record

class UncertainFiscalAttempt(TypedDict):
    attemptId: str
    issuerCui: str
    archiveKey: str
    xmlSha256: str
    state: Literal["uncertain","call_started"]
class FiscalRetryDecision(TypedDict):
    decisionId: str
    attemptId: str
    requestedBy: str
    evidenceSha256: str
    requestedAt: datetime
    expiresAt: datetime
    revision: int
    state: Literal["pending","approved","rejected","consumed"]
class AuthorizedFiscalRetry(TypedDict):
    newAttemptId: str
    issuerCui: str
    archiveKey: str
    xmlSha256: str
class FiscalRetryRequest(TypedDict):
    attemptId: str
    operatorId: str
    justification: str
    riskAccepted: Literal[True]

class FiscalRetryApproval(TypedDict):
    decisionId: str
    expectedRevision: int
    expectedEvidenceSha256: str
    approverId: str

class FiscalRetryDecisionStore(Protocol):
    """Host must enforce actor rights, expiry, evidence and single-use CAS atomically."""
    async def read_source(self,attempt_id: str)->UncertainFiscalAttempt|None: ...
    async def request(self,input: FiscalRetryRequest)->FiscalRetryDecision: ...
    async def read_decision(self,decision_id: str)->FiscalRetryDecision|None: ...
    async def current_evidence_digest(self,attempt_id: str)->str: ...
    async def approve(self,input: FiscalRetryApproval)->bool: ...
    async def consume(self,decision_id: str,operator_id: str)->AuthorizedFiscalRetry|None: ...

class FiscalReviewRequired(ValueError): pass

def _id(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",v) is not None
def _digest(v): return type(v) is str and re.fullmatch(r"[a-f0-9]{64}",v) is not None
def _utc(v: object)->datetime | None:
    # Compare absolute instants, not local wall time (including DST folds).
    # Do not retain a caller-controlled tzinfo across asynchronous boundaries.
    try:
        if type(v) is not datetime:
            return None
        offset=v.utcoffset()
        if offset is None:
            return None
        return (v.replace(tzinfo=None)-offset).replace(tzinfo=timezone.utc)
    except Exception:
        return None

def _time(v): return _utc(v) is not None
def _rev(v): return type(v) is int and 1<=v<=9007199254740991
def _just(v): return type(v) is str and len(v.strip().encode("utf-16-le",errors="surrogatepass"))//2>=12 and len(v.encode("utf-16-le",errors="surrogatepass"))//2<=2000
def _normalize_decision_dates(d):
    requested=_utc(d.get("requestedAt"))
    expires=_utc(d.get("expiresAt"))
    if requested is None or expires is None or expires<=requested:
        return False
    d["requestedAt"],d["expiresAt"]=requested,expires
    return True

async def request_fiscal_retry(store: FiscalRetryDecisionStore,*,attempt_id: str,operator_id: str,justification: str,acknowledges_duplicate_risk: bool)->FiscalRetryDecision:
    if not _id(attempt_id) or not _id(operator_id) or not _just(justification) or acknowledges_duplicate_risk is not True:
        raise FiscalReviewRequired("Operator identity, detailed justification and explicit risk acknowledgement required")
    attempt=own_record(await store.read_source(attempt_id))
    if attempt is None or not _id(attempt.get("attemptId")) or attempt["attemptId"]!=attempt_id or not _digest(attempt.get("xmlSha256")) or type(attempt.get("state")) is not str or attempt["state"] not in ("uncertain","call_started"):
        raise FiscalReviewRequired("Only an existing uncertain upload can enter risk review")
    d=await store.request({"attemptId":attempt_id,"operatorId":operator_id,"justification":justification.strip(),"riskAccepted":True})
    d=own_record(d)
    if d is None or not all(_id(d.get(k)) for k in ("decisionId","attemptId","requestedBy")) or not _normalize_decision_dates(d) or not _rev(d.get("revision")) or d.get("attemptId")!=attempt_id or d.get("requestedBy")!=operator_id or not _digest(d.get("evidenceSha256")) or type(d.get("state")) is not str or d["state"]!="pending":
        raise FiscalReviewRequired("Risk decision persistence could not be verified")
    return dict(d)

async def approve_fiscal_retry(store: FiscalRetryDecisionStore,*,decision_id: str,approver_id: str,now: datetime|None=None)->bool:
    if not _id(decision_id) or not _id(approver_id): raise FiscalReviewRequired("Invalid authorization identity")
    now=datetime.now(timezone.utc) if now is None else _utc(now)
    if now is None:
        raise FiscalReviewRequired("Independent valid review decision is required")
    raw=await store.read_decision(decision_id)
    d=own_record(raw) or {}
    if not _id(d.get("decisionId")) or d["decisionId"]!=decision_id or not _id(d.get("attemptId")) or not _id(d.get("requestedBy")) or not _normalize_decision_dates(d) or type(d.get("state")) is not str or d["state"]!="pending" or d["requestedBy"]==approver_id or not _digest(d.get("evidenceSha256")) or not d["requestedAt"]<=now<d["expiresAt"] or not _rev(d.get("revision")):
        raise FiscalReviewRequired("Independent valid review decision is required")
    observed=await store.current_evidence_digest(d["attemptId"])
    if not _digest(observed) or observed!=d["evidenceSha256"]: raise FiscalReviewRequired("Source evidence changed; request new review")
    return await store.approve({"decisionId":decision_id,"expectedRevision":d["revision"],"expectedEvidenceSha256":observed,"approverId":approver_id}) is True

async def consume_fiscal_retry(store: FiscalRetryDecisionStore,*,decision_id: str,operator_id: str,read_archive: Callable[[str],Awaitable[bytes]])->AuthorizedFiscalRetry:
    if not _id(decision_id) or not _id(operator_id): raise FiscalReviewRequired("Invalid retry decision identity")
    raw=await store.consume(decision_id,operator_id)
    a=own_record(raw) or {}
    if not _id(a.get("newAttemptId")) or not _digest(a.get("xmlSha256")) or type(a.get("archiveKey")) is not str or not 1<=len(a["archiveKey"])<=1024 or type(a.get("issuerCui")) is not str or not re.fullmatch(r"[0-9]{2,12}",a["issuerCui"]):
        raise FiscalReviewRequired("Approved retry was unavailable or already consumed")
    data=await read_archive(a["archiveKey"])
    if type(data) is not bytes or not 1<=len(data)<=5_000_000 or hashlib.sha256(data).hexdigest()!=a["xmlSha256"]:
        raise FiscalReviewRequired("Authorized original XML archive did not match the approval")
    return {k:a[k] for k in ("newAttemptId","issuerCui","archiveKey","xmlSha256")}
