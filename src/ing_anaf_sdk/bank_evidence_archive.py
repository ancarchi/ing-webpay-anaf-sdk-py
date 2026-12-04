"""Quarantined encrypted bank artifacts; no origin authentication or settlement authority."""
from __future__ import annotations
from collections.abc import Mapping,Awaitable,Callable
from typing import Any,Protocol,TypedDict,Literal
import hashlib,hmac,json,re,os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .ing_webpay_status_matcher import own_record

_MAX=2*1024*1024
_FIELDS=("commandId","accountScope","actorSubject","source","sha256","byteLength")
def _id(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",v) is not None
def _digest(v): return type(v) is str and re.fullmatch(r"[a-f0-9]{64}",v) is not None
def _json(v): return json.dumps(v,ensure_ascii=False,separators=(",",":")).encode()
def _hash(v): return hashlib.sha256(v).hexdigest()
def _plain(v,keys): return type(v) is dict and all(type(k) is str for k in v) and set(v)==set(keys)
def _byte_size(v): return v.nbytes if isinstance(v,memoryview) else len(v)
def _bytes(v): return type(v) in (bytes,bytearray,memoryview) and 0<_byte_size(v)<=_MAX

class _StatementSource(TypedDict):
    kind: Literal["bank_statement"]
    format: Literal["csv","camt052","mt940","mt942"]

class _MerchantSource(TypedDict):
    kind: Literal["merchant_report"]
    format: Literal["unqualified"]

BankEvidenceSource = _StatementSource | _MerchantSource
class BankEvidenceCandidate(TypedDict):
    commandId: str
    accountScope: str
    actorSubject: str
    source: BankEvidenceSource
    sha256: str
    byteLength: int
class SealedBankEvidence(TypedDict):
    objectId: str
    keyId: str
    sealedBytes: bytes
class _BankArchiveStored(TypedDict):
    kind: Literal["archived_unverified","already_archived_unverified"]
    objectId: str

class _BankArchiveUnavailable(TypedDict):
    kind: Literal["invalid_candidate","conflict","integrity_exception","outcome_unknown"]

BankEvidenceArchiveResult = _BankArchiveStored | _BankArchiveUnavailable

class _BankArchiveIntact(TypedDict):
    kind: Literal["intact_unverified"]
    objectId: str
    sha256: str

class _BankInspectUnavailable(TypedDict):
    kind: Literal["not_found","invalid_candidate","integrity_exception","outcome_unknown"]

BankEvidenceInspectResult = _BankArchiveIntact | _BankInspectUnavailable

class _BankInventoryReport(TypedDict):
    kind: Literal["inventory_intact_unverified","review_required"]
    manifestCount: int
    encryptedObjectCount: int
    intactUnverified: int
    missingOriginal: int
    corruptOriginal: int
    unlinkedEncrypted: int
    pendingTemporary: int

class _BankInventoryUnknown(TypedDict):
    kind: Literal["outcome_unknown"]

BankEvidenceRecoveryResult = _BankInventoryReport | _BankInventoryUnknown

class _BankAdmitted(TypedDict):
    kind: Literal["quarantined_unverified"]
    objectId: str
    sha256: str

class _BankAdmissionUnavailable(TypedDict):
    kind: Literal["invalid_candidate","not_authorized","conflict","integrity_exception","outcome_unknown"]

BankEvidenceAdmissionResult = _BankAdmitted | _BankAdmissionUnavailable

class BankEvidenceStore(Protocol):
    async def put_if_absent(self,object_id: str,encrypted: SealedBankEvidence)->Literal["created","existing","outcome_unknown"]: ...
    async def get(self,object_id: str)->SealedBankEvidence|None: ...
class _ManifestRecorded(TypedDict):
    kind: Literal["recorded","replayed"]
    candidate: BankEvidenceCandidate

class _ManifestUnavailable(TypedDict):
    kind: Literal["conflict","outcome_unknown"]

BankManifestResult = _ManifestRecorded | _ManifestUnavailable

class BankEvidenceManifestStore(Protocol):
    async def register(self,candidate: BankEvidenceCandidate)->BankManifestResult: ...

class BankManifestInventory(TypedDict):
    kind: Literal["complete"]
    revision: str
    manifests: list[BankEvidenceCandidate]

class BankObjectInventory(TypedDict):
    kind: Literal["complete"]
    revision: str
    objectIds: list[str]
    pendingCount: int

class BankInventoryUnavailable(TypedDict):
    kind: Literal["unavailable"]

class BankRecoveryLedger(Protocol):
    async def list_unverified(self)->BankManifestInventory | BankInventoryUnavailable: ...

class BankRecoveryCatalog(Protocol):
    async def list_opaque_objects(self)->BankObjectInventory | BankInventoryUnavailable: ...

def normalize_bank_evidence_candidate(raw: object)->BankEvidenceCandidate|None:
    if not _plain(raw,_FIELDS) or not all(_id(raw[k]) for k in _FIELDS[:3]) or not _digest(raw["sha256"]) or type(raw["byteLength"]) is not int or not 1<=raw["byteLength"]<=_MAX: return None
    source=raw["source"]
    if not _plain(source,("kind","format")): return None
    kind,fmt=source["kind"],source["format"]
    if type(kind) is not str or type(fmt) is not str: return None
    if not ((kind=="bank_statement" and fmt in ("csv","camt052","mt940","mt942")) or (kind=="merchant_report" and fmt=="unqualified")): return None
    return {**{k:raw[k] for k in _FIELDS[:3]},"source":{"kind":kind,"format":fmt},"sha256":raw["sha256"],"byteLength":raw["byteLength"]}

class BankEvidenceArchive:
    def __init__(self,*,key_id: str,encryption_key: bytes,index_key: bytes,store: BankEvidenceStore):
        if type(key_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",key_id) or not all(type(k) in (bytes,bytearray) and len(k)==32 for k in (encryption_key,index_key)): raise ValueError("Invalid archive key configuration")
        self._key_id=key_id
        self._key=bytes(encryption_key)
        self._index=bytes(index_key)
        if self._key==self._index: raise ValueError("Bank source encryption and index keys must differ")
        self._store=store
    def _object_id(self,c): return hmac.new(self._index,_json(["bank-archive:v1",c["accountScope"],c["commandId"]]),hashlib.sha256).hexdigest()
    def _aad(self,c,oid): return _json(["bank-archive:v1",oid,self._key_id,c])
    def _seal(self,c,data):
        oid=self._object_id(c)
        iv=os.urandom(12)
        enc=AESGCM(self._key).encrypt(iv,data,self._aad(c,oid))
        return {"objectId":oid,"keyId":self._key_id,"sealedBytes":iv+enc[-16:]+enc[:-16]}
    def _open(self,c,record):
        try:
            if not _plain(record,("objectId","keyId","sealedBytes")): return None
            oid=self._object_id(c)
            raw=record["sealedBytes"]
            if type(record["objectId"]) is not str or type(record["keyId"]) is not str or record["objectId"]!=oid or record["keyId"]!=self._key_id or type(raw) not in (bytes,bytearray) or not 29<=len(raw)<=_MAX+28: return None
            raw=bytes(raw)
            data=AESGCM(self._key).decrypt(raw[:12],raw[28:]+raw[12:28],self._aad(c,oid))
            return data if len(data)==c["byteLength"] and _hash(data)==c["sha256"] else None
        except Exception: return None
    def identify(self,input):
        c=normalize_bank_evidence_candidate(input)
        return {"kind":"identified_unverified","objectId":self._object_id(c)} if c else {"kind":"invalid_candidate"}
    async def archive(self,input,supplied_bytes)->BankEvidenceArchiveResult:
        c=normalize_bank_evidence_candidate(input)
        if not c or not _bytes(supplied_bytes): return {"kind":"invalid_candidate"}
        data=bytes(supplied_bytes)
        if len(data)!=c["byteLength"] or _hash(data)!=c["sha256"]: return {"kind":"invalid_candidate"}
        encrypted=self._seal(c,data)
        oid=encrypted["objectId"]
        try:
            result=await self._store.put_if_absent(oid,encrypted)
            if type(result) is not str or result not in ("created","existing"): return {"kind":"outcome_unknown"}
            saved=await self._store.get(oid)
            if self._open(c,saved) is None: return {"kind":"integrity_exception"}
            return {"kind":"already_archived_unverified" if result=="existing" else "archived_unverified","objectId":oid}
        except Exception: return {"kind":"outcome_unknown"}
    async def inspect(self,input)->BankEvidenceInspectResult:
        c=normalize_bank_evidence_candidate(input)
        if not c: return {"kind":"invalid_candidate"}
        oid=self._object_id(c)
        try:
            saved=await self._store.get(oid)
            if saved is None: return {"kind":"not_found"}
            if self._open(c,saved) is None: return {"kind":"integrity_exception"}
            return {"kind":"intact_unverified","objectId":oid,"sha256":c["sha256"]}
        except Exception: return {"kind":"outcome_unknown"}

def create_bank_evidence_archive(*,key_id: str,encryption_key: bytes,index_key: bytes,store: BankEvidenceStore)->BankEvidenceArchive:
    return BankEvidenceArchive(key_id=key_id,encryption_key=encryption_key,index_key=index_key,store=store)

async def admit_bank_evidence(raw: object,supplied_bytes: bytes,*,authorize: Callable[[BankEvidenceCandidate],Awaitable[bool]],archive: BankEvidenceArchive,manifest: BankEvidenceManifestStore)->BankEvidenceAdmissionResult:
    data=None
    try:
        c=normalize_bank_evidence_candidate(raw)
        if not c or not _bytes(supplied_bytes) or _byte_size(supplied_bytes)!=c["byteLength"]:
            return {"kind":"invalid_candidate"}
        data=bytearray(bytes(supplied_bytes))
        if len(data)!=c["byteLength"]:
            return {"kind":"invalid_candidate"}
        if _hash(data)!=c["sha256"]:
            return {"kind":"invalid_candidate"}
        # Independent copies prevent a port from modifying the retained candidate.
        copy=lambda:normalize_bank_evidence_candidate(c)
        if await authorize(copy()) is not True:
            return {"kind":"not_authorized"}
        identity=own_record(archive.identify(copy()))
        if identity is None or type(identity.get("kind")) is not str:
            return {"kind":"integrity_exception"}
        oid=identity.get("objectId")
        if identity.get("kind")!="identified_unverified" or not _digest(oid):
            return {"kind":"integrity_exception"}
        stored=own_record(await archive.archive(copy(),bytes(data)))
        if stored is None or type(stored.get("kind")) is not str:
            return {"kind":"integrity_exception"}
        kind=stored.get("kind")
        if kind not in ("archived_unverified","already_archived_unverified"):
            return {"kind":kind if kind in ("conflict","outcome_unknown") else "integrity_exception"}
        if not _digest(stored.get("objectId")) or stored["objectId"]!=oid:
            return {"kind":"integrity_exception"}
        observed=own_record(await archive.inspect(copy()))
        if observed is None or type(observed.get("kind")) is not str:
            return {"kind":"integrity_exception"}
        if observed.get("kind")=="outcome_unknown":
            return {"kind":"outcome_unknown"}
        if observed.get("kind")!="intact_unverified" or not _digest(observed.get("objectId")) or observed["objectId"]!=oid or not _digest(observed.get("sha256")) or observed["sha256"]!=c["sha256"]:
            return {"kind":"integrity_exception"}
        result=await manifest.register(copy())
        if _plain(result,("kind",)) and type(result["kind"]) is str and result["kind"] in ("conflict","outcome_unknown"):
            return {"kind":result["kind"]}
        if not _plain(result,("kind","candidate")) or type(result["kind"]) is not str or result["kind"] not in ("recorded","replayed") or normalize_bank_evidence_candidate(result["candidate"])!=c:
            return {"kind":"integrity_exception"}
        return {"kind":"quarantined_unverified","objectId":oid,"sha256":c["sha256"]}
    except Exception: return {"kind":"outcome_unknown"}
    finally:
        if data is not None: data[:]=b"\0"*len(data)

async def audit_bank_evidence_recovery(*,ledger: BankRecoveryLedger,archive: BankEvidenceArchive,catalog: BankRecoveryCatalog)->BankEvidenceRecoveryResult:
    unknown={"kind":"outcome_unknown"}
    def revision(v): return type(v) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}",v) is not None
    def rows(raw):
        if type(raw) is not dict or any(type(k) is not str for k in raw) or type(raw.get("kind")) is not str or raw["kind"]!="complete" or not revision(raw.get("revision")) or type(raw.get("manifests")) is not list or len(raw["manifests"])>10000: raise ValueError()
        items=[]
        keys=set()
        for raw_item in raw["manifests"]:
            c=normalize_bank_evidence_candidate(raw_item)
            if not c: raise ValueError()
            key=(c["accountScope"],c["commandId"])
            if key in keys: raise ValueError()
            keys.add(key);items.append(c)
        return items,(raw["revision"],sorted(_json(c) for c in items))
    def objects(raw):
        if type(raw) is not dict or any(type(k) is not str for k in raw) or type(raw.get("kind")) is not str or raw["kind"]!="complete" or not revision(raw.get("revision")) or type(raw.get("objectIds")) is not list or len(raw["objectIds"])>10000 or type(raw.get("pendingCount")) is not int or not 0<=raw["pendingCount"]<=10000: raise ValueError()
        ids=raw["objectIds"]
        if not all(_digest(x) for x in ids) or len(set(ids))!=len(ids): raise ValueError()
        return set(ids),raw["pendingCount"],(raw["revision"],sorted(ids),raw["pendingCount"])
    try:
        items,before=rows(await ledger.list_unverified())
        ids,pending,cat_before=objects(await catalog.list_opaque_objects())
        intact=missing=corrupt=0
        linked=set()
        for c in items:
            identified=own_record(archive.identify(normalize_bank_evidence_candidate(c)))
            if identified is None or type(identified.get("kind")) is not str:
                return unknown
            oid=identified.get("objectId")
            if identified.get("kind")!="identified_unverified" or not _digest(oid) or oid in linked:
                return unknown
            linked.add(oid)
            inspected=own_record(await archive.inspect(normalize_bank_evidence_candidate(c)))
            if inspected is None or type(inspected.get("kind")) is not str:
                return unknown
            kind=inspected.get("kind")
            if kind=="intact_unverified" and _digest(inspected.get("objectId")) and inspected["objectId"]==oid and _digest(inspected.get("sha256")) and inspected["sha256"]==c["sha256"] and oid in ids: intact+=1
            elif kind=="not_found" and oid not in ids: missing+=1
            elif kind=="integrity_exception" and oid in ids: corrupt+=1
            else: return unknown
        _,after=rows(await ledger.list_unverified())
        _,_,cat_after=objects(await catalog.list_opaque_objects())
        if before!=after or cat_before!=cat_after:
            return unknown
        unlinked=len(ids-linked)
        return {"kind":"inventory_intact_unverified" if missing+corrupt+unlinked+pending==0 else "review_required","manifestCount":len(items),"encryptedObjectCount":len(ids),"intactUnverified":intact,"missingOriginal":missing,"corruptOriginal":corrupt,"unlinkedEncrypted":unlinked,"pendingTemporary":pending}
    except Exception: return unknown
