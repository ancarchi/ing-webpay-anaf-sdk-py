"""Server-side ING WebPay transport. Does not issue payment entitlements."""
from __future__ import annotations
import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import json
import math
import os
import re
from typing import Any,Literal,NotRequired,TypedDict
from types import MappingProxyType
from urllib.parse import urlencode, urlsplit, parse_qsl
from .http_transport import BoundedHttpTransport, HttpTransport, _await_before, _checked_response
from .strict_json import parse_strict_provider_json
from .ing_webpay_status_transport import _credential

TEST_BASE_URL = "https://securepay-uat.ing.ro/mpi_uat/rest"
PRODUCTION_BASE_URL = "https://securepay.ing.ro/mpi/rest"
DEFAULT_ING_TIMEOUT_MS = 20_000
CURRENCY_CODES = MappingProxyType({"RON": "946", "EUR": "978"})
RECURRING_TYPE = "MANUAL"
_SALE = {"OrderType":"msfunding", "ProcessingCode":"000000", "3DSecureUsage":"YES"}
_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_ORDER_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SAFE = 9007199254740991


class IngExplicitError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)

    @property
    def retryable(self) -> bool:
        return self.code == "7"


class IngAmbiguousError(Exception):
    """Unknown outcome; caller must reconcile before retrying."""


@dataclass(frozen=True, slots=True)
class IngConfig:
    user_name: str = field(repr=False)
    password: str = field(repr=False)
    production: bool = False
    timeout_ms: int = DEFAULT_ING_TIMEOUT_MS
    merchant_supplies_order_number: bool = False
    reverse_enabled: bool = False


def config_from_environment(environment: Mapping[str, str] | None = None) -> IngConfig:
    env = os.environ if environment is None else environment
    user = env.get("ING_API_USER", "").strip()
    password = env.get("ING_API_PASSWORD", "").strip()
    if not user or not password:
        raise ValueError("ING WebPay merchant credentials are missing")
    try:
        raw = float(env.get("ING_TIMEOUT_MS", "0"))
    except ValueError:
        raw = 0
    timeout = raw if math.isfinite(raw) and raw > 0 else DEFAULT_ING_TIMEOUT_MS
    return IngConfig(user, password, env.get("ING_ENV", "").strip() == "live",
                     timeout, env.get("ING_MERCHANT_ORDER_NUMBER_ENABLED") == "true",
                     env.get("ING_REVERSE_ENABLED") == "true")


def _integer(v: Any) -> bool:
    return type(v) in (int, float) and -_SAFE <= v <= _SAFE and int(v) == v


def _identifier(v: Any, pattern: re.Pattern = _ID) -> bool:
    return type(v) is str and pattern.fullmatch(v) is not None


def currency_from_code(code: str | None) -> str | None:
    return next((k for k, v in CURRENCY_CODES.items() if v == code), code)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _alias(data: Mapping[str, Any], names: tuple[str, ...], converter: Any) -> Any:
    values = [converter(data[k]) for k in names if k in data]
    if len(set(values)) > 1:
        raise IngAmbiguousError("Conflicting bank response aliases")
    return values[0] if values else None


def _string(v: Any) -> str | None:
    if isinstance(v, str) and v.strip():
        return v.strip()
    return str(int(v)) if _integer(v) else None


def _number(v: Any) -> int | None:
    if _integer(v):
        return int(v)
    if isinstance(v, str) and re.fullmatch(r"-?[0-9]+", v):
        try:
            n = int(v)
        except ValueError:
            return None
        return n if _integer(n) else None
    return None


def _read_string(data: Mapping[str, Any], *names: str) -> str | None:
    return _alias(data, names, _string)


def _read_integer(data: Mapping[str, Any], *names: str) -> int | None:
    return _alias(data, names, _number)


def _local(message: str) -> IngExplicitError:
    return IngExplicitError("local", message)


def _require_order_id(order_id: Any) -> str:
    if not _identifier(order_id, _ORDER_ID):
        raise _local("Invalid bank order ID")
    return order_id


def _secure_return_url(value: str) -> None:
    try:
        if type(value) is not str or not 1<=len(value)<=2048:
            raise ValueError()
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None or url.fragment or "#" in value:
            raise ValueError()
        _ = url.port
        if re.search(r"[\x00-\x20\x7f\\]", value):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise _local("Invalid payment return URL") from None


