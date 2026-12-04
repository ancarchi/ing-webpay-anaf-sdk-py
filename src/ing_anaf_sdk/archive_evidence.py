"""Bounded classic ZIP validation and authenticated-response custody."""
from __future__ import annotations
import hashlib
import struct
import zlib
import re
from typing import Any,Protocol,TypedDict,Literal
from collections.abc import Mapping,Sequence
from .status_evidence import interpret_anaf_status,messages_for_upload

MAX_ARCHIVE_BYTES=10*1024*1024
MAX_MEMBERS=64
MAX_UNCOMPRESSED_BYTES=32*1024*1024

class ArchiveInspection(TypedDict):
    sha256: str
    memberNames: list[str]
    compressedBytes: int
    declaredExpandedBytes: int

class _ArchivedResponse(TypedDict):
    kind: Literal["archived"]
    archiveKey: str
    sha256: str
    signature: Literal["verified","rejected","unverified"]
    documentStatus: Literal["ok","nok"]
    memberNames: list[str]

class _ArchiveProcessing(TypedDict):
    kind: Literal["processing"]

class _ArchiveHold(TypedDict):
    kind: Literal["hold"]
    reason: str

ArchivedFiscalEvidence = _ArchivedResponse | _ArchiveProcessing | _ArchiveHold

class FiscalPackageStore(Protocol):
    async def put(self,key: str,contents: bytes)->None: ...
    async def get(self,key: str)->bytes: ...

class OfficialPackageContext(TypedDict):
    issuerCui: str
    uploadIndex: str
    downloadId: str

class FiscalEvidenceClient(Protocol):
    async def status(self,upload_index: str)->Mapping[str,Any]: ...
    async def list_messages(self,days: int)->Sequence[Mapping[str,Any]]: ...
    async def download(self,download_id: str)->bytes: ...

class OfficialPackageVerifier(Protocol):
    async def verify(self,data: bytes,context: OfficialPackageContext)->bool: ...

def bounded_archive_bytes(value: object)->bytes:
    if type(value) not in (bytes,bytearray,memoryview):
        raise ValueError("Invalid fiscal ZIP payload")
    size=value.nbytes if isinstance(value,memoryview) else len(value)
    if not 22<=size<=MAX_ARCHIVE_BYTES:
        raise ValueError("Invalid fiscal ZIP size")
    data=bytes(value)
    if not 22<=len(data)<=MAX_ARCHIVE_BYTES:
        raise ValueError("Invalid fiscal ZIP size")
    return data

def inspect_fiscal_zip(value: bytes)->ArchiveInspection:
    data=bounded_archive_bytes(value)
    def u16(at): return struct.unpack_from("<H",data,at)[0]
    def u32(at): return struct.unpack_from("<I",data,at)[0]
    def extra(at,size):
        end=at+size
        if end>len(data):
            raise ValueError("Invalid ZIP extra fields")
        while at<end:
            if at+4>end:
                raise ValueError("Truncated ZIP extra field")
            kind,length=u16(at),u16(at+2)
            at+=4
            if at+length>end or kind in (1,0x7075,0x6375):
                raise ValueError("Unsupported ZIP extra field")
            at+=length
    eocd=next((at for at in range(len(data)-22,max(-1,len(data)-65558),-1) if u32(at)==0x06054b50 and at+22+u16(at+20)==len(data)),-1)
    if eocd<0:
        raise ValueError("Missing ZIP end-of-directory")
    # A ZIP64 locator signature at the decoder-defined position is ambiguous,
    # even if those bytes overlap a classic central-directory entry.
    if eocd>=20 and u32(eocd-20)==0x07064b50:
        raise ValueError("Unsupported ZIP64 locator")
    count=u16(eocd+10)
    if u16(eocd+4) or u16(eocd+6) or not 1<=count<=MAX_MEMBERS or count!=u16(eocd+8):
        raise ValueError("Unsupported ZIP layout")
    size,offset=u32(eocd+12),u32(eocd+16)
    if size==0xffffffff or offset==0xffffffff or offset+size!=eocd:
        raise ValueError("Invalid ZIP directory range")
    cursor=offset
    expanded=0
    names=[]
    ranges=[]
    for _ in range(count):
        if cursor+46>eocd or u32(cursor)!=0x02014b50:
            raise ValueError("Invalid ZIP member directory")
        flags,method,crc=u16(cursor+8),u16(cursor+10),u32(cursor+16)
        packed,unpacked=u32(cursor+20),u32(cursor+24)
        nl,xl,cl=u16(cursor+28),u16(cursor+30),u16(cursor+32)
        start,attrs=u32(cursor+42),u32(cursor+38)
        end=cursor+46+nl+xl+cl
        if end>eocd or data[cursor+6]>63 or u16(cursor+34) or attrs&0x10 or (data[cursor+5]==3 and (attrs>>16)&0xf000 not in (0,0x8000)) or not nl or packed==0xffffffff or unpacked==0xffffffff or start>=offset or flags&~0x0806 or method not in (0,8) or (not packed and unpacked) or (packed and unpacked>packed*200):
            raise ValueError("Unsupported or unsafe ZIP member")
        raw=data[cursor+46:cursor+46+nl]
        name=raw.decode("ascii")
        if not re.fullmatch(r"[\x20-\x7e]+",name) or "\\" in name or ":" in name or any(p in ("",".","..") for p in name.split("/")) or name in names:
            raise ValueError("Unsafe or duplicate ZIP member name")
        extra(cursor+46+nl,xl)
        if method==0 and packed!=unpacked:
            raise ValueError("Invalid stored ZIP entry")
        expanded+=unpacked
        if expanded>MAX_UNCOMPRESSED_BYTES:
            raise ValueError("ZIP expanded content exceeds limit")
        if start+30>offset or u32(start)!=0x04034b50:
            raise ValueError("Invalid ZIP local header reference")
        local_nl,local_xl=u16(start+26),u16(start+28)
        ds=start+30+local_nl+local_xl
        de=ds+packed
        if data[start+4]>63 or u16(start+6)!=flags or u16(start+8)!=method or u32(start+14)!=crc or u32(start+18)!=packed or u32(start+22)!=unpacked or local_nl!=nl or de>offset or data[start+30:start+30+nl]!=raw:
            raise ValueError("ZIP local and central headers disagree")
        extra(start+30+local_nl,local_xl)
        if any(start<b and de>a for a,b in ranges):
            raise ValueError("Overlapping ZIP member ranges")
        ranges.append((start,de))
        payload=data[ds:de]
        decoded=payload
        if method==8:
            inflater=zlib.decompressobj(-15)
            try:
                decoded=inflater.decompress(payload,max(1,unpacked+1))
            except zlib.error:
                raise ValueError("Invalid ZIP deflate stream") from None
            if inflater.unused_data or inflater.unconsumed_tail or not inflater.eof:
                raise ValueError("Unexpected or incomplete ZIP deflate stream")
        if len(decoded)!=unpacked or zlib.crc32(decoded)!=crc:
            raise ValueError("ZIP member content integrity mismatch")
        names.append(name)
        cursor=end
    if cursor!=eocd:
        raise ValueError("Unexpected ZIP directory suffix")
    pos=0
    for start,end in sorted(ranges):
        if start!=pos:
            raise ValueError("Unexpected bytes between ZIP members")
        pos=end
    if pos!=offset:
        raise ValueError("Unexpected bytes before ZIP directory")
    return {"sha256":hashlib.sha256(data).hexdigest(),"memberNames":names,"compressedBytes":len(data),"declaredExpandedBytes":expanded}

