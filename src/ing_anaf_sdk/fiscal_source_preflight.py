"""Exact order/pricing/buyer/version correlation and approved VAT treatment."""
from __future__ import annotations
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any,TypedDict,Literal
import hashlib,json,re,math
from .fiscal_identity import normalize_cui
from .fiscal_buyer import validate_fiscal_buyer,FiscalBuyerProfile

_MAX=9007199254740991
class FiscalOrderLine(TypedDict):
    lineId: str
    skuId: str
    quantity: int
    kind: Literal["paid","promotional_free"]
class FiscalPriceLine(FiscalOrderLine):
    unitPriceMinor: int
    lineGrossMinor: int
class ApprovedFiscalTaxProfile(TypedDict):
    skuId: str
    version: int
    approved: bool
    vatRateBasisPoints: int
    priceIncludesVat: bool

class _FiscalSourceOrder(TypedDict):
    orderId: str
    accountScope: str
    buyerAccountId: str
    version: int
    status: Literal["confirmed","pending","cancelled"]
    lines: list[FiscalOrderLine]

class _FiscalSourcePricing(TypedDict):
    orderId: str
    accountScope: str
    orderVersion: int
    currency: Literal["RON","EUR"]
    grossTotalMinor: int
    lines: list[FiscalPriceLine]

class _FiscalBuyerBinding(TypedDict):
    accountScope: str
    buyerAccountId: str
    orderId: str
    orderVersion: int

class FiscalSourceEvidence(TypedDict):
    order: _FiscalSourceOrder
    pricing: _FiscalSourcePricing
    issuerCui: str
    buyer: FiscalBuyerProfile | None
    buyerBinding: _FiscalBuyerBinding
    taxProfiles: list[ApprovedFiscalTaxProfile]

FiscalPreflightBlocker = Literal["INVALID_SOURCE","ORDER_NOT_CONFIRMED","ORDER_VERSION_CHANGED",
    "SOURCE_IDENTITY_MISMATCH","COMMERCIAL_EVIDENCE_MISMATCH","SKU_PROFILE_INVALID",
    "SKU_PROFILE_MISSING","BUYER_IDENTITY_MISSING"]

class _FiscalCandidateLine(TypedDict):
    lineId: str
    skuId: str
    quantity: int
    unitNetAmountMinor: int
    vatRateBasisPoints: int
    taxProfileVersion: int

class FiscalSourceCandidate(TypedDict):
    """Logical candidate schema; actual candidate and nested records are read-only mappings."""
    orderId: str
    orderVersion: int
    accountScope: str
    buyerAccountId: str
    issuerCui: str
    currency: Literal["RON","EUR"]
    buyer: Mapping[str,Any]
    netAmountMinor: int
    vatAmountMinor: int
    grossAmountMinor: int
    lines: tuple[Mapping[str,Any], ...]

class _FiscalPreflightBlocked(TypedDict):
    status: Literal["blocked"]
    reason: FiscalPreflightBlocker

class _FiscalPreflightCandidate(TypedDict):
    status: Literal["candidate_only"]
    candidate: Mapping[str,Any]
    fingerprint: str

FiscalPreflightResult = _FiscalPreflightBlocked | _FiscalPreflightCandidate

