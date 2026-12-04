"""Provider-neutral payment session contracts."""
from __future__ import annotations
from datetime import datetime
from collections.abc import Awaitable,Callable
from typing import Literal,TypedDict,NotRequired

ProviderId=str
LiveSessionStatus=Literal["awaiting_payment","processing","manual_review"]
ProviderSessionState=Literal["payable","in_progress","closed","unknown"]
ProviderCancellation=Literal["cancelled","already_closed","in_progress"]

class SessionRecord(TypedDict):
    attemptId: str
    orderId: str
    status: LiveSessionStatus
    provider: ProviderId
    attemptRef: str
    providerOrderId: str | None
    checkoutUrl: str | None
    createdAt: datetime

class ProviderSessionControl(TypedDict):
    replayableCreate: bool
    readState: Callable[[SessionRecord],Awaitable[ProviderSessionState]]
    cancel: NotRequired[Callable[[SessionRecord],Awaitable[ProviderCancellation]]]
