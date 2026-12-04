"""Write-ahead ANAF dispatch; never automatically repeat an uncertain POST."""
from __future__ import annotations
from collections.abc import Mapping,Callable,Awaitable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any,Protocol,TypedDict,Literal,NotRequired
import hashlib
import re
from .validator import detect_fiscal_validation_standard

FiscalSubmissionState=Literal["prepared","call_started","accepted","verified_rejection","uncertain"]

class FiscalSubmissionAttempt(TypedDict):
    submissionId: str
    xmlSha256: str
    issuerCui: str
    standard: Literal["UBL","CN"]
    b2c: bool
    state: FiscalSubmissionState
    uploadIndex: NotRequired[str]

class _FiscalAccepted(TypedDict):
    kind: Literal["accepted"]
    uploadIndex: str

class _FiscalRejected(TypedDict):
    kind: Literal["verified_rejection"]

class _FiscalAlreadyRecorded(TypedDict):
    kind: Literal["already_recorded"]
    state: FiscalSubmissionState

class _FiscalSubmissionReview(TypedDict):
    kind: Literal["manual_review"]
    uploadIndex: NotRequired[str]

FiscalSubmissionOutcome = _FiscalAccepted | _FiscalRejected | _FiscalAlreadyRecorded | _FiscalSubmissionReview

class _FiscalValidationFailure(TypedDict):
    kind: Literal["validation_rejected","validation_unavailable"]

class FiscalSubmissionRequest(TypedDict):
    submissionId: str
    issuerCui: str
    xml: str
    standard: Literal["UBL","CN"]
    b2c: bool

class FiscalPreparation(FiscalSubmissionAttempt):
    artifactKey: str

class FiscalPreparationResult(TypedDict):
    kind: Literal["prepared","existing"]
    attempt: FiscalSubmissionAttempt

class FiscalAcceptedReceipt(TypedDict):
    kind: Literal["accepted"]
    uploadIndex: str

class FiscalRejectedReceipt(TypedDict):
    kind: Literal["verified_rejection"]
    reason: str

FiscalUploadReceipt = FiscalAcceptedReceipt | FiscalRejectedReceipt

class FiscalSubmissionStore(Protocol):
    async def prepare(self,input: FiscalPreparation)->FiscalPreparationResult: ...
    async def mark_call_started(self,submission_id: str)->bool: ...
    async def mark_accepted(self,submission_id: str,upload_index: str)->bool: ...
    async def mark_verified_rejection(self,submission_id: str,reason: str)->bool: ...
    async def mark_uncertain(self,submission_id: str,reason: str)->None: ...

class OriginalFiscalArchive(Protocol):
    async def put(self,key: str,value: bytes)->None: ...
    async def get(self,key: str)->bytes: ...

class FiscalSubmissionTransport(Protocol):
    async def upload(self,input: Mapping[str,Any])->FiscalUploadReceipt: ...

@dataclass(frozen=True,slots=True)
class FiscalSubmissionPorts:
    store: FiscalSubmissionStore
    archive: OriginalFiscalArchive
    transport: FiscalSubmissionTransport

def _id(value: object,pattern: str)->bool:
    return type(value) is str and re.fullmatch(pattern,value) is not None

def _snapshot(input: Mapping[str,Any])->Mapping[str,Any]:
    if type(input) not in (dict,MappingProxyType) or any(type(k) is not str for k in input):
        raise ValueError("Invalid fiscal submission request")
    doc={k:input.get(k) for k in ("submissionId","issuerCui","xml","standard","b2c")}
    if not _id(doc["submissionId"],r"[A-Za-z0-9._:-]{1,128}") or not _id(doc["issuerCui"],r"[0-9]{2,12}") or type(doc["xml"]) is not str or not doc["xml"] or len(doc["xml"].encode("utf-8"))>5_000_000 or type(doc["standard"]) is not str or doc["standard"] not in ("UBL","CN") or type(doc["b2c"]) is not bool:
        raise ValueError("Invalid fiscal submission request")
    return MappingProxyType(doc)

def _hash(value: bytes)->str:
    return hashlib.sha256(value).hexdigest()

