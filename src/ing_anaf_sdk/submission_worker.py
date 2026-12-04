"""Bounded prepared-only submission worker; disabled by default."""
from __future__ import annotations
from datetime import datetime,timedelta
from collections.abc import Mapping,Sequence
from types import MappingProxyType
from typing import Protocol,TypedDict,Literal,Any,NotRequired
import re
from uuid import uuid4
from .ing_webpay_status_matcher import safe_integer,own_record

class FiscalSubmissionJob(TypedDict):
    jobId: str
    issuerCui: str
    submissionId: str
    state: Literal["prepared"]

class FiscalSubmissionJobStore(Protocol):
    async def claim_prepared(self,input: Mapping[str,Any])->Sequence[FiscalSubmissionJob]: ...
    async def authorized_to_dispatch(self,job_id: str,claim_id: str)->bool: ...
    async def require_review(self,job_id: str,claim_id: str,reason: str)->None: ...

class FiscalSubmissionWorkerHandler(Protocol):
    async def process(self,job: Mapping[str,Any],claim_id: str)->str: ...

class FiscalSubmissionWorkerOptions(TypedDict):
    """Python keyword argument contract for run_fiscal_submission_batch."""
    enabled: NotRequired[bool]
    store: FiscalSubmissionJobStore
    handler: FiscalSubmissionWorkerHandler
    now: datetime
    worker_id: str
    batch_size: NotRequired[int]
    lease_ms: NotRequired[int]

class FiscalSubmissionWorkerReport(TypedDict):
    claimed: int
    processed: int
    reviewRequired: int

def _id(value: object,pattern: str)->bool:
    return type(value) is str and re.fullmatch(pattern,value) is not None

async def run_fiscal_submission_batch(*,enabled: bool=False,store: FiscalSubmissionJobStore,handler: FiscalSubmissionWorkerHandler,now: datetime,worker_id: str,batch_size: int=20,lease_ms: int=60000)->FiscalSubmissionWorkerReport:
    if enabled is not True:
        return {"claimed":0,"processed":0,"reviewRequired":0}
    if not safe_integer(batch_size) or not 1<=batch_size<=100 or not safe_integer(lease_ms) or not 1000<=lease_ms<=3600000 or not _id(worker_id,r"[A-Za-z0-9._:@-]{1,128}") or type(now) is not datetime or now.utcoffset() is None:
        raise ValueError("Invalid ANAF worker options")
    claim_id=f"{worker_id}:{uuid4()}"
    jobs=await store.claim_prepared({"claimId":claim_id,"now":now,"maxCount":batch_size,"leaseUntil":now+timedelta(milliseconds=lease_ms)})
    if type(jobs) not in (list,tuple) or len(jobs)>batch_size:
        raise ValueError("Fiscal worker returned invalid claims")
    seen=set()
    submissions=set()
    snapshot=[]
    for raw in jobs:
        raw=own_record(raw)
        if raw is None:
            raise ValueError("Invalid or duplicate claimed fiscal job")
        job={k:raw.get(k) for k in ("jobId","submissionId","issuerCui","state")}
        if not _id(job["jobId"],r"[A-Za-z0-9._:@-]{1,128}") or not _id(job["submissionId"],r"[A-Za-z0-9._:@-]{1,128}") or not _id(job["issuerCui"],r"[0-9]{2,12}") or type(job["state"]) is not str or job["state"]!="prepared" or job["jobId"] in seen or job["submissionId"] in submissions:
            raise ValueError("Invalid or duplicate claimed fiscal job")
        seen.add(job["jobId"])
        submissions.add(job["submissionId"])
        snapshot.append(MappingProxyType(job))
    processed=reviews=0
    for job in snapshot:
        try:
            if await store.authorized_to_dispatch(job["jobId"],claim_id) is not True:
                reviews+=1
                await store.require_review(job["jobId"],claim_id,"lease_or_submission_state_changed")
                continue
            result=await handler.process(job,claim_id)
            if type(result) is str and result in ("accepted","already_recorded","verified_rejection"):
                processed+=1
            else:
                reviews+=1
                await store.require_review(job["jobId"],claim_id,"provider_submission_outcome_unverified")
        except Exception:
            reviews+=1
            try:
                await store.require_review(job["jobId"],claim_id,"worker_execution_outcome_unknown")
            except Exception:
                # Never re-dispatch an uncertain submission.
                pass
    return {"claimed":len(snapshot),"processed":processed,"reviewRequired":reviews}
