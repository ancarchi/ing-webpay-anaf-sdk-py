"""Fiscal buyer preflight, encrypted snapshots and masked UI previews."""
from __future__ import annotations
from collections.abc import Mapping
import json
import os
import re
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal,NotRequired
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .fiscal_identity import normalize_cui,normalize_cnp,iso_county_code,cius_city_name
from .secret_vault import _encode,_decode

_SCOPE=re.compile(r"[A-Za-z0-9._:@-]{1,128}")
_CONTROL=re.compile(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]")


def _length(value: str)->int:
    return len(value.encode("utf-16-le",errors="surrogatepass"))//2


def _record(value):
    # SDK-created read-only snapshots remain supported for downstream callers.
    if type(value) not in (dict,MappingProxyType) or any(type(k) is not str for k in value):
        return None
    return dict(value)


class _BuyerAddress(TypedDict):
    name: str
    street: str
    city: str
    county: str

class _CompanyBuyer(_BuyerAddress):
    type: Literal["company"]
    companyCui: str
    registrationNumber: NotRequired[str]

class _IndividualBuyer(_BuyerAddress):
    type: Literal["individual"]
    personalTaxId: NotRequired[str]

FiscalBuyerInput = _CompanyBuyer | _IndividualBuyer
# The validated profile has the same shape but normalized identifiers/address.
FiscalBuyerProfile = _CompanyBuyer | _IndividualBuyer

class _ValidFiscalBuyer(TypedDict):
    kind: Literal["valid"]
    profile: FiscalBuyerProfile

class _InvalidFiscalBuyer(TypedDict):
    kind: Literal["invalid"]
    fields: list[str]

FiscalBuyerValidation = _ValidFiscalBuyer | _InvalidFiscalBuyer

class EncryptedFiscalBuyerSnapshot(_BuyerAddress):
    """Logical record schema; snapshot_fiscal_buyer returns a read-only Mapping."""
    type: Literal["company","individual"]
    companyCui: NotRequired[str]
    registrationNumber: NotRequired[str]
    encryptedPersonalTaxId: NotRequired[str]

def validate_fiscal_buyer(input: Mapping[str,Any],policy: Mapping[str,Any] | None=None)->FiscalBuyerValidation:
    input=_record(input)
    policy={} if policy is None else _record(policy)
    if policy is None or ("requireIndividualTaxId" in policy and type(policy["requireIndividualTaxId"]) is not bool):
        return {"kind":"invalid","fields":["policy"]}
    if input is None or any(type(input.get(k)) is not str for k in ("name","street","city","county")):
        return {"kind":"invalid","fields":["profile"]}
    fields=[]
    name=input["name"].strip()
    street=input["street"].strip()
    if not 2<=_length(name)<=200 or _CONTROL.search(name):
        fields.append("name")
    if not 1<=_length(street)<=255 or _CONTROL.search(street):
        fields.append("street")
    county=iso_county_code(input["county"])
    if not county:
        fields.append("county")
    city=cius_city_name(input["city"],county) if county else None
    if not city or _length(city)>128 or _CONTROL.search(city):
        fields.append("city")
    kind=input.get("type")
    extra={}
    if type(kind) is not str:
        fields.append("type")
    elif kind=="company":
        cui=normalize_cui(input["companyCui"]) if type(input.get("companyCui")) is str else None
        if not cui:
            fields.append("companyCui")
        extra["companyCui"]=cui
        reg=input.get("registrationNumber")
        if "registrationNumber" in input and type(reg) is not str:
            fields.append("registrationNumber")
        elif type(reg) is str and reg.strip():
            reg=reg.strip()
            if _length(reg)>64 or _CONTROL.search(reg):
                fields.append("registrationNumber")
            extra["registrationNumber"]=reg
    elif kind=="individual":
        personal=input.get("personalTaxId")
        if "personalTaxId" in input and type(personal) is not str:
            fields.append("personalTaxId")
        elif type(personal) is str and personal.strip():
            normalized=normalize_cnp(personal)
            if not normalized:
                fields.append("personalTaxId")
            else:
                extra["personalTaxId"]=normalized
        elif policy.get("requireIndividualTaxId"):
            fields.append("personalTaxId")
    else:
        fields.append("type")
    if fields or not city or not county:
        return {"kind":"invalid","fields":fields}
    return {"kind":"valid","profile":{"type":kind,"name":name,"street":street,"city":city,"county":county,**extra}}


