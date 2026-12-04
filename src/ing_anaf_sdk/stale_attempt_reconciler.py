"""Provider-confirmed stale-session closure; age alone cannot release a payment."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from datetime import datetime,timedelta
from collections.abc import Mapping,Awaitable,Callable,Sequence
from typing import Any,Protocol,TypedDict,Literal
from types import MappingProxyType
import re
from .ing_webpay_status_matcher import safe_integer,own_record

DEFAULT_CHECK_AFTER_MS=60*60_000
DEFAULT_MANUAL_REVIEW_AFTER_MS=24*60*60_000
DEFAULT_PROVIDER_TIMEOUT_MS=15_000

StaleAttemptReason = Literal["no_provider_control","provider_read_failed","provider_timeout",
    "provider_state_unknown","provider_in_progress_stale","cancel_unsupported",
    "cancel_failed","cancel_in_progress_stale"]

class StaleAttemptAlert(TypedDict):
    attemptId: str
    provider: str
    ageMs: float
    reason: StaleAttemptReason

class ReconcileSummary(TypedDict):
    examined: int
    released: int
    escalated: int
    left: int
    raceLost: int
    errors: int
    alertFailures: int
    aborted: bool

class StaleAttemptStore(Protocol):
    async def list_stale(self,input: Mapping[str,Any])->Sequence[Mapping[str,Any]]: ...
    async def release(self,attempt_id: str,expected_status: str)->bool: ...
    async def escalate(self,attempt_id: str,reason: str)->bool: ...

@dataclass(frozen=True,slots=True)
class StaleAttemptReconcilerDeps:
    store: StaleAttemptStore
    control: Mapping[str,Mapping[str,Any]]
    now: Callable[[],datetime]
    alert: Callable[[Mapping[str,Any]],Awaitable[None]]
    check_after_ms: int=DEFAULT_CHECK_AFTER_MS
    manual_review_after_ms: int=DEFAULT_MANUAL_REVIEW_AFTER_MS
    limit: int=100
    provider_timeout_ms: int=DEFAULT_PROVIDER_TIMEOUT_MS
    signal: asyncio.Event | None=None

class _ProviderTimeout(Exception): pass
class _Aborted(Exception): pass

async def _limited(call,timeout_ms,signal):
    if signal is not None and signal.is_set():
        raise _Aborted()
    # Do not wait indefinitely for a provider coroutine that suppresses cancellation.
    task=asyncio.ensure_future(call())
    stop=asyncio.create_task(signal.wait()) if signal is not None else None
    pending={task} if stop is None else {task,stop}
    def drain(future):
        if not future.cancelled():
            future.exception()
    try:
        done,_=await asyncio.wait(pending,timeout=timeout_ms/1000,return_when=asyncio.FIRST_COMPLETED)
        if stop is not None and stop in done:
            raise _Aborted()
        if task in done:
            return task.result()
        raise _ProviderTimeout()
    finally:
        for future in pending:
            if not future.done():
                future.cancel()
            future.add_done_callback(drain)

async def _decide(control,session,timeout,signal):
    if control is None:
        return "no_provider_control"
    try:
        state=await _limited(lambda:control["readState"](session),timeout,signal)
    except _Aborted:
        raise
    except _ProviderTimeout:
        return "provider_timeout"
    except Exception:
        return "provider_read_failed"
    if type(state) is not str:
        return "provider_state_unknown"
    if state=="closed":
        return "release"
    if state=="in_progress":
        return "provider_in_progress_stale"
    if state!="payable":
        return "provider_state_unknown"
    if not callable(control.get("cancel")):
        return "cancel_unsupported"
    try:
        outcome=await _limited(lambda:control["cancel"](session),timeout,signal)
        if type(outcome) is str and outcome in ("cancelled","already_closed"):
            confirmed=await _limited(lambda:control["readState"](session),timeout,signal)
            return "release" if type(confirmed) is str and confirmed=="closed" else "provider_state_unknown"
        return "cancel_in_progress_stale"
    except _Aborted:
        raise
    except _ProviderTimeout:
        return "provider_timeout"
    except Exception:
        return "cancel_failed"

async def reconcile_stale_attempts(deps: StaleAttemptReconcilerDeps)->ReconcileSummary:
    check,manual,limit,timeout=deps.check_after_ms,deps.manual_review_after_ms,deps.limit,deps.provider_timeout_ms
    if not all(safe_integer(x) for x in (check,manual,limit,timeout)) or not 1<=timeout<=60000 or check<1 or manual<check or not 1<=limit<=1000:
        raise ValueError("reconciler: praguri invalide")
    now=deps.now()
    if type(now) is not datetime or now.utcoffset() is None:
        raise ValueError("Invalid reconciliation clock")
    controls={}
    if type(deps.control) is not dict or any(type(k) is not str for k in deps.control):
        raise ValueError("Invalid provider controls")
    for provider,raw in deps.control.items():
        c=own_record(raw)
        if c is None:
            raise ValueError("Invalid provider control")
        controls[provider]=MappingProxyType(c)
    rows=await deps.store.list_stale({"olderThan":now-timedelta(milliseconds=check),"limit":limit})
    if type(rows) not in (list,tuple) or len(rows)>limit:
        raise ValueError("Invalid stale attempt batch")
    result={"examined":0,"released":0,"escalated":0,"left":0,"raceLost":0,"errors":0,"alertFailures":0,"aborted":False}
    # Snapshot the whole batch before the first provider await. Provider callbacks
    # must not be able to redirect a later release to a different attempt.
    snapshot=[]
    for row in rows:
        if type(row) is not dict or any(type(k) is not str for k in row):
            result["errors"]+=1
            continue
        session=dict(row)
        if (type(session.get("createdAt")) is not datetime or session["createdAt"].utcoffset() is None
            or not all(type(session.get(k)) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",session[k]) for k in ("attemptId","provider"))
            or type(session.get("status")) is not str):
            result["errors"]+=1
            continue
        snapshot.append(MappingProxyType(session))
    counts={}
    for session in snapshot:
        aid=session["attemptId"]
        counts[aid]=counts.get(aid,0)+1
    result["errors"]+=sum(n for n in counts.values() if n>1)
    snapshot=[row for row in snapshot if counts[row["attemptId"]]==1]
    if deps.signal is not None and deps.signal.is_set():
        result["aborted"]=True
        return result
    for session in snapshot:
        if deps.signal is not None and deps.signal.is_set():
            result["aborted"]=True
            break
        age=(now-session["createdAt"]).total_seconds()*1000
        if session["status"] not in ("awaiting_payment","processing") or age<check:
            continue
        result["examined"]+=1
        try:
            decision=await _decide(controls.get(session["provider"]),session,timeout,deps.signal)
            if deps.signal is not None and deps.signal.is_set():
                raise _Aborted()
            if decision=="release":
                key="released" if await deps.store.release(session["attemptId"],session["status"]) is True else "raceLost"
                result[key]+=1
                continue
            if age<manual:
                result["left"]+=1
                continue
            if await deps.store.escalate(session["attemptId"],decision) is not True:
                result["raceLost"]+=1
                continue
            result["escalated"]+=1
            try:
                await deps.alert({"attemptId":session["attemptId"],"provider":session["provider"],"ageMs":age,"reason":decision})
            except Exception:
                result["alertFailures"]+=1
        except _Aborted:
            result["aborted"]=True
            break
        except Exception:
            result["errors"]+=1
    return result
