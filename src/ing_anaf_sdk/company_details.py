"""Public ANAF v9 company lookup with identity and VAT evidence checks."""
from __future__ import annotations
import asyncio
from datetime import datetime, timezone
import json
import re
from typing import Callable, TypedDict
from .anaf_client import AnafExplicitError,AnafAmbiguousError
from .anaf_timeout import anaf_timeout_ms
from .fiscal_identity import normalize_cui,iso_county_code,cius_city_name
from .registry_identity import parse_registry_identifiers,RegistryIdentifiers,TradeRegisterFormat
from .http_transport import BoundedHttpTransport,HttpTransport,_await_before,_checked_response
from .strict_json import parse_strict_provider_json

ENDPOINT="https://webservicesp.anaf.ro/api/PlatitorTvaRest/v9/tva"
_MAX_BYTES=256*1024


class AnafCompany(TypedDict):
    cui: str
    name: str
    tradeRegister: str
    tradeRegisterNumber: str | None
    tradeRegisterFormat: TradeRegisterFormat
    euid: str | None
    registeredOffice: str | None
    street: str
    city: str | None
    county: str | None
    vatRegistered: bool
    inactive: bool


def _matches(value: object,requested: str)->bool:
    if type(value) in (int,float):
        return value==int(requested)
    if isinstance(value,str):
        value=value.strip().upper().removeprefix("RO")
        return re.fullmatch(r"[0-9]{2,10}",value) is not None and int(value)==int(requested)
    return False


def _field(address: dict,key: str)->str:
    value=address.get(key)
    if value is None:
        return ""
    if not isinstance(value,str):
        raise AnafAmbiguousError("Invalid ANAF company address field.")
    return value


async def lookup_company(raw_cui: str,transport: HttpTransport | None=None,
                         now: Callable[[],datetime]=lambda:datetime.now(timezone.utc))->AnafCompany | None:
    cui=normalize_cui(raw_cui) if type(raw_cui) is str else None
    if not cui:
        raise AnafExplicitError("Invalid CUI.")
    request_date=now()
    if type(request_date) is not datetime or request_date.utcoffset() is None:
        raise AnafExplicitError("An aware lookup date is required.")
    day=request_date.astimezone(timezone.utc).date().isoformat()
    body=json.dumps([{"cui":int(cui),"data":day}],separators=(",",":")).encode()
    transport=transport if transport is not None else BoundedHttpTransport()
    timeout=anaf_timeout_ms()
    try:
        deadline=asyncio.get_running_loop().time()+timeout/1000
        response=await _await_before(deadline,lambda:transport.request(method="POST",url=ENDPOINT,
                headers={"content-type":"application/json","accept":"application/json"},
                body=body,timeout_ms=timeout,max_bytes=_MAX_BYTES))
        response=_checked_response(response,_MAX_BYTES)
        if response.redirected or not 200<=response.status<300:
            raise ValueError()
        envelope=parse_strict_provider_json(response.body.decode("utf-8"))
    except Exception:
        raise AnafAmbiguousError("ANAF company lookup could not be verified.") from None
    if not isinstance(envelope,dict):
        raise AnafAmbiguousError("Invalid ANAF company response envelope.")
    found=envelope.get("found",[])
    missing=envelope.get("notFound",[])
    if not isinstance(found,list) or not isinstance(missing,list) or not ("found" in envelope or "notFound" in envelope):
        raise AnafAmbiguousError("ANAF company response has an invalid result set.")
    if len(found)>1:
        raise AnafAmbiguousError("ANAF company response has multiple results for one CUI.")
    if not found:
        if len(missing)!=1 or not _matches(missing[0],cui):
            raise AnafAmbiguousError("ANAF company absence was not verified.")
        return None
    if missing:
        raise AnafAmbiguousError("ANAF company response has conflicting result lists.")
    record=found[0]
    if not isinstance(record,dict):
        raise AnafAmbiguousError("ANAF company result is not a valid record.")
    general=record.get("date_generale")
    if not isinstance(general,dict) or not _matches(general.get("cui"),cui):
        raise AnafAmbiguousError("ANAF company identity does not match requested CUI.")
    vat=record.get("inregistrare_scop_Tva")
    inactive=record.get("stare_inactiv")
    name=general.get("denumire")
    if not isinstance(vat,dict) or type(vat.get("scpTVA")) is not bool or not isinstance(inactive,dict) or type(inactive.get("statusInactivi")) is not bool or not isinstance(name,str) or not name.strip():
        raise AnafAmbiguousError("ANAF company fiscal status or legal name is incomplete.")
    address=record.get("adresa_sediu_social")
    if address is None:
        address={}
    if not isinstance(address,dict):
        raise AnafAmbiguousError("Invalid ANAF company address.")
    county=iso_county_code(_field(address,"scod_JudetAuto")) or iso_county_code(_field(address,"sdenumire_Judet"))
    city=cius_city_name(_field(address,"sdenumire_Localitate"),county) if county else None
    number=_field(address,"snumar_Strada")
    street=", ".join(x.strip() for x in (_field(address,"sdenumire_Strada"),"nr. "+number if number else "",_field(address,"sdetalii_Adresa")) if x.strip())
    office=", ".join(x.strip() for x in (_field(address,"sdenumire_Localitate"),_field(address,"sdenumire_Judet"),street) if x.strip()) or None
    trade=general.get("nrRegCom")
    trade=trade.strip() if isinstance(trade,str) else ""
    return {"cui":cui,"name":name.strip(),"tradeRegister":trade,**parse_registry_identifiers(trade),
            "registeredOffice":office,"street":street,"city":city,"county":county,
            "vatRegistered":vat["scpTVA"],"inactive":inactive["statusInactivi"]}
