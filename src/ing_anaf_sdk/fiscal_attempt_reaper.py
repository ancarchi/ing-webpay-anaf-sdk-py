"""Conditional expiry transitions: no automatic repeat of a fiscal POST."""
from __future__ import annotations
from datetime import datetime
import re
from .ing_webpay_status_matcher import own_record
from .fiscal_retry_approval import _utc
from typing import Protocol,TypedDict,Literal,Sequence,Mapping,Any

class ExpiredFiscalAttempt(TypedDict):
    attemptId: str
    state: Literal["prepared","call_started"]
    riskAuthorized: bool

class FiscalReaperTransition(TypedDict):
    attemptId: str
    expectedState: Literal["prepared","call_started"]
    riskAuthorized: bool
    next: Literal["not_sent","needs_operator","uncertain"]
    reason: Literal["expired_without_confirmed_provider_outcome"]

class FiscalAttemptReaperStore(Protocol):
    async def list_expired(self,limit: int,now: datetime)->Sequence[ExpiredFiscalAttempt]: ...
    async def transition(self,input: FiscalReaperTransition)->bool: ...

class FiscalReaperReport(TypedDict):
    inspected: int
    transitioned: int
    unchanged: int

async def reap_expired_fiscal_attempts(store: FiscalAttemptReaperStore,*,now: datetime,limit: int=100)->FiscalReaperReport:
    now=_utc(now)
    if type(limit) is not int or not 1<=limit<=1000 or now is None:
        raise ValueError("Invalid fiscal reaper options")
    due=await store.list_expired(limit,now)
    if type(due) not in (list,tuple) or len(due)>limit:
        raise ValueError("Invalid bounded fiscal reaper batch")
    snapshot=[]
    seen=set()
    for raw in due:
        row=own_record(raw)
        if row is None:
            raise ValueError("Invalid expired fiscal attempt")
        attempt=row.get("attemptId")
        state=row.get("state")
        risk=row.get("riskAuthorized")
        if type(attempt) is not str or not re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",attempt) or type(state) is not str or state not in ("prepared","call_started") or type(risk) is not bool or attempt in seen:
            raise ValueError("Invalid or duplicate expired fiscal attempt")
        seen.add(attempt)
        snapshot.append((attempt,state,risk))
    transitioned=0
    for attempt,state,risk in snapshot:
        next_state="uncertain" if state=="call_started" else "needs_operator" if risk else "not_sent"
        if await store.transition({"attemptId":attempt,"expectedState":state,"riskAuthorized":risk,"next":next_state,"reason":"expired_without_confirmed_provider_outcome"}) is True:
            transitioned+=1
    return {"inspected":len(snapshot),"transitioned":transitioned,"unchanged":len(snapshot)-transitioned}
