"""Deterministic HMAC audit chains. Durable append-only storage is a caller obligation."""
from __future__ import annotations
from collections.abc import Mapping,Sequence
from decimal import Decimal
import hashlib,hmac,json,math,re
from .ing_webpay_status_matcher import own_record
from typing import Any,TypedDict

AuditField=str|int|float|bool|None
class AuditEvent(TypedDict):
    sequence: int
    operationId: str
    actorId: str
    kind: str
    ledgerKinds: list[str]
    details: dict[str,AuditField]
class SignedAuditEvent(TypedDict):
    event: AuditEvent
    previousDigest: str
    digest: str
class AuditCheckpoint(TypedDict):
    sequence: int
    digest: str

AUDIT_GENESIS_DIGEST="0000000000000000000000000000000000000000000000000000000000000000"
def _id(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",v) is not None
def _hex(v): return type(v) is str and re.fullmatch(r"[a-f0-9]{64}",v) is not None
def _seq(v): return type(v) is int and 0<=v<=9007199254740991

def _encode_canonical_json(v: Any)->str:
    """Canonical JSON with deterministic binary64 number formatting."""
    if v is None: return "null"
    if type(v) is bool: return "true" if v else "false"
    if type(v) is str:
        # Normalize UTF-16 surrogate pairs; a valid pair represents the same
        # code point as the corresponding astral Python character.
        normalized=v.encode("utf-16-le",errors="surrogatepass").decode("utf-16-le",errors="surrogatepass")
        result=json.dumps(normalized,ensure_ascii=False,separators=(",",":"))
        return re.sub(r"[\ud800-\udfff]",lambda m:"\\u%04x"%ord(m[0]),result)
    if type(v) in (int,float):
        if type(v) is int and not -9007199254740991<=v<=9007199254740991:
            raise ValueError("Audit integer exceeds exact interoperable range")
        n=float(v)
        if not math.isfinite(n):
            raise ValueError("Nonfinite number")
        if n==0: return "0"
        s=repr(n)
        if 1e-6<=abs(n)<1e21:
            result=format(Decimal(s),"f")
            return result.rstrip("0").rstrip(".") if "." in result else result
        mant,_,exponent=s.partition("e")
        e=int(exponent)
        return mant.removesuffix(".0")+"e"+("+" if e>=0 else "-")+str(abs(e))
    if type(v) in (list,tuple): return "["+",".join(_encode_canonical_json(x) for x in v)+"]"
    raise ValueError("Unsupported canonical value")

def _snapshot_event(event: Mapping[str,Any],previous: str)->AuditEvent:
    event=own_record(event)
    if event is None or set(event)!={"sequence","operationId","actorId","kind","ledgerKinds","details"} or not _hex(previous) or not _seq(event.get("sequence")) or event["sequence"]<1 or not all(_id(event.get(k)) for k in ("operationId","actorId","kind")):
        raise ValueError("Invalid financial audit event identity")
    kinds=event.get("ledgerKinds")
    details=event.get("details")
    if type(kinds) not in (list,tuple) or type(details) is not dict:
        raise ValueError("Invalid financial audit event identity")
    kinds=list(kinds)
    details=dict(details)
    if len(kinds)>1000 or not all(_id(k) for k in kinds) or any(type(k) is not str for k in details):
        raise ValueError("Invalid financial audit event identity")
    if len(details)>64: raise ValueError("Audit event details too large")
    for k,v in details.items():
        if not _id(k) or (v is not None and type(v) not in (str,int,float,bool)) or (type(v) is str and len(v.encode("utf-16-le",errors="surrogatepass"))//2>1024) or (type(v) is int and not -9007199254740991<=v<=9007199254740991) or (type(v) is float and not math.isfinite(v)):
            raise ValueError("Invalid financial audit field")
    return {**event,"ledgerKinds":kinds,"details":details}

def _canonical_snapshot(event: AuditEvent,previous: str)->bytes:
    return _encode_canonical_json(["financial-audit-chain:v1",previous,event["sequence"],event["operationId"],event["actorId"],event["kind"],event["ledgerKinds"],sorted(event["details"].items())]).encode("utf-8")

def _canonical(event: Mapping[str,Any],previous: str)->bytes:
    return _canonical_snapshot(_snapshot_event(event,previous),previous)

class FinancialAuditChain:
    def __init__(self,key: bytes):
        if not type(key) in (bytes,bytearray) or len(key)<32: raise ValueError("Private 256-bit audit key required")
        self._key=bytes(key)
    def _calculate(self,event,previous):
        return hmac.new(self._key,_canonical(event,previous),hashlib.sha256).hexdigest()
    def sign(self,event: AuditEvent,previous_digest: str)->SignedAuditEvent:
        snapshot=_snapshot_event(event,previous_digest)
        digest=hmac.new(self._key,_canonical_snapshot(snapshot,previous_digest),hashlib.sha256).hexdigest()
        return {"event":snapshot,"previousDigest":previous_digest,"digest":digest}
    def _verified_link(self,value: SignedAuditEvent,expected_previous_digest: str)->tuple[int,str] | None:
        value=own_record(value)
        if value is None or set(value)!={"event","previousDigest","digest"} or not _hex(expected_previous_digest) or not _hex(value["digest"]) or not _hex(value["previousDigest"]) or value["previousDigest"]!=expected_previous_digest:
            return None
        event=_snapshot_event(value["event"],expected_previous_digest)
        expected=hmac.new(self._key,_canonical_snapshot(event,expected_previous_digest),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(value["digest"],expected):
            return None
        return event["sequence"],value["digest"]
    def verify(self,value: SignedAuditEvent,expected_previous_digest: str)->bool:
        try:
            return self._verified_link(value,expected_previous_digest) is not None
        except Exception: return False
    def _verified_head(self,items: Sequence[SignedAuditEvent],prior: str)->tuple[int | None,str] | None:
        if not _hex(prior) or type(items) not in (list,tuple):
            return None
        previous=prior
        sequence=0 if prior==AUDIT_GENESIS_DIGEST else None
        for item in tuple(items):
            link=self._verified_link(item,previous)
            if link is None or (sequence is not None and link[0]!=sequence+1):
                return None
            sequence,previous=link
        return sequence,previous
    def verify_chain(self,items: Sequence[SignedAuditEvent],prior: str=AUDIT_GENESIS_DIGEST)->bool:
        """For a non-genesis prior, only internal segment continuity is proven."""
        try:
            return self._verified_head(items,prior) is not None
        except Exception: return False
    def verify_complete_chain(self,items: Sequence[SignedAuditEvent],checkpoint: AuditCheckpoint)->bool:
        """Require a separately trusted checkpoint, not one from the event store."""
        try:
            checkpoint=own_record(checkpoint)
            if checkpoint is None or set(checkpoint)!={"sequence","digest"} or type(items) not in (list,tuple) or not _seq(checkpoint["sequence"]) or not _hex(checkpoint["digest"]):
                return False
            snapshot=tuple(items)
            if len(snapshot)!=checkpoint["sequence"]:
                return False
            head=self._verified_head(snapshot,AUDIT_GENESIS_DIGEST)
            return head is not None and head[0]==checkpoint["sequence"] and hmac.compare_digest(head[1],checkpoint["digest"])
        except Exception: return False

def create_financial_audit_chain(key: bytes)->FinancialAuditChain: return FinancialAuditChain(key)