async def submit_fiscal_document(input: Mapping[str,Any],ports: FiscalSubmissionPorts)->FiscalSubmissionOutcome:
    doc=_snapshot(input)
    sid=doc["submissionId"]
    data=doc["xml"].encode("utf-8")
    digest=_hash(data)
    issuer=_hash(doc["issuerCui"].encode())[:24]
    key=f"fiscal/{issuer}/{digest}.xml"
    await ports.archive.put(key,data)
    readback=await ports.archive.get(key)
    if type(readback) is not bytes or len(readback)!=len(data) or _hash(readback)!=digest:
        raise ValueError("Original fiscal artifact could not be verified")
    expected={k:doc[k] for k in ("submissionId","issuerCui","standard","b2c")}
    expected["xmlSha256"]=digest
    review={"kind":"manual_review"}
    try:
        result=await ports.store.prepare({**expected,"state":"prepared","artifactKey":key})
    except Exception:
        return review
    if type(result) is not dict or any(type(k) is not str for k in result) or type(result.get("kind")) is not str or result["kind"] not in ("prepared","existing"):
        return review
    attempt=result.get("attempt")
    if type(attempt) is not dict or any(type(k) is not str for k in attempt) or any(k not in attempt or type(attempt[k]) is not type(v) or attempt[k]!=v for k,v in expected.items()) or type(attempt.get("state")) is not str or attempt["state"] not in ("prepared","call_started","accepted","verified_rejection","uncertain") or (attempt["state"]=="accepted" and not _id(attempt.get("uploadIndex"),r"[0-9]{1,32}")):
        return review
    if result["kind"]=="existing":
        return {"kind":"already_recorded","state":attempt["state"]}
    if attempt["state"]!="prepared":
        return review
    try:
        if await ports.store.mark_call_started(sid) is not True:
            return review
    except Exception:
        return review
    async def uncertain(reason: str)->None:
        try:
            await ports.store.mark_uncertain(sid,reason)
        except Exception:
            pass
    try:
        receipt=await ports.transport.upload(doc)
    except Exception:
        await uncertain("unknown_provider_outcome")
        return review
    if type(receipt) is dict and all(type(k) is str for k in receipt) and type(receipt.get("kind")) is str:
        kind=receipt.get("kind")
        index=receipt.get("uploadIndex")
        if kind=="accepted" and _id(index,r"[0-9]{1,32}"):
            try:
                if await ports.store.mark_accepted(sid,index) is True:
                    return {"kind":"accepted","uploadIndex":index}
            except Exception:
                pass
            await uncertain("accepted_receipt_not_persisted")
            return {"kind":"manual_review","uploadIndex":index}
        reason=receipt.get("reason")
        if kind=="verified_rejection" and type(reason) is str and 0<len(reason.encode("utf-16-le",errors="surrogatepass"))//2<=256:
            try:
                if await ports.store.mark_verified_rejection(sid,reason) is True:
                    return {"kind":"verified_rejection"}
            except Exception:
                pass
    await uncertain("unverified_provider_response")
    return review

async def validate_and_submit_fiscal_document(input: Mapping[str,Any],ports: FiscalSubmissionPorts,validate: Callable[[str],Awaitable[Mapping[str,Any]]])->FiscalSubmissionOutcome | _FiscalValidationFailure:
    try:
        doc=_snapshot(input)
    except (ValueError,TypeError):
        return {"kind":"validation_rejected"}
    try:
        expected=detect_fiscal_validation_standard(doc["xml"])
        if expected!=("FACT1" if doc["standard"]=="UBL" else "FCN"):
            return {"kind":"validation_rejected"}
        verdict=await validate(doc["xml"])
        if type(verdict) is not dict or any(type(k) is not str for k in verdict) or type(verdict.get("standard")) is not str or verdict["standard"]!=expected or type(verdict.get("valid")) is not bool:
            return {"kind":"validation_unavailable"}
        if verdict["valid"] is not True:
            return {"kind":"validation_rejected"}
    except Exception:
        return {"kind":"validation_unavailable"}
    return await submit_fiscal_document(doc,ports)
