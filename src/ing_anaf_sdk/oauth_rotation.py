"""Durable refresh rotation; never release an unresolved lease or return an uncommitted token."""
from __future__ import annotations
from datetime import datetime,timezone
from collections.abc import Mapping,Awaitable,Callable
import re
from typing import Any,Protocol,TypedDict,Literal
from .oauth import OAuthConfig,refresh_access_token
from .oauth_body import valid_oauth_token
from .http_transport import HttpTransport

class EncryptedRefreshTokenRecord(TypedDict):
    version: int
    ciphertext: bytes
    state: Literal["current","reauthorization_required"]

class _RotatedRefresh(TypedDict):
    kind: Literal["rotated"]
    accessToken: str
    expiresAt: datetime

class _RefreshNotRotated(TypedDict):
    kind: Literal["busy","verified_rejection","reauthorization_required"]

RefreshRotationOutcome = _RotatedRefresh | _RefreshNotRotated

class RefreshTokenPersistence(TypedDict):
    expectedVersion: int
    holder: str
    ciphertext: bytes

class RefreshExchangeResult(TypedDict):
    accessToken: str
    refreshToken: str
    expiresAt: datetime

class RefreshTokenRotationStore(Protocol):
    async def current(self)->EncryptedRefreshTokenRecord: ...
    async def acquire(self,expected_version: int,holder: str,lease_seconds: int)->Literal["acquired","busy","reauthorization_required"]: ...
    async def persist(self,input: RefreshTokenPersistence)->bool: ...
    async def release_verified_failure(self,expected_version: int,holder: str)->None: ...

class VerifiedRefreshRejection(Exception):
    def __init__(self):
        super().__init__("Provider confirmed OAuth refresh rejection")

class TokenSealer(Protocol):
    def seal(self,plaintext: str,version: int)->bytes: ...
    def open(self,ciphertext: bytes,version: int)->str: ...

def _ciphertext(value: object)->bool:
    return type(value) is bytes and 1<=len(value)<=131072

async def rotate_refresh_token(*,store: RefreshTokenRotationStore,sealer: TokenSealer,exchange: Callable[[str],Awaitable[RefreshExchangeResult]],holder: str)->RefreshRotationOutcome:
    blocked={"kind":"reauthorization_required"}
    if type(holder) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",holder):
        raise ValueError("Invalid worker identity")
    current=await store.current()
    if type(current) is not dict or any(type(k) is not str for k in current):
        return blocked
    current=dict(current)
    version=current.get("version")
    if type(version) is not int or not 1<=version<9007199254740991 or not _ciphertext(current.get("ciphertext")) or type(current.get("state")) is not str or current["state"]!="current":
        return blocked
    original_ciphertext=current["ciphertext"]
    lease=await store.acquire(version,holder,60)
    if type(lease) is not str:
        return blocked
    if lease=="busy":
        return {"kind":"busy"}
    if lease!="acquired":
        return blocked
    try:
        refresh=sealer.open(original_ciphertext,version)
    except Exception:
        return blocked
    if not valid_oauth_token(refresh):
        return blocked
    try:
        result=await exchange(refresh)
    except VerifiedRefreshRejection:
        try:
            await store.release_verified_failure(version,holder)
        except Exception:
            return blocked
        return {"kind":"verified_rejection"}
    except Exception:
        return blocked
    if type(result) is not dict or any(type(k) is not str for k in result):
        return blocked
    access,refresh,expires=result.get("accessToken"),result.get("refreshToken"),result.get("expiresAt")
    if not valid_oauth_token(access) or not valid_oauth_token(refresh):
        return blocked
    try:
        if type(expires) is not datetime or expires.utcoffset() is None:
            return blocked
        expires=expires.astimezone(timezone.utc)
        if expires<=datetime.now(timezone.utc):
            return blocked
    except Exception:
        return blocked
    try:
        ciphertext=sealer.seal(refresh,version+1)
        if not _ciphertext(ciphertext):
            return blocked
        if await store.persist({"expectedVersion":version,"holder":holder,"ciphertext":ciphertext}) is True:
            return {"kind":"rotated","accessToken":access,"expiresAt":expires}
    except Exception:
        pass
    return blocked

async def rotate_anaf_credentials(*,config: OAuthConfig,store: RefreshTokenRotationStore,sealer: TokenSealer,holder: str,transport: HttpTransport | None=None)->RefreshRotationOutcome:
    # Snapshot configuration before the store or lease can yield control.
    if type(config) is OAuthConfig:
        config=OAuthConfig(config.client_id,config.client_secret)
    async def exchange(refresh: str)->RefreshExchangeResult:
        result=await refresh_access_token(config,refresh,transport)
        return {"accessToken":result.access_token,"refreshToken":result.refresh,"expiresAt":result.expires_at}
    return await rotate_refresh_token(store=store,sealer=sealer,exchange=exchange,holder=holder)