class FiscalBuyerCipher:
    def __init__(self,key: bytes,account_scope: str,record_scope: str):
        if type(key) not in (bytes,bytearray) or len(key)!=32 or type(account_scope) is not str or not _SCOPE.fullmatch(account_scope) or type(record_scope) is not str or not _SCOPE.fullmatch(record_scope):
            raise ValueError("Invalid fiscal identity encryption scope")
        self._aad=json.dumps(["anaf-buyer:v2",account_scope,record_scope],separators=(",",":"),ensure_ascii=False).encode()
        self._key=bytes(key)

    def seal(self,plaintext: str)->str:
        if type(plaintext) is not str or not re.fullmatch(r"[0-9]{13}",plaintext):
            raise ValueError("Invalid personal tax identifier")
        nonce=os.urandom(12)
        encrypted=AESGCM(self._key).encrypt(nonce,plaintext.encode(),self._aad)
        return "v2."+".".join(map(_encode,(nonce,encrypted[-16:],encrypted[:-16])))

    def open(self,envelope: str)->str:
        try:
            if type(envelope) is not str or len(envelope)>256:
                raise ValueError()
            version,*parts=envelope.split(".")
            if version!="v2" or len(parts)!=3 or not all(parts):
                raise ValueError()
            nonce,tag,payload=map(_decode,parts)
            if len(nonce)!=12 or len(tag)!=16 or len(payload)!=13:
                raise ValueError()
            plaintext=AESGCM(self._key).decrypt(nonce,payload+tag,self._aad).decode()
            if not normalize_cnp(plaintext):
                raise ValueError()
            return plaintext
        except Exception:
            raise ValueError("Fiscal buyer identity authentication failed") from None


def create_fiscal_buyer_cipher(key: bytes,account_scope: str,record_scope: str)->FiscalBuyerCipher:
    return FiscalBuyerCipher(key,account_scope,record_scope)


class Sealer(Protocol):
    def seal(self,plaintext: str)->str: ...


class Opener(Protocol):
    def open(self,envelope: str)->str: ...


def snapshot_fiscal_buyer(profile: Mapping[str,Any],cipher: Sealer)->Mapping[str,Any]:
    validated=validate_fiscal_buyer(profile)
    if validated["kind"]!="valid":
        raise ValueError("Invalid fiscal buyer profile")
    profile=validated["profile"]
    common={k:profile[k] for k in ("type","name","street","city","county")}
    if profile["type"]=="company":
        common["companyCui"]=profile["companyCui"]
        if profile.get("registrationNumber"):
            common["registrationNumber"]=profile["registrationNumber"]
    elif profile.get("personalTaxId"):
        sealed=cipher.seal(profile["personalTaxId"])
        if type(sealed) is not str or not 1<=len(sealed)<=256 or profile["personalTaxId"] in sealed:
            raise ValueError("Invalid encrypted fiscal identity")
        common["encryptedPersonalTaxId"]=sealed
    return MappingProxyType(common)


def display_fiscal_buyer(profile: Mapping[str,Any])->dict[str,Any]:
    validated=validate_fiscal_buyer(profile)
    if validated["kind"]!="valid":raise ValueError("Invalid fiscal buyer profile")
    profile=validated["profile"]
    personal=profile.get("personalTaxId") if profile["type"]=="individual" else None
    return {"type":profile["type"],"name":profile["name"],"city":profile["city"],"county":profile["county"],
            "companyCui":profile.get("companyCui") if profile["type"]=="company" else None,
            "personalTaxId":personal[:2]+"*********"+personal[-2:] if personal else None}


def restore_fiscal_buyer(snapshot: object,cipher: Opener,policy: Mapping[str,Any] | None=None)->FiscalBuyerValidation:
    invalid={"kind":"invalid","fields":["snapshot"]}
    try:
        snapshot=_record(snapshot)
        if snapshot is None or type(snapshot.get("type")) is not str or snapshot["type"] not in ("company","individual") or any(type(snapshot.get(k)) is not str for k in ("name","street","city","county")) or "personalTaxId" in snapshot:
            return invalid
        common={k:snapshot[k] for k in ("type","name","street","city","county")}
        if snapshot["type"]=="company":
            if type(snapshot.get("companyCui")) is not str or "encryptedPersonalTaxId" in snapshot or ("registrationNumber" in snapshot and type(snapshot["registrationNumber"]) is not str):
                return invalid
            common["companyCui"]=snapshot["companyCui"]
            if "registrationNumber" in snapshot:
                common["registrationNumber"]=snapshot["registrationNumber"]
        else:
            if "companyCui" in snapshot or "registrationNumber" in snapshot:
                return invalid
            if "encryptedPersonalTaxId" in snapshot:
                envelope=snapshot["encryptedPersonalTaxId"]
                if type(envelope) is not str:
                    return invalid
                personal=cipher.open(envelope)
                if type(personal) is not str or not normalize_cnp(personal):
                    return invalid
                common["personalTaxId"]=personal
        return validate_fiscal_buyer(common,policy)
    except Exception:
        return invalid
