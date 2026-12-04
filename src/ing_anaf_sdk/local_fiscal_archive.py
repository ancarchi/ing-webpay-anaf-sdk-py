"""Encrypted create-only fiscal artifacts on a private local POSIX filesystem.

Host controls the directory and its ancestors. No signature or submission verdict
is implied by successful archival. Unsupported safety primitives fail closed.
"""
from __future__ import annotations
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from dataclasses import dataclass,field
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_MAX_BYTES=10*1024*1024

@dataclass(frozen=True,slots=True)
class LocalFiscalArchiveConfig:
    directory: str
    tenant_id: str
    key_id: str
    key: bytes=field(repr=False)

def _json(value: list)->bytes:
    return json.dumps(value,ensure_ascii=False,separators=(",",":")).encode()

def _id(value: object)->bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",value) is not None

class LocalFiscalArchive:
    def __init__(self,config: LocalFiscalArchiveConfig):
        if type(config) is not LocalFiscalArchiveConfig or type(config.directory) is not str or not config.directory or not _id(config.tenant_id) or not _id(config.key_id) or type(config.key) not in (bytes,bytearray) or len(config.key)!=32:
            raise ValueError("Invalid fiscal archive configuration")
        if os.name!="posix" or not all(hasattr(os,x) for x in ("O_NOFOLLOW","O_NONBLOCK","O_DIRECTORY")):
            raise ValueError("Safe file open unavailable")
        root=Path(os.path.abspath(config.directory))
        info=root.lstat()
        if not stat.S_ISDIR(info.st_mode) or root.resolve(strict=True)!=root or info.st_mode&0o077:
            raise ValueError("Fiscal archive requires a private canonical directory")
        self._root=root
        self._root_identity=(info.st_dev,info.st_ino)
        self._tenant=config.tenant_id
        self._key_id=config.key_id
        self._key=bytes(config.key)

    def _path(self,key: str)->Path:
        if type(key) is not str or not 1<=len(key)<=240 or not re.fullmatch(r"[A-Za-z0-9._/-]+",key) or any(part in ("",".","..") for part in key.split("/")):
            raise ValueError("Invalid fiscal archive object key")
        digest=hashlib.sha256(_json(["fiscal-archive:v1",self._tenant,key])).hexdigest()
        return self._root/(digest+".bin")

    def _aad(self,key: str)->bytes:
        return _json(["fiscal-archive:v1",self._tenant,self._key_id,key])

    def _seal(self,key: str,value: bytes)->bytes:
        iv=os.urandom(12)
        sealed=AESGCM(self._key).encrypt(iv,value,self._aad(key))
        return iv+sealed[-16:]+sealed[:-16]

    @contextmanager
    def _directory(self):
        fd=os.open(self._root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            info=os.fstat(fd)
            if (info.st_dev,info.st_ino)!=self._root_identity or info.st_mode&0o077:
                raise ValueError("Fiscal archive directory identity changed")
            yield fd
        finally:
            os.close(fd)

    def _get(self,key: str)->bytes:
        with self._directory() as directory:
            return self._get_at(directory,key)

    def _get_at(self,directory: int,key: str)->bytes:
        fd=os.open(self._path(key).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or not 29<=info.st_size<=_MAX_BYTES+28:
                raise ValueError("Invalid fiscal archive object")
            remaining=info.st_size
            chunks=[]
            while remaining:
                part=os.read(fd,min(remaining,65536))
                if not part:
                    raise ValueError("Truncated fiscal archive object")
                chunks.append(part)
                remaining-=len(part)
            if os.fstat(fd).st_size!=info.st_size:
                raise ValueError("Fiscal archive object changed")
            raw=b"".join(chunks)
            try:
                return AESGCM(self._key).decrypt(raw[:12],raw[28:]+raw[12:28],self._aad(key))
            except Exception:
                raise ValueError("Fiscal archive authentication failed") from None
        finally:
            os.close(fd)

    def _put(self,key: str,value: bytes)->None:
        with self._directory() as directory:
            self._put_at(directory,key,value)

    def _put_at(self,directory: int,key: str,value: bytes)->None:
        path=self._path(key).name
        if type(value) is not bytes or not 1<=len(value)<=_MAX_BYTES:
            raise ValueError("Invalid fiscal archive payload")
        try:
            prior=self._get_at(directory,key)
        except FileNotFoundError:
            pass
        else:
            if prior!=value:
                raise ValueError("Fiscal archive write-once conflict")
            os.fsync(directory)
            return
        tmp=".tmp-"+os.urandom(24).hex()
        created=False
        try:
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
            created=True
            try:
                data=self._seal(key,value)
                offset=0
                while offset<len(data):
                    count=os.write(fd,data[offset:])
                    if count<=0:
                        raise OSError("Incomplete archive write")
                    offset+=count
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(tmp,path,src_dir_fd=directory,dst_dir_fd=directory,follow_symlinks=False)
            except FileExistsError:
                pass
            if self._get_at(directory,key)!=value:
                raise ValueError("Fiscal archive write-once conflict")
            os.fsync(directory)
        finally:
            if created:
                os.unlink(tmp,dir_fd=directory)
                os.fsync(directory)

    async def get(self,key: str)->bytes:
        return await asyncio.to_thread(self._get,key)

    async def put(self,key: str,value: bytes)->None:
        if type(value) not in (bytes,bytearray,memoryview) or not 1<=(value.nbytes if isinstance(value,memoryview) else len(value))<=_MAX_BYTES:
            raise ValueError("Invalid fiscal archive payload")
        await asyncio.to_thread(self._put,key,bytes(value))

async def create_local_fiscal_archive(config: LocalFiscalArchiveConfig)->LocalFiscalArchive:
    if type(config) is not LocalFiscalArchiveConfig:
        raise ValueError("Invalid fiscal archive configuration")
    snapshot=LocalFiscalArchiveConfig(config.directory,config.tenant_id,config.key_id,bytes(config.key) if type(config.key) in (bytes,bytearray) else config.key)
    return await asyncio.to_thread(LocalFiscalArchive,snapshot)