def _validate_hosted_checkout(value: str, config: IngConfig, order_id: str) -> None:
    if not value or len(value) > 2048 or value != value.strip() or not _identifier(order_id, _ORDER_ID):
        raise IngAmbiguousError("Invalid hosted checkout reference")
    try:
        url = urlsplit(value)
        host = "securepay.ing.ro" if config.production else "securepay-uat.ing.ro"
        prefix = "/mpi/merchants/" if config.production else "/mpi_uat/merchants/"
        query = parse_qsl(url.query, keep_blank_values=True)
        if (url.scheme != "https" or url.hostname != host or url.port not in (None, 443)
            or url.username is not None or url.password is not None or "#" in value
            or re.search(r"[\x00-\x20\x7f\\]", value)
            or not url.path.startswith(prefix) or not re.search(r"/payment_(ro|en)\.html$", url.path)
            or any(part in (".", "..") or "%2e" in part.lower() for part in url.path.split("/"))
            or query != [("mdOrder", order_id)]):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise IngAmbiguousError("Untrusted or mismatched hosted checkout URL") from None


def format_ing_date(d: datetime) -> str:
    if not isinstance(d, datetime) or d.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    d = d.astimezone(timezone.utc)
    return f"{d.year:04d}{d.month:02d}{d.day:02d}"


def mandate_end_date(start: datetime, years: int = 3) -> datetime:
    if start.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    start = start.astimezone(timezone.utc)
    return start.replace(month=1, day=1, year=start.year + years).replace(month=start.month) + timedelta(days=start.day - 1)


class PaymentRegistration(TypedDict):
    orderId: str
    formUrl: str


class OrderStatus(TypedDict):
    """Normalized but untrusted evidence, not a payment authorization."""
    orderStatus: int | None
    orderNumber: str | None
    amountMinor: int | None
    depositAmountMinor: NotRequired[int]
    currency: str | None
    maskedCard: str | None
    bindingId: str | None
    recurrenceId: str | None
    clientId: str | None


class RegistrationParams(TypedDict):
    """Python keyword arguments for initiate/preauthorize; not a wire object."""
    order_number: str
    amount_minor: int
    currency: Literal["RON","EUR"]
    description: str
    return_url: str
    client_id: NotRequired[str | None]
    recurrence: NotRequired[tuple[datetime,datetime] | None]
    reconciliation_id: NotRequired[str | None]


