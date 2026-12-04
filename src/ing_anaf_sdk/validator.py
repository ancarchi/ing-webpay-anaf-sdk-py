"""Advisory public ANAF XML validation; does not register invoices."""
from __future__ import annotations
import asyncio
import re
from typing import TypedDict,Literal
from .http_transport import BoundedHttpTransport,HttpTransport,_await_before,_checked_response
from .strict_json import parse_strict_provider_json

ANAF_VALIDATOR_BASE_URL = "https://webservicesp.anaf.ro/prod/FCTEL/rest/validare"
_MAX_XML = 5*1024*1024
_MAX_RESPONSE = 1024*1024


class AnafValidationResult(TypedDict):
    valid: bool
    standard: Literal["FACT1","FCN"]
    messages: list[str]
    ruleCodes: list[str]

class AnafValidationUnavailable(Exception):
    pass


def detect_fiscal_validation_standard(xml: str) -> Literal["FACT1","FCN"]:
    if type(xml) is not str or not xml or len(xml)>_MAX_XML:
        raise AnafValidationUnavailable("Invalid or unsupported XML document")
    try:
        encoded=xml.encode("utf-8")
    except UnicodeError:
        raise AnafValidationUnavailable("Invalid XML encoding") from None
    if len(encoded)>_MAX_XML or re.search(r"<!DOCTYPE|<!ENTITY",xml,re.I):
        raise AnafValidationUnavailable("Invalid or unsupported XML document")
    root = re.match(r"^\s*(?:<\?xml\s[^>]{0,300}\?>\s*)?<(?:(?:[A-Za-z_][A-Za-z0-9_.-]*):)?(Invoice|CreditNote)(?=[\s/>])",xml[:1024].removeprefix("\ufeff"))
    if not root:
        raise AnafValidationUnavailable("Unsupported UBL document root")
    return "FACT1" if root[1]=="Invoice" else "FCN"


async def validate_anaf_xml(xml: str, transport: HttpTransport | None = None) -> AnafValidationResult:
    standard=detect_fiscal_validation_standard(xml)
    transport=transport if transport is not None else BoundedHttpTransport()
    try:
        deadline=asyncio.get_running_loop().time()+60
        response=await _await_before(deadline,lambda:transport.request(method="POST",url=f"{ANAF_VALIDATOR_BASE_URL}/{standard}",
                headers={"content-type":"text/plain"},body=xml.encode("utf-8"),timeout_ms=60_000,max_bytes=_MAX_RESPONSE))
        response=_checked_response(response,_MAX_RESPONSE)
        if response.redirected or not 200<=response.status<300:
            raise ValueError()
        data=parse_strict_provider_json(response.body.decode("utf-8"))
    except Exception:
        raise AnafValidationUnavailable("ANAF validation transport or response could not be verified") from None
    if not isinstance(data,dict) or data.get("stare") not in ("ok","nok"):
        raise AnafValidationUnavailable("ANAF validation status is missing or unknown")
    raw=data.get("Messages",[])
    if not isinstance(raw,list) or len(raw)>256:
        raise AnafValidationUnavailable("Invalid ANAF validation messages")
    messages=[]
    codes=[]
    for item in raw:
        if not isinstance(item,dict):
            raise AnafValidationUnavailable("Invalid ANAF validation message")
        if "message" not in item:
            continue
        value=item["message"]
        if not isinstance(value,str) or len(value.encode("utf-16-le",errors="surrogatepass"))//2>4096:
            raise AnafValidationUnavailable("Invalid ANAF validation message text")
        if not value:
            continue
        messages.append(value)
        match=re.search(r"(?:^|[;\s])codEroare\s*=\s*([A-Za-z0-9_-]{1,64})",value)
        if match and match[1] not in codes:
            codes.append(match[1])
    return {"valid":data["stare"]=="ok","standard":standard,"messages":messages,"ruleCodes":codes}
