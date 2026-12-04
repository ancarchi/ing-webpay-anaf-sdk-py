"""Exactly-one recurring renewal claim; durable atomic storage is mandatory."""
from __future__ import annotations
from datetime import date
import hashlib
import json
import re
from .ing_webpay_status_matcher import own_record
from typing import Protocol,TypedDict,Mapping,Any,Literal

_SCOPE=re.compile(r"[A-Za-z0-9._:@-]{1,128}")
_STATES=("reserved","provider_pending","settled","manual_review")


class RenewalPeriod(TypedDict):
    accountScope: str
    subscriptionId: str
    periodStart: str
    periodEnd: str
    amountMinor: int
    currency: str
    consentVersion: str


_RenewalStatus = Literal["reserved","provider_pending","settled","manual_review"]

class RenewalPeriodClaim(TypedDict):
    reservationId: str
    fingerprint: str
    status: _RenewalStatus

class _RenewalClaimed(TypedDict):
    kind: Literal["claimed"]
    reservationId: str
    fingerprint: str

class _RenewalExisting(TypedDict):
    kind: Literal["existing"]
    reservationId: str
    status: _RenewalStatus

class _RenewalIneligible(TypedDict):
    kind: Literal["ineligible"]
    reason: str

class _RenewalReview(TypedDict):
    kind: Literal["manual_review"]

RenewalPeriodResult = _RenewalClaimed | _RenewalExisting | _RenewalIneligible | _RenewalReview

class RenewalPeriodStore(Protocol):
    async def claim(self,input: Mapping[str,Any])->Mapping[str,Any]: ...
    async def mark_unknown(self,reservation_id: str,reason: str)->None: ...


def _valid_id(value: object)->bool:
    return type(value) is str and _SCOPE.fullmatch(value) is not None


def _valid_date(value: object)->bool:
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
        return False
    try:
        return date.fromisoformat(value).isoformat()==value
    except ValueError:
        return False


def renewal_period_fingerprint(input: RenewalPeriod)->str:
    input=own_record(input)
    if input is None:raise ValueError("Invalid renewal-period commitment")
    amount=input.get("amountMinor")
    if (not all(_valid_id(input.get(k)) for k in ("accountScope","subscriptionId","consentVersion"))
        or type(amount) not in (int,float) or not 0<amount<=9007199254740991 or int(amount)!=amount
        or type(input.get("currency")) is not str or input["currency"] not in ("RON","EUR") or not _valid_date(input.get("periodStart"))
        or not _valid_date(input.get("periodEnd")) or input["periodEnd"]<=input["periodStart"]):
        raise ValueError("Invalid renewal-period commitment")
    canonical=["recurring-renewal:v1",input["accountScope"],input["subscriptionId"],input["periodStart"],input["periodEnd"],int(amount),input["currency"],input["consentVersion"]]
    return hashlib.sha256(json.dumps(canonical,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


async def reserve_recurring_period(store: RenewalPeriodStore,input: RenewalPeriod)->RenewalPeriodResult:
    input=own_record(input)
    fingerprint=renewal_period_fingerprint(input)
    request={k:input[k] for k in ("accountScope","subscriptionId","periodStart","periodEnd","amountMinor","currency","consentVersion")}
    result=own_record(await store.claim({**request,"fingerprint":fingerprint}))
    if result is None or type(result.get("kind")) is not str:
        return {"kind":"manual_review"}
    kind=result.get("kind")
    if kind=="ineligible":
        reason=result.get("reason")
        return {"kind":"ineligible","reason":reason} if type(reason) is str else {"kind":"manual_review"}
    if kind not in ("claimed","existing"):
        return {"kind":"manual_review"}
    rec=own_record(result.get("reservation"))
    if rec is None or not _valid_id(rec.get("reservationId")) or type(rec.get("status")) is not str or rec["status"] not in _STATES:
        return {"kind":"manual_review"}
    rid=rec["reservationId"]
    if type(rec.get("fingerprint")) is not str or rec["fingerprint"]!=fingerprint:
        await store.mark_unknown(rid,"renewal_economic_commitment_mismatch")
        return {"kind":"manual_review"}
    if kind=="existing":
        return {"kind":"existing","reservationId":rid,"status":rec["status"]}
    if rec["status"]!="reserved":
        await store.mark_unknown(rid,"invalid_new_renewal_claim_state")
        return {"kind":"manual_review"}
    return {"kind":"claimed","reservationId":rid,"fingerprint":fingerprint}
