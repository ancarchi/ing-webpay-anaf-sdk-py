"""Official fiscal evidence requires independent signature, signed claims and durable audit."""
from __future__ import annotations
from collections.abc import Mapping
from typing import Any,Protocol,TypedDict,Literal
import hashlib,re
from .ing_webpay_status_matcher import own_record
from .archive_evidence import inspect_fiscal_zip,bounded_archive_bytes,FiscalPackageStore,OfficialPackageVerifier,FiscalEvidenceClient
from .status_evidence import interpret_anaf_status,messages_for_upload

class OfficialFiscalEvidenceTarget(TypedDict):
    issuerCui: str
    uploadIndex: str
    documentId: str
    kind: Literal["Invoice","CreditNote"]
class VerifiedFiscalEvidenceRecord(OfficialFiscalEvidenceTarget):
    downloadId: str
    sha256: str
class VerifiedFiscalClaims(TypedDict):
    issuerCui: str
    documentId: str
    kind: Literal["Invoice","CreditNote"]

class VerifiedFiscalClaimsReader(Protocol):
    async def read_claims(self,archive: bytes)->VerifiedFiscalClaims|None: ...
class VerifiedFiscalEvidenceStore(Protocol):
    async def record(self,input: VerifiedFiscalEvidenceRecord)->Literal["recorded","replayed","outcome_unknown"]: ...
    async def read(self,target: OfficialFiscalEvidenceTarget)->VerifiedFiscalEvidenceRecord|None: ...

class _OfficialVerified(TypedDict):
    kind: Literal["verified"]
    sha256: str
    downloadId: str

class _OfficialProcessing(TypedDict):
    kind: Literal["processing"]

class _OfficialHold(TypedDict):
    kind: Literal["hold"]
    reason: str

VerifiedFiscalEvidenceResult = _OfficialVerified | _OfficialProcessing | _OfficialHold

def _match(v,p): return type(v) is str and re.fullmatch(p,v) is not None
def _hold(reason: str)->_OfficialHold: return {"kind":"hold","reason":reason}
async def verify_official_fiscal_evidence(*,target: OfficialFiscalEvidenceTarget,client: FiscalEvidenceClient,storage: FiscalPackageStore,audit: VerifiedFiscalEvidenceStore,signature_verifier: OfficialPackageVerifier|None=None,claims_reader: VerifiedFiscalClaimsReader|None=None,days: int=30)->VerifiedFiscalEvidenceResult:
    target=own_record(target)
    if target is None: return _hold("invalid_persisted_document_identity")
    target={k:target.get(k) for k in ("issuerCui","uploadIndex","documentId","kind")}
    if not _match(target["issuerCui"],r"[0-9]{2,12}") or not _match(target["uploadIndex"],r"[0-9]{1,32}") or not _match(target["documentId"],r"[A-Za-z0-9._:-]{1,128}") or type(target["kind"]) is not str or target["kind"] not in ("Invoice","CreditNote"):
        return _hold("invalid_persisted_document_identity")
    if type(days) is not int or not 1<=days<=60: return _hold("invalid_message_lookup_window")
    try: status=interpret_anaf_status(await client.status(target["uploadIndex"]))
    except Exception: return _hold("provider_status_unavailable")
    if status["kind"]=="processing": return {"kind":"processing"}
    if status["kind"]!="ready": return _hold("provider_status_not_verified_ok")
    try:
        messages=messages_for_upload(await client.list_messages(days),target["uploadIndex"])
        matching=[m for m in messages if m["id"]==status["downloadId"] and type(m.get("messageType")) is str and m["messageType"]=="FACTURA TRIMISA"]
        if len(messages)!=1 or len(matching)!=1:
            return _hold("official_spv_message_identity_mismatch")
        download=matching[0]["id"]
    except Exception: return _hold("official_spv_message_unavailable")
    try:
        data=bounded_archive_bytes(await client.download(download))
        digest=inspect_fiscal_zip(data)["sha256"]
        issuer=hashlib.sha256(target["issuerCui"].encode()).hexdigest()[:24]
        key=f'official/{issuer}/{target["uploadIndex"]}/{digest}.zip'
        await storage.put(key,data)
        raw=await storage.get(key)
        try: data=bounded_archive_bytes(raw)
        except (ValueError,TypeError): return _hold("archive_readback_mismatch")
        if hashlib.sha256(data).hexdigest()!=digest: return _hold("archive_readback_mismatch")
    except Exception: return _hold("archive_download_or_custody_failed")
    if signature_verifier is None or claims_reader is None: return _hold("trusted_verifier_not_configured")
    try:
        if await signature_verifier.verify(data,{"issuerCui":target["issuerCui"],"uploadIndex":target["uploadIndex"],"downloadId":download}) is not True: return _hold("official_signature_not_verified")
        claims=own_record(await claims_reader.read_claims(data))
        if claims is None or any(type(claims.get(k)) is not str or claims[k]!=target[k] for k in ("documentId","kind","issuerCui")):
            return _hold("signed_document_identity_mismatch")
        observation={**target,"downloadId":download,"sha256":digest}
        ack=await audit.record(dict(observation))
        if type(ack) is not str or ack not in ("recorded","replayed"): return _hold("verified_evidence_not_committed")
        saved=await audit.read(dict(target))
        if type(saved) is not dict or any(type(k) is not str for k in saved) or set(saved)!=set(observation) or any(type(saved[k]) is not str or saved[k]!=v for k,v in observation.items()): return _hold("verified_evidence_readback_mismatch")
        return {"kind":"verified","sha256":digest,"downloadId":download}
    except Exception: return _hold("verification_or_audit_unavailable")
