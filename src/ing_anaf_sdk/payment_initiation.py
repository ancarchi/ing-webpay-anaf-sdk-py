"""Write-ahead payment-session reservation and conservative provider switching."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime,timezone
from collections.abc import Mapping,Callable,Awaitable
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal,NotRequired
from .session_types import SessionRecord,ProviderId
import re,secrets
from .ing_webpay_status_matcher import safe_integer,own_record

class _PaymentEconomics(TypedDict):
    orderId: str
    liveKey: str
    provider: ProviderId
    amountMinor: int
    currency: str

class PaymentReserveInput(_PaymentEconomics):
    attemptRef: str

class BoundPaymentSession(SessionRecord):
    liveKey: str
    amountMinor: int
    currency: str

class CreatedPaymentSession(TypedDict):
    id: str
    url: str | None

class _CreationIdentity(TypedDict):
    attemptRef: str

class PaymentInitiationInput(_PaymentEconomics):
    createSession: Callable[[_CreationIdentity],Awaitable[CreatedPaymentSession]]

class _CheckoutSession(TypedDict):
    kind: Literal["session"]
    reused: bool
    provider: ProviderId
    sessionId: str
    checkoutUrl: str

class _CheckoutBlocked(TypedDict):
    kind: Literal["provider_switch_blocked"]
    currentProvider: ProviderId

class _CheckoutWithoutSession(TypedDict):
    kind: Literal["initiation_in_progress","payment_in_progress","manual_review","definitive_failure"]

PaymentInitiationResult = _CheckoutSession | _CheckoutBlocked | _CheckoutWithoutSession

class PaymentReservation(TypedDict):
    kind: Literal["reserved","existing"]
    session: BoundPaymentSession

class PaymentCompletion(TypedDict):
    attemptId: str
    providerOrderId: str
    checkoutUrl: str

class PaymentClosure(TypedDict):
    attemptId: str
    reason: Literal["failed","expired"]
    unpersistedOnly: NotRequired[bool]

class PaymentReview(TypedDict):
    attemptId: str
    reason: str

class PaymentInitiationStore(Protocol):
    async def reserve(self,input: PaymentReserveInput)->PaymentReservation: ...
    async def complete(self,input: PaymentCompletion)->bool: ...
    async def close(self,input: PaymentClosure)->bool: ...
    async def mark_manual_review(self,input: PaymentReview)->None: ...

@dataclass(frozen=True,slots=True)
class PaymentInitiationDependencies:
    store: PaymentInitiationStore
    control: Mapping[str,Mapping[str,Any]]
    is_safe_url: Callable[[str],bool]
    now: Callable[[],datetime]=lambda:datetime.now(timezone.utc)
    new_attempt_ref: Callable[[],str]=lambda:secrets.token_hex(16)
    is_definitive_failure: Callable[[Exception],bool] | None=None

def _id(value: object)->bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",value) is not None

def _currency(value: object)->bool:
    return type(value) is str and re.fullmatch(r"[A-Z]{3}",value) is not None

def _date(value: object)->bool:
    return type(value) is datetime and value.utcoffset() is not None

async def initiate_payment_session(deps: PaymentInitiationDependencies,input: Mapping[str,Any])->PaymentInitiationResult:
    fields=("orderId","liveKey","provider","amountMinor","currency","createSession")
    input=own_record(input)
    if input is None or any(k not in input for k in fields):
        raise ValueError("Invalid bound payment request")
    request={k:input[k] for k in fields}
    create_session=request.pop("createSession")
    if not callable(create_session) or not all(_id(request[k]) for k in ("orderId","liveKey","provider")) or not safe_integer(request["amountMinor"]) or request["amountMinor"]<=0 or not _currency(request["currency"]):
        raise ValueError("Invalid bound payment request")
    reservation=MappingProxyType(request)
    # Freeze provider control choices before the first store await.
    controls={}
    if type(deps.control) is not dict or any(type(k) is not str for k in deps.control):
        raise ValueError("Invalid payment provider controls")
    for provider,raw in deps.control.items():
        control=own_record(raw)
        if control is None:
            raise ValueError("Invalid payment provider control")
        controls[provider]=MappingProxyType(control)
    def safe_url(url):
        try:
            return deps.is_safe_url(url) is True
        except Exception:
            return False

    async def state(session):
        control=controls.get(session["provider"])
        if control is None:
            return "unknown"
        try:
            result=await control["readState"](session)
            return result if type(result) is str else "unknown"
        except Exception:
            return "unknown"
    async def review(attempt,reason):
        try:
            await deps.store.mark_manual_review({"attemptId":attempt,"reason":reason})
        except Exception:
            pass
        return {"kind":"manual_review"}
    async def create(session):
        attempt=session["attemptId"]
        try:
            created=await create_session({"attemptRef":session["attemptRef"]})
        except Exception as error:
            try:
                definitive=deps.is_definitive_failure is not None and deps.is_definitive_failure(error) is True
            except Exception:
                definitive=False
            if definitive:
                try:
                    closed=await deps.store.close({"attemptId":attempt,"reason":"failed","unpersistedOnly":True})
                except Exception:
                    return await review(attempt,"definitive_close_unavailable")
                return {"kind":"definitive_failure"} if closed is True else await review(attempt,"definitive_close_raced")
            return await review(attempt,"provider_creation_unknown")
        created=own_record(created)
        if created is None:
            return await review(attempt,"untrusted_checkout_return")
        identifier,url=created.get("id"),created.get("url")
        if not _id(identifier) or type(url) is not str or not url or not safe_url(url):
            return await review(attempt,"untrusted_checkout_return")
        try:
            if await deps.store.complete({"attemptId":attempt,"providerOrderId":identifier,"checkoutUrl":url}) is not True:
                return await review(attempt,"checkout_completion_raced")
        except Exception:
            return await review(attempt,"checkout_completion_unavailable")
        return {"kind":"session","reused":False,"provider":session["provider"],"sessionId":identifier,"checkoutUrl":url}
    async def close(session):
        try:
            closed=await deps.store.close({"attemptId":session["attemptId"],"reason":"expired"})
        except Exception:
            return {"kind":"initiation_in_progress"}
        return "retry" if closed is True else {"kind":"initiation_in_progress"}
    async def existing(session):
        if session["status"]!="awaiting_payment":
            return {"kind":"payment_in_progress"}
        same=session["orderId"]==reservation["orderId"] and session["provider"]==reservation["provider"]
        control=controls.get(session["provider"],{})
        if session["providerOrderId"] is None or session["checkoutUrl"] is None:
            if same and control.get("replayableCreate") is True:
                return await create(session)
            if (deps.now()-session["createdAt"]).total_seconds()>=60:
                return await review(session["attemptId"],"unresolved_creation_lease")
            return {"kind":"initiation_in_progress"}
        current=await state(session)
        if current=="in_progress":
            return {"kind":"payment_in_progress"}
        if current=="closed":
            return await close(session)
        if same:
            if current!="payable":
                return await review(session["attemptId"],"provider_state_unknown")
            if not safe_url(session["checkoutUrl"]):
                return await review(session["attemptId"],"stored_url_untrusted")
            return {"kind":"session","reused":True,"provider":session["provider"],"sessionId":session["providerOrderId"],"checkoutUrl":session["checkoutUrl"]}
        blocked={"kind":"provider_switch_blocked","currentProvider":session["provider"]}
        if current!="payable" or not callable(control.get("cancel")):
            return blocked
        try:
            outcome=await control["cancel"](session)
            if type(outcome) is not str:
                return blocked
            if outcome=="in_progress":
                return {"kind":"payment_in_progress"}
            if outcome not in ("cancelled","already_closed") or await state(session)!="closed":
                return blocked
            return await close(session)
        except Exception:
            return blocked
    for _ in range(4):
        ref=deps.new_attempt_ref()
        if not _id(ref):
            raise ValueError("Invalid payment attempt reference")
        result=own_record(await deps.store.reserve({**reservation,"attemptRef":ref}))
        if result is None or type(result.get("kind")) is not str or result["kind"] not in ("reserved","existing"):
            return {"kind":"manual_review"}
        row=own_record(result.get("session"))
        if row is None:
            return {"kind":"manual_review"}
        if not all(_id(row.get(k)) for k in ("attemptId","orderId","provider","attemptRef")) or not _id(row.get("liveKey")) or row["liveKey"]!=reservation["liveKey"] or not safe_integer(row.get("amountMinor")) or row["amountMinor"]<=0 or not _currency(row.get("currency")) or not _date(row.get("createdAt")) or type(row.get("status")) is not str or row["status"] not in ("awaiting_payment","processing","manual_review") or not all(k in row for k in ("providerOrderId","checkoutUrl")):
            return {"kind":"manual_review"}
        provider_id,url=row["providerOrderId"],row["checkoutUrl"]
        if (provider_id is not None and not _id(provider_id)) or (url is not None and (type(url) is not str or not url)) or ((provider_id is None)!=(url is None)):
            return {"kind":"manual_review"}
        if row["orderId"]==reservation["orderId"] and (row["amountMinor"]!=reservation["amountMinor"] or row["currency"]!=reservation["currency"]):
            return {"kind":"manual_review"}
        if result["kind"]=="reserved" and (row["orderId"]!=reservation["orderId"] or row["provider"]!=reservation["provider"] or row["attemptRef"]!=ref or row["status"]!="awaiting_payment" or provider_id is not None):
            return {"kind":"manual_review"}
        session=MappingProxyType(row)
        outcome=await create(session) if result["kind"]=="reserved" else await existing(session)
        if outcome!="retry":
            return outcome
    return {"kind":"initiation_in_progress"}

def create_ing_provider_session_control(status: Callable[[str],Awaitable[Mapping[str,Any]]])->dict[str,Any]:
    async def read(session):
        if not session.get("providerOrderId"):
            return "unknown"
        result=own_record(await status(session["providerOrderId"]))
        if result is None:
            return "unknown"
        code=result.get("orderStatus")
        if type(code) not in (int,float):
            return "unknown"
        return "payable" if code==0 else "in_progress" if code==2 else "unknown"
    return {"replayableCreate":False,"readState":read}
