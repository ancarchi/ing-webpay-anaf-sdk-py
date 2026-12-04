"""Bounded recurring charge worker with one-use write-ahead call markers."""
from __future__ import annotations
from datetime import datetime,timedelta
from collections.abc import Mapping,Sequence
from typing import Any,Protocol,TypedDict,Literal
from types import MappingProxyType
import re
from .extended_status import verify_extended_payment_status
from .ing_webpay_status_matcher import safe_integer,own_record

class RecurringCharge(TypedDict):
    chargeId: str
    agreementId: str
    status: Literal["reserved","provider_pending"]
    providerOrderNumber: str
    providerOrderId: str | None
    bindingId: str
    recurrenceId: str
    amountMinor: int
    currency: Literal["RON","EUR"]
    consentVersion: str

class RecurringChargeStore(Protocol):
    async def claim_due(self,input: Mapping[str,Any])->Sequence[RecurringCharge]: ...
    async def may_charge(self,charge_id: str,consent_version: str,holder: str)->bool: ...
    async def record_provider_pending(self,charge_id: str,provider_order_id: str,check_after: datetime,holder: str)->bool: ...
    async def record_paid(self,charge_id: str,provider_order_id: str,holder: str)->bool: ...
    async def schedule_status_check(self,charge_id: str,check_after: datetime,reason: str,holder: str)->None: ...
    async def require_manual_review(self,charge_id: str,reason: str,holder: str)->None: ...

class RecurringChargeTransport(Protocol):
    async def create_charge(self,input: Mapping[str,Any])->Mapping[str,Any]: ...
    async def get_status(self,order_id: str)->Mapping[str,Any]: ...

def _id(value: object,pattern=r"[A-Za-z0-9._:-]{1,128}")->bool:
    return type(value) is str and re.fullmatch(pattern,value) is not None

async def process_recurring_charge_batch(*,store: RecurringChargeStore,transport: RecurringChargeTransport,now: datetime,holder: str,max_count: int=20)->dict[str,int]:
    if not safe_integer(max_count) or not 1<=max_count<=50 or not _id(holder) or type(now) is not datetime or now.utcoffset() is None:
        raise ValueError("Invalid recurring-charge worker options")
    jobs=await store.claim_due({"now":now,"maxCount":max_count,"holder":holder,"leaseExpiresAt":now+timedelta(minutes=5)})
    if type(jobs) not in (list,tuple) or len(jobs)>max_count:
        raise ValueError("Invalid recurring claim batch")
    snapshot=[]
    seen=set()
    for raw in jobs:
        job=own_record(raw)
        if job is None or not _id(job.get("chargeId")) or job["chargeId"] in seen:
            raise ValueError("Invalid recurring claim batch")
        seen.add(job["chargeId"])
        snapshot.append(MappingProxyType(job))
    reviews=0
    async def review(job,reason):
        nonlocal reviews
        reviews+=1
        await store.require_manual_review(job["chargeId"],reason,holder)
    for job in snapshot:
        rid=job["chargeId"]
        if not all(_id(job.get(k)) for k in ("agreementId","consentVersion","bindingId","recurrenceId","providerOrderNumber")) or type(job.get("status")) is not str or job["status"] not in ("reserved","provider_pending") or type(job.get("currency")) is not str or job["currency"] not in ("RON","EUR") or "providerOrderId" not in job or (job["status"]=="reserved" and job["providerOrderId"] is not None) or not safe_integer(job.get("amountMinor")) or job["amountMinor"]<=0:
            await review(job,"invalid_charge_binding")
            continue
        if job["status"]=="reserved":
            allowed=await store.may_charge(rid,job["consentVersion"],holder)
            if allowed is not True:
                await review(job,"consent_or_cancellation_blocked")
                continue
            try:
                response=await transport.create_charge({"orderNumber":job["providerOrderNumber"],"amountMinor":job["amountMinor"],"currency":job["currency"],"bindingId":job["bindingId"],"recurrenceId":job["recurrenceId"],"reconciliationId":rid})
                response=own_record(response)
                order=response.get("orderId") if response is not None else None
                if not _id(order,r"[A-Za-z0-9._-]{1,128}") or await store.record_provider_pending(rid,order,now+timedelta(minutes=1),holder) is not True:
                    await review(job,"provider_charge_outcome_uncommitted")
            except Exception:
                await review(job,"provider_charge_outcome_unknown")
            continue
        order=job["providerOrderId"]
        if not _id(order):
            await review(job,"missing_provider_order_id")
            continue
        try:
            status=own_record(await transport.get_status(order))
            if status is None:
                await review(job,"invalid_provider_status")
                continue
            expected={"orderNumber":job["providerOrderNumber"],**{k:job[k] for k in ("amountMinor","currency","bindingId","recurrenceId")}}
            verdict=verify_extended_payment_status(status,expected)
            if verdict["kind"]=="verified":
                if await store.record_paid(rid,order,holder) is not True:
                    await review(job,"settlement_commit_not_confirmed")
            elif type(status.get("orderStatus")) in (int,float) and status["orderStatus"] in (0,1,5):
                await store.schedule_status_check(rid,now+timedelta(minutes=5),verdict["reason"],holder)
            else:
                await review(job,verdict["reason"])
        except Exception:
            await store.schedule_status_check(rid,now+timedelta(minutes=5),"status_read_unavailable",holder)
    return {"claimed":len(snapshot),"processed":len(snapshot),"reviewRequired":reviews}