class IngWebPayClient:
    def __init__(self, config: IngConfig, transport: HttpTransport | None = None):
        if type(config) is not IngConfig or any(type(v) is not bool for v in (config.production,config.merchant_supplies_order_number,config.reverse_enabled)):
            raise _local("Invalid ING environment or capability")
        self._config = IngConfig(config.user_name,config.password,config.production,config.timeout_ms,config.merchant_supplies_order_number,config.reverse_enabled)
        self._transport = transport if transport is not None else BoundedHttpTransport()

    @property
    def production(self) -> bool:
        return self._config.production

    @property
    def allowed_hosts(self) -> list[str]:
        return ["securepay.ing.ro" if self.production else "securepay-uat.ing.ro"]

    async def _request(self, endpoint: str, fields: dict[str, str]) -> dict[str, Any]:
        c = self._config
        if not _credential(c.user_name) or not _credential(c.password) or not _integer(c.timeout_ms) or not 1 <= c.timeout_ms <= 60000:
            raise _local("Invalid ING credentials or timeout configuration")
        try:
            body = urlencode({"userName":c.user_name,"password":c.password,**fields}).encode("ascii")
        except (UnicodeError,ValueError,TypeError):
            raise _local("Invalid ING request encoding") from None
        try:
            deadline = asyncio.get_running_loop().time() + c.timeout_ms / 1000
            response = await _await_before(deadline, lambda: self._transport.request(
                method="POST", url=(PRODUCTION_BASE_URL if c.production else TEST_BASE_URL)+"/"+endpoint,
                headers={"content-type":"application/x-www-form-urlencoded","accept":"application/json"},
                body=body, timeout_ms=int(c.timeout_ms), max_bytes=256*1024))
            response = _checked_response(response,256*1024)
            if response.redirected or 300 <= response.status < 400:
                raise ValueError()
            data = parse_strict_provider_json(response.body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
        except Exception:
            raise IngAmbiguousError("ING WebPay request or response could not be verified") from None
        codes = []
        for key in ("errorCode", "ErrorCode"):
            if key in data:
                v = data[key]
                if isinstance(v, str) and re.fullmatch(r"[0-9]{1,8}", v):
                    codes.append(v)
                elif _integer(v) and 0 <= v <= 99_999_999:
                    codes.append(str(int(v)))
                else:
                    raise IngAmbiguousError("Invalid bank error code")
        if len(set(codes)) > 1:
            raise IngAmbiguousError("Conflicting bank error codes")
        code = codes[0] if codes else None
        if not 200 <= response.status < 300:
            raise IngAmbiguousError(f"ING WebPay: HTTP {response.status} at {endpoint}")
        if code is not None and code != "0":
            raise IngExplicitError(code, f"ING rejected {endpoint}")
        if endpoint != "getOrderStatusExtended.do" and code != "0":
            raise IngAmbiguousError("Missing explicit bank operation acknowledgement")
        return data

    def _validate_payment(self, order_number: str, amount_minor: int, currency: str) -> None:
        if self._config.merchant_supplies_order_number is not True:
            raise _local("Merchant order-number capability is not enabled")
        if not _identifier(order_number) or not _integer(amount_minor) or amount_minor <= 0:
            raise _local("Invalid payment order or amount")
        if type(currency) is not str or currency not in ("RON","EUR"):
            raise _local("Unsupported ING payment currency")

    async def _register(self, endpoint: str, *, order_number: str, amount_minor: int,
                        currency: str, description: str, return_url: str, client_id: str | None = None,
                        recurrence: tuple[datetime, datetime] | None = None,
                        reconciliation_id: str | None = None) -> PaymentRegistration:
        self._validate_payment(order_number, amount_minor, currency)
        _secure_return_url(return_url)
        if type(description) is not str or not description or len(description.encode("utf-16-le", errors="surrogatepass"))//2 > 255 or re.search(r"[\x00-\x1f\x7f]",description):
            raise _local("Invalid payment description")
        if client_id is not None and not _identifier(client_id):
            raise _local("Invalid client identifier")
        if reconciliation_id is not None and not _identifier(reconciliation_id):
            raise _local("Invalid reconciliation identifier")
        fields = {"orderNumber":order_number,"amount":str(int(amount_minor)),"currency":CURRENCY_CODES[currency],
                  "description":description,"returnUrl":return_url,"language":"ro"}
        if recurrence is not None:
            try:
                start, end = recurrence
                if start.utcoffset() is None or end.utcoffset() is None or start >= end:
                    raise ValueError()
                dates = format_ing_date(start), format_ing_date(end)
            except (TypeError, ValueError, AttributeError, OverflowError):
                raise _local("Invalid recurring mandate dates") from None
            fields.update({"clientId":client_id if client_id is not None else "0","recurrenceType":RECURRING_TYPE,
                           "recurrenceStartDate":dates[0],"recurrenceEndDate":dates[1],
                           "jsonParams":_json({**_SALE,"InternalTransactionID":reconciliation_id if reconciliation_id is not None else order_number})})
        else:
            fields.update({"orderBundle":"{}","jsonParams":_json({"FORCE_3DS2":"true"})})
        if reconciliation_id:
            fields["reconciliationId"] = reconciliation_id[-20:]
        data = await self._request(endpoint, fields)
        order_id = _read_string(data,"orderId","OrderId")
        form_url = _read_string(data,"formUrl","FormUrl")
        if not order_id or not form_url:
            raise IngAmbiguousError("ING WebPay: incomplete registration response")
        _validate_hosted_checkout(form_url,self._config,order_id)
        return {"orderId":order_id,"formUrl":form_url}

    async def initiate(self, *, order_number: str, amount_minor: int, currency: str,
                       description: str, return_url: str, client_id: str | None = None,
                       recurrence: tuple[datetime, datetime] | None = None,
                       reconciliation_id: str | None = None) -> PaymentRegistration:
        return await self._register("register.do",order_number=order_number,amount_minor=amount_minor,currency=currency,
                                    description=description,return_url=return_url,client_id=client_id,
                                    recurrence=recurrence,reconciliation_id=reconciliation_id)

    async def preauthorize(self, *, order_number: str, amount_minor: int, currency: str,
                           description: str, return_url: str, client_id: str | None = None,
                           recurrence: tuple[datetime, datetime] | None = None,
                           reconciliation_id: str | None = None) -> PaymentRegistration:
        if recurrence is not None:
            raise _local("preauthorization cannot be combined with a recurring-card mandate")
        return await self._register("registerPreAuth.do",order_number=order_number,amount_minor=amount_minor,currency=currency,
                                    description=description,return_url=return_url,client_id=client_id,
                                    reconciliation_id=reconciliation_id)

    async def capture(self, order_id: str, amount_minor: int | None = None) -> None:
        if amount_minor is not None and (not _integer(amount_minor) or amount_minor < 0):
            raise _local("Invalid capture amount")
        await self._request("deposit.do",{"orderId":_require_order_id(order_id),"amount":str(int(amount_minor or 0)),"language":"ro"})

    async def reverse(self, order_id: str) -> None:
        if self._config.reverse_enabled is not True:
            raise _local("ING reversal is disabled for this merchant")
        await self._request("reverse.do",{"orderId":_require_order_id(order_id)})

    async def status(self, order_id: str) -> OrderStatus:
        data = await self._request("getOrderStatusExtended.do",{"orderId":_require_order_id(order_id),"language":"ro"})
        def nested(*keys: str) -> list[dict]:
            result = [data[k] for k in keys if k in data]
            if any(not isinstance(v,dict) for v in result):
                raise IngAmbiguousError("Invalid bank nested evidence")
            return result
        def consistent(objects: list[dict], *keys: str) -> str | None:
            values = [_read_string(o,*keys) for o in objects if any(k in o for k in keys)]
            if len(set(values))>1:
                raise IngAmbiguousError("Contradictory nested bank evidence")
            return values[0] if values else None
        cards = nested("cardAuthInfo","CardAuthInfo")
        bindings = nested("bindingInfo","BindingInfo")
        deposit=_read_integer(data,"depositAmount","DepositAmount")
        if any(k in data for k in ("depositAmount","DepositAmount")) and deposit is None:
            raise IngAmbiguousError("Malformed bank deposit evidence")
        return {"orderStatus":_read_integer(data,"orderStatus","OrderStatus"),
                "orderNumber":_read_string(data,"orderNumber","OrderNumber"),
                "amountMinor":_read_integer(data,"amount","Amount"),
                **({"depositAmountMinor":deposit} if deposit is not None else {}),
                "currency":currency_from_code(_read_string(data,"currency","Currency")),
                "maskedCard":consistent([*cards,data],"pan","Pan"),
                "bindingId":consistent([*bindings,data],"bindingId","BindingId"),
                "recurrenceId":_read_string(data,"recurrenceId","RecurrenceId"),
                "clientId":consistent([*bindings,data],"clientId","ClientId")}

    async def charge_with_binding(self, *, order_number: str, amount_minor: int, currency: str,
                                  binding_id: str, recurrence_id: str, reconciliation_id: str | None = None) -> dict[str,str]:
        self._validate_payment(order_number,amount_minor,currency)
        if reconciliation_id is not None and not _identifier(reconciliation_id):
            raise _local("Invalid reconciliation identifier")
        if not _identifier(binding_id) or not _identifier(recurrence_id):
            raise _local("Invalid recurring binding identifier")
        fields = {"orderNumber":order_number,"amount":str(int(amount_minor)),"currency":CURRENCY_CODES[currency],
                  "bindId":binding_id,"recurrenceType":RECURRING_TYPE,"recurrenceId":recurrence_id,
                  "createSubsequentRecurrentPayment":"true","jsonParams":_json({**_SALE,"InternalTransactionID":reconciliation_id if reconciliation_id is not None else order_number})}
        if reconciliation_id:
            fields["reconciliationId"] = reconciliation_id
        data = await self._request("oneStepPaymentWithBinding.do",fields)
        order_id = _read_string(data,"orderId","OrderId")
        if not _identifier(order_id,_ORDER_ID):
            raise IngAmbiguousError("ING WebPay: invalid recurring charge order ID")
        return {"orderId":order_id}

    async def unbind_card(self,binding_id: str) -> None:
        if not _identifier(binding_id):
            raise _local("Invalid card binding identifier")
        await self._request("unBindCard.do",{"bindingId":binding_id})


def create_ing_webpay_client(config: IngConfig, transport: HttpTransport | None = None) -> IngWebPayClient:
    return IngWebPayClient(config,transport)