def _id(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",v) is not None
def _int(v): return type(v) is int and 0<=v<=_MAX
def _pos(v): return _int(v) and v>0
def _block(reason: FiscalPreflightBlocker)->_FiscalPreflightBlocked: return {"status":"blocked","reason":reason}

def _copy(raw):
    remaining=4096
    def walk(v,depth):
        nonlocal remaining
        remaining-=1
        if remaining<0 or depth>6: raise ValueError()
        if v is None or type(v) is bool: return v
        if type(v) is int and -_MAX<=v<=_MAX: return v
        if type(v) is float and math.isfinite(v) and abs(v)<=_MAX: return v
        if type(v) is str and len(v.encode("utf-16-le",errors="surrogatepass"))//2<=4096: return v
        if type(v) is list and len(v)<=128: return [walk(x,depth+1) for x in v]
        if type(v) is dict and len(v)<=32:
            if any(type(k) is not str or len(k.encode("utf-16-le",errors="surrogatepass"))//2>128 or k in ("__proto__","constructor","prototype") for k in v): raise ValueError()
            return {k:walk(x,depth+1) for k,x in v.items()}
        raise ValueError()
    try:
        v=walk(raw,0)
        return v if type(v) is dict else None
    except Exception: return None

def prepare_fiscal_source_candidate(raw: object)->FiscalPreflightResult:
    value=_copy(raw)
    if not value: return _block("INVALID_SOURCE")
    order,pricing,buyer,binding,profiles=(value.get(k) for k in ("order","pricing","buyer","buyerBinding","taxProfiles"))
    issuer=normalize_cui(value["issuerCui"]) if isinstance(value.get("issuerCui"),str) else None
    if not isinstance(order,dict) or not isinstance(pricing,dict) or not isinstance(order.get("lines"),list) or not isinstance(pricing.get("lines"),list) or not isinstance(profiles,list) or not all(_id(order.get(k)) for k in ("orderId","accountScope","buyerAccountId")) or not _pos(order.get("version")) or not issuer or not 1<=len(order["lines"])<=128 or len(pricing["lines"])!=len(order["lines"]) or len(profiles)>128 or pricing.get("currency") not in ("RON","EUR"):
        return _block("INVALID_SOURCE")
    if order.get("status")!="confirmed": return _block("ORDER_NOT_CONFIRMED")
    if pricing.get("orderId")!=order["orderId"] or type(pricing.get("orderVersion")) is not int or pricing["orderVersion"]!=order["version"]: return _block("ORDER_VERSION_CHANGED")
    if pricing.get("accountScope")!=order["accountScope"] or not isinstance(binding,dict) or any(binding.get(k)!=order[k] for k in ("accountScope","buyerAccountId","orderId")) or type(binding.get("orderVersion")) is not int or binding["orderVersion"]!=order["version"]: return _block("SOURCE_IDENTITY_MISMATCH")
    validated=validate_fiscal_buyer(buyer) if buyer else None
    if not validated or validated.get("kind")!="valid": return _block("BUYER_IDENTITY_MISSING")
    if not _pos(pricing.get("grossTotalMinor")): return _block("COMMERCIAL_EVIDENCE_MISMATCH")
    priced={}
    for line in pricing["lines"]:
        if not isinstance(line,dict) or not _id(line.get("lineId")) or not _id(line.get("skuId")) or line["lineId"] in priced or not _pos(line.get("quantity")) or not _int(line.get("unitPriceMinor")) or not _int(line.get("lineGrossMinor")): return _block("COMMERCIAL_EVIDENCE_MISMATCH")
        priced[line["lineId"]]=line
    tax={}
    for profile in profiles:
        if not isinstance(profile,dict) or not _id(profile.get("skuId")) or profile["skuId"] in tax or not _pos(profile.get("version")) or profile.get("approved") is not True or not _int(profile.get("vatRateBasisPoints")) or profile["vatRateBasisPoints"]>10000 or type(profile.get("priceIncludesVat")) is not bool: return _block("SKU_PROFILE_INVALID")
        tax[profile["skuId"]]=profile
    if any(not isinstance(l,dict) or not _id(l.get("lineId")) for l in order["lines"]): return _block("COMMERCIAL_EVIDENCE_MISMATCH")
    net_total=vat_total=gross_total=0
    seen=set()
    output=[]
    for line in sorted(order["lines"],key=lambda l:l["lineId"]):
        lid=line["lineId"]
        sku=line.get("skuId")
        q=line.get("quantity")
        kind=line.get("kind")
        if not _id(sku) or lid in seen or not _pos(q) or kind not in ("paid","promotional_free"): return _block("COMMERCIAL_EVIDENCE_MISMATCH")
        seen.add(lid)
        p=priced.get(lid)
        if not p or p["skuId"]!=sku or p["quantity"]!=q or p.get("kind")!=kind or (kind=="paid" and p["unitPriceMinor"]<=0) or (kind=="promotional_free" and p["unitPriceMinor"]!=0): return _block("COMMERCIAL_EVIDENCE_MISMATCH")
        profile=tax.get(sku)
        if not profile: return _block("SKU_PROFILE_MISSING")
        rate=profile["vatRateBasisPoints"]
        divisor=10000+rate
        unit=(p["unitPriceMinor"]*10000+divisor//2)//divisor if profile["priceIncludesVat"] else p["unitPriceMinor"]
        net=unit*q
        vat=(net*rate+5000)//10000
        gross=net+vat
        if not _int(unit) or not _int(net) or not _int(gross) or gross!=p["lineGrossMinor"]: return _block("COMMERCIAL_EVIDENCE_MISMATCH")
        net_total+=net;vat_total+=vat;gross_total+=gross
        if gross_total>_MAX: return _block("COMMERCIAL_EVIDENCE_MISMATCH")
        output.append({"lineId":lid,"skuId":sku,"quantity":q,"unitNetAmountMinor":unit,"vatRateBasisPoints":rate,"taxProfileVersion":profile["version"]})
    if len(seen)!=len(priced) or len(tax)!=len({l["skuId"] for l in order["lines"]}) or gross_total!=pricing["grossTotalMinor"] or max(net_total,vat_total)>_MAX: return _block("COMMERCIAL_EVIDENCE_MISMATCH")
    candidate={"orderId":order["orderId"],"orderVersion":order["version"],"accountScope":order["accountScope"],"buyerAccountId":order["buyerAccountId"],"issuerCui":issuer,"currency":pricing["currency"],"buyer":validated["profile"],"netAmountMinor":net_total,"vatAmountMinor":vat_total,"grossAmountMinor":gross_total,"lines":output}
    raw_json=json.dumps(["fiscal-preflight:v2",candidate],ensure_ascii=False,separators=(",",":"))
    raw_json=re.sub(r"[\ud800-\udfff]",lambda m:"\\u%04x"%ord(m[0]),raw_json)
    # Hash the plain JSON representation first; freeze the exact hashed facts.
    candidate["buyer"]=MappingProxyType(dict(candidate["buyer"]))
    candidate["lines"]=tuple(MappingProxyType(dict(line)) for line in output)
    return {"status":"candidate_only","candidate":MappingProxyType(candidate),"fingerprint":hashlib.sha256(raw_json.encode()).hexdigest()}
