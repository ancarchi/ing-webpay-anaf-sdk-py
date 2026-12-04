"""Strict ING basic-status economic evidence matcher."""
from __future__ import annotations
import re
from typing import Any
from .payment_status_matcher import PaymentStatusMatchResult

_MAX=9007199254740991
_CURRENCY={"RON":946,"EUR":978}

def bounded_id(value: object)->bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",value) is not None

def safe_integer(value: object)->bool:
    return type(value) in (int,float) and -_MAX<=value<=_MAX and int(value)==value

def _number(value: object)->int | None:
    if safe_integer(value) and value>=0:
        return int(value)
    if type(value) is str and re.fullmatch(r"[0-9]+",value):
        normalized=value.lstrip("0") or "0"
        if len(normalized)<=16:
            n=int(normalized)
            if n<=_MAX:
                return n
    return None

def own_record(value: object)->dict | None:
    if type(value) is not dict or any(type(k) is not str for k in value):
        return None
    return dict(value)

def _provider_order(value: object)->bool:
    return type(value) is str and 1<=len(value.encode("utf-16-le",errors="surrogatepass"))//2<=32 and not re.search(r"[\x00-\x1f\x7f]",value)

class IngWebPayStatusMatcher:
    def match(self,input: Any)->PaymentStatusMatchResult:
        envelope=own_record(input)
        if envelope is None:
            return {"status":"invalid_response"}
        expected=own_record(envelope.get("expected"))
        if expected is None or not bounded_id(expected.get("externalOrderId")) or not safe_integer(expected.get("amountMinor")) or expected["amountMinor"]<=0 or type(expected.get("currency")) is not str or expected["currency"] not in ("RON","EUR"):
            return {"status":"invalid_expected_payment"}
        response=own_record(envelope.get("response"))
        if response is None:
            return {"status":"invalid_response"}
        error=_number(response.get("ErrorCode"))
        if error is None:
            return {"status":"invalid_response"}
        if error:
            return {"status":"provider_error","errorCode":error}
        status=_number(response.get("OrderStatus"))
        amount=_number(response.get("Amount"))
        deposit=_number(response.get("depositAmount"))
        currency=_number(response.get("currency"))
        if status is None or status>6 or amount is None or amount<=0 or deposit is None or currency is None:
            return {"status":"invalid_response"}
        if currency!=_CURRENCY[expected["currency"]]:
            return {"status":"mismatch","reason":"currency"}
        if amount!=expected["amountMinor"]:
            return {"status":"mismatch","reason":"amount"}
        if status in (0,1,5):
            return {"status":"pending","providerStatus":status}
        if status in (3,4,6):
            return {"status":"not_paid","providerStatus":status}
        if status!=2:
            return {"status":"invalid_response"}
        if deposit!=expected["amountMinor"]:
            return {"status":"mismatch","reason":"deposit_amount"}
        order=response.get("OrderNumber")
        if not _provider_order(order):
            return {"status":"invalid_response"}
        return {"status":"matched_success","observation":{"provider":"ing_webpay","requestedExternalOrderId":expected["externalOrderId"],"providerOrderNumber":order,"providerStatus":2,"amountMinor":amount,"depositedAmountMinor":deposit,"currency":expected["currency"]}}

def create_ing_webpay_status_matcher()->IngWebPayStatusMatcher:
    return IngWebPayStatusMatcher()