async def archive_official_fiscal_response(*,issuer_cui: str,upload_index: str,client: FiscalEvidenceClient,storage: FiscalPackageStore,verifier: OfficialPackageVerifier | None=None,list_days: int=30)->ArchivedFiscalEvidence:
    if type(issuer_cui) is not str or not re.fullmatch(r"[0-9]{2,12}",issuer_cui) or type(upload_index) is not str or not re.fullmatch(r"[0-9]{1,32}",upload_index):
        raise ValueError("Invalid ANAF evidence correlation key")
    if type(list_days) is not int or not 1<=list_days<=60:
        raise ValueError("Invalid message lookup period")
    try:
        status=interpret_anaf_status(await client.status(upload_index))
    except Exception:
        return {"kind":"hold","reason":"provider_status_unavailable"}
    if status["kind"]=="processing": return {"kind":"processing"}
    if status["kind"]=="unknown": return {"kind":"hold","reason":"unverified_upload_status"}
    try:
        matches=messages_for_upload(await client.list_messages(list_days),upload_index)
    except Exception:
        return {"kind":"hold","reason":"message_inventory_unavailable"}
    download=status["downloadId"]
    if len(matches)!=1 or matches[0]["id"]!=download:
        return {"kind":"hold","reason":"message_download_index_mismatch"}
    try:
        content=bounded_archive_bytes(await client.download(download))
        inspected=inspect_fiscal_zip(content)
    except Exception: return {"kind":"hold","reason":"unsafe_archive"}
    scope=hashlib.sha256(issuer_cui.encode()).hexdigest()[:24]
    digest=inspected["sha256"]
    key=f"fiscal/{scope}/responses/{upload_index}/{digest}.zip"
    try:
        await storage.put(key,content)
    except Exception:
        return {"kind":"hold","reason":"archive_write_unconfirmed"}
    try: readback=bounded_archive_bytes(await storage.get(key))
    except Exception: return {"kind":"hold","reason":"archive_integrity_failed"}
    if hashlib.sha256(readback).hexdigest()!=digest:
        return {"kind":"hold","reason":"archive_integrity_failed"}
    signature="unverified"
    if verifier is not None:
        try: signature="verified" if await verifier.verify(readback,{"issuerCui":issuer_cui,"uploadIndex":upload_index,"downloadId":download}) is True else "rejected"
        except Exception: pass
    return {"kind":"archived","archiveKey":key,"sha256":digest,"signature":signature,"documentStatus":"ok" if status["kind"]=="ready" else "nok","memberNames":inspected["memberNames"]}
