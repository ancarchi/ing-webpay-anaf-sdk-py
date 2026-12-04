"""Manual fiscal reconciliation. Never labels manual evidence as official verification."""
from __future__ import annotations
from collections.abc import Mapping
from datetime import datetime,date,timezone
from typing import Any,Protocol,TypedDict,Literal
import hashlib,json,re
from .ing_webpay_status_matcher import own_record
from .fiscal_retry_approval import _id,_digest,_utc,_rev,_just,_normalize_decision_dates

class FiscalReconciliationFacts(TypedDict):
    documentId: str
    issuerCui: str
    buyerTaxId: str
    issueDate: str
    grossMinor: int
    currency: Literal["RON","EUR"]
class ReconciliationSource(TypedDict):
    attemptId: str
    xmlSha256: str
    state: Literal["uncertain","needs_operator"]
    facts: FiscalReconciliationFacts
class ManualReconciliationDecision(TypedDict):
    id: str
    attemptId: str
    requestedBy: str
    uploadIndex: str
    xmlSha256: str
    factsSha256: str
    evidenceSha256: str
    revision: int
    requestedAt: datetime
    expiresAt: datetime
    state: Literal["pending","approved","rejected"]
class ManualReconciliationRequest(TypedDict):
    attemptId: str
    requestedBy: str
    uploadIndex: str
    xmlSha256: str
    factsSha256: str
    evidenceSha256: str
    justification: str

class ManualReconciliationApproval(TypedDict):
    id: str
    attemptId: str
    uploadIndex: str
    xmlSha256: str
    factsSha256: str
    evidenceSha256: str
    expectedRevision: int
    approverId: str
    now: datetime

class ManualReconciliationStore(Protocol):
    """Host must atomically fence source, revision, expiry, actors and evidence."""
    async def read_source(self,attempt_id: str)->ReconciliationSource|None: ...
    async def current_evidence_digest(self,attempt_id: str)->str: ...
    async def request(self,input: ManualReconciliationRequest)->ManualReconciliationDecision: ...
    async def read_decision(self,id: str)->ManualReconciliationDecision|None: ...
    async def approve_and_reconcile(self,input: ManualReconciliationApproval)->bool: ...

def _digits(v): return type(v) is str and re.fullmatch(r"[0-9]{1,32}",v) is not None
def _facts_digest(f):
    f=own_record(f)
    if f is None or not _id(f.get("documentId")) or not _digits(f.get("issuerCui")) or not _digits(f.get("buyerTaxId")) or type(f.get("issueDate")) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",f["issueDate"]) or not _rev(f.get("grossMinor")) or type(f.get("currency")) is not str or f["currency"] not in ("RON","EUR"):
        raise ValueError("Invalid fiscal reconciliation facts")
    if date.fromisoformat(f["issueDate"]).isoformat()!=f["issueDate"]: raise ValueError("Invalid fiscal reconciliation date")
    return hashlib.sha256(json.dumps(["manual-reconciliation:v1",*[f[k] for k in ("documentId","issuerCui","buyerTaxId","issueDate","grossMinor","currency")]],separators=(",",":")).encode()).hexdigest()
def _source(s,attempt):
    s=own_record(s)
    if s is None or not _id(s.get("attemptId")) or s["attemptId"]!=attempt or not _digest(s.get("xmlSha256")) or type(s.get("state")) is not str or s["state"] not in ("uncertain","needs_operator"):
        raise ValueError("Uncertain fiscal source required")
    return s
def _decision(d):
    return type(d) is dict and all(type(k) is str for k in d) and all(_id(d.get(k)) for k in ("id","attemptId","requestedBy")) and _digits(d.get("uploadIndex")) and all(_digest(d.get(k)) for k in ("xmlSha256","factsSha256","evidenceSha256")) and _rev(d.get("revision")) and type(d.get("state")) is str and d["state"]=="pending" and _normalize_decision_dates(d)

async def request_manual_reconciliation(store: ManualReconciliationStore,*,attempt_id: str,operator_id: str,upload_index: str,observed_facts: FiscalReconciliationFacts,justification: str)->ManualReconciliationDecision:
    if not _id(attempt_id) or not _id(operator_id) or not _digits(upload_index) or not _just(justification): raise ValueError("Invalid manual reconciliation request")
    observed=_facts_digest(observed_facts)
    source=_source(await store.read_source(attempt_id),attempt_id)
    facts=_facts_digest(source["facts"])
    digest=source["xmlSha256"]
    if observed!=facts: raise ValueError("Observed document does not match original fiscal facts")
    evidence=await store.current_evidence_digest(attempt_id)
    if not _digest(evidence): raise ValueError("Missing trusted reconciliation evidence")
    request={"attemptId":attempt_id,"requestedBy":operator_id,"uploadIndex":upload_index,"xmlSha256":digest,"factsSha256":facts,"evidenceSha256":evidence}
    d=own_record(await store.request({**request,"justification":justification.strip()}))
    if not _decision(d) or any(d.get(k)!=v for k,v in request.items()): raise ValueError("Reconciliation request not durably confirmed")
    return dict(d)

async def approve_manual_reconciliation(store: ManualReconciliationStore,*,id: str,approver_id: str,now: datetime|None=None)->bool:
    now=datetime.now(timezone.utc) if now is None else _utc(now)
    if not _id(id) or not _id(approver_id) or now is None: raise ValueError("Invalid reconciliation approval")
    raw=await store.read_decision(id)
    d=own_record(raw) or {}
    if not _decision(d) or d["id"]!=id or d["requestedBy"]==approver_id or not d["requestedAt"]<=now<d["expiresAt"]:
        raise ValueError("Independent unexpired reconciliation approval required")
    source=_source(await store.read_source(d["attemptId"]),d["attemptId"])
    if source["xmlSha256"]!=d["xmlSha256"] or _facts_digest(source["facts"])!=d["factsSha256"]:
        raise ValueError("Reconciliation evidence changed")
    evidence=await store.current_evidence_digest(d["attemptId"])
    if not _digest(evidence) or evidence!=d["evidenceSha256"]:
        raise ValueError("Reconciliation evidence changed")
    return await store.approve_and_reconcile({**{k:d[k] for k in ("id","attemptId","uploadIndex","xmlSha256","factsSha256","evidenceSha256")},"expectedRevision":d["revision"],"approverId":approver_id,"now":now}) is True
