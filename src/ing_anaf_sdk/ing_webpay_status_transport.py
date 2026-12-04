"""Account-scoped, bounded basic ING status reads only."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass,field
from collections.abc import Awaitable,Callable,Mapping
from typing import Any,Literal,TypedDict
from urllib.parse import urlencode
from .http_transport import BoundedHttpTransport,HttpTransport,_await_before,_checked_response
from .strict_json import parse_strict_provider_json
from .ing_webpay_status_matcher import bounded_id,safe_integer

_ENDPOINT={"uat":"https://securepay-uat.ing.ro/mpi_uat/rest/getOrderStatus.do","live":"https://securepay.ing.ro/mpi/rest/getOrderStatus.do"}
_LIMIT=16384
_ALIASES=(("ErrorCode","errorCode"),("OrderStatus","orderStatus"),("OrderNumber","orderNumber"),("Amount","amount"),("depositAmount","DepositAmount"),("currency","Currency"))

class Credentials(TypedDict):
    userName: str
    password: str

@dataclass(frozen=True,slots=True)
class TransportOptions:
    environment: Literal["uat","live"]
    account_scope: str
    credentials: Callable[[],Awaitable[Credentials]]=field(repr=False)
    transport: HttpTransport | None=None
    timeout_ms: int=5000

def _credential(value: object)->bool:
    return type(value) is str and 1<=len(value)<=30 and all(32<=ord(c)<=126 for c in value)

def _same(a: Any,b: Any)->bool:
    if type(a) in (int,float) and type(b) in (int,float):
        return a==b
    return type(a) is type(b) and type(a) in (str,bool,type(None)) and a==b

class IngWebPayStatusTransport:
    def __init__(self,options: TransportOptions):
        if type(options) is not TransportOptions:
            raise ValueError("Invalid basic status transport configuration")
        self._options=TransportOptions(options.environment,options.account_scope,options.credentials,options.transport,options.timeout_ms)
        self._transport=options.transport if options.transport is not None else BoundedHttpTransport()

    async def read(self,input: Mapping[str,Any])->dict[str,Any]:
        unknown={"status":"outcome_unknown"}
        c=self._options
        try:
            # Only accept plain data; a mapping subclass can execute code during copying.
            if type(input) is not dict or any(type(k) is not str for k in input):
                return unknown
            requested=dict(input)
            order_id=requested.get("externalOrderId")
            if type(c.environment) is not str or c.environment not in ("uat","live") or not bounded_id(c.account_scope) or type(requested.get("environment")) is not str or requested["environment"]!=c.environment or type(requested.get("accountScope")) is not str or requested["accountScope"]!=c.account_scope or not bounded_id(order_id) or not safe_integer(c.timeout_ms) or not 1<=c.timeout_ms<=20000:
                return unknown
            deadline=asyncio.get_running_loop().time()+c.timeout_ms/1000
            credentials=await _await_before(deadline,c.credentials)
            if type(credentials) is not dict or any(type(k) is not str for k in credentials) or not _credential(credentials.get("userName")) or not _credential(credentials.get("password")):
                return unknown
            body=urlencode({"orderId":order_id,"userName":credentials["userName"],"password":credentials["password"]}).encode("ascii")
            result=await _await_before(deadline,lambda:self._transport.request(method="POST",url=_ENDPOINT[c.environment],headers={"content-type":"application/x-www-form-urlencoded","accept":"application/json"},body=body,timeout_ms=int(c.timeout_ms),max_bytes=_LIMIT))
            result=_checked_response(result,_LIMIT)
            if result.status!=200 or result.redirected or not result.body:
                return unknown
            fields=parse_strict_provider_json(result.body.decode("utf-8"))
            if type(fields) is not dict:
                return unknown
            for canonical,alias in _ALIASES:
                if alias in fields and (canonical not in fields or not _same(fields[canonical],fields[alias])):
                    return unknown
            return {"status":"received","requestedExternalOrderId":order_id,"response":{k:fields.get(k) for k,_ in _ALIASES}}
        except Exception:
            return unknown

def create_ing_webpay_status_transport(options: TransportOptions)->IngWebPayStatusTransport:
    return IngWebPayStatusTransport(options)
