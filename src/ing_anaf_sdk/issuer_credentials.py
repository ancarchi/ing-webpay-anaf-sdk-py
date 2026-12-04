"""Tenant/issuer-bound OAuth token custody with AES-GCM and conditional durable updates."""
from __future__ import annotations
from dataclasses import dataclass,field
from collections.abc import Mapping
import json
import os
import re
from .ing_webpay_status_matcher import own_record
from typing import Any,Protocol,TypedDict,Literal
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .fiscal_identity import normalize_cui
from .oauth_body import valid_oauth_token
from .secret_vault import _encode,_decode
from .strict_json import parse_strict_provider_json

class IssuerCredentialScope(TypedDict):
    tenantId: str
    issuerCui: str

class IssuerOAuthTokens(TypedDict):
    accessToken: str
    refreshToken: str

class EncryptedIssuerCredentialRecord(IssuerCredentialScope):
    keyId: str
    version: int
    encryptedTokens: str
    state: Literal["active","revoked"]

class IssuerCredentialUpdate(TypedDict):
    scope: IssuerCredentialScope
    expectedVersion: int | None
    next: EncryptedIssuerCredentialRecord

class SealedIssuerTokens(TypedDict):
    keyId: str
    encryptedTokens: str

class IssuerCredentialStore(Protocol):
    async def read(self,scope: IssuerCredentialScope)->EncryptedIssuerCredentialRecord | None: ...
    async def compare_and_swap(self,input: IssuerCredentialUpdate)->bool: ...
    async def revoke(self,scope: IssuerCredentialScope,expected_version: int)->bool: ...

@dataclass(frozen=True,slots=True)
class IssuerCredentialCipherConfig:
    active_key_id: str
    keys: Mapping[str,bytes]=field(repr=False)

def _json(value: Any)->bytes:
    return json.dumps(value,separators=(",",":"),ensure_ascii=False).encode()

def _version(value: object)->bool:
    return type(value) is int and 1<=value<=9007199254740991

def _pair(tokens: object)->bool:
    return type(tokens) is dict and all(type(k) is str for k in tokens) and set(tokens)=={"accessToken","refreshToken"} and all(valid_oauth_token(tokens.get(k)) and len(tokens[k])<=16000 for k in ("accessToken","refreshToken"))

class IssuerCredentialCipher:
    def __init__(self,config: IssuerCredentialCipherConfig):
        pattern=r"[A-Za-z0-9_-]{1,32}"
        if type(config) is not IssuerCredentialCipherConfig:
            raise ValueError("Invalid issuer encryption configuration")
        keys=own_record(config.keys)
        if keys is None or not 1<=len(keys)<=64 or any(not re.fullmatch(pattern,k) or type(v) not in (bytes,bytearray) or len(v)!=32 for k,v in keys.items()):
            raise ValueError("Invalid issuer encryption key")
        self._keys={k:bytes(v) for k,v in keys.items()}
        if type(config.active_key_id) is not str or not re.fullmatch(pattern,config.active_key_id) or config.active_key_id not in self._keys:
            raise ValueError("No valid active issuer encryption key")
        self._active=config.active_key_id

    @property
    def readonly_active_key_id(self)->str:
        return self._active

    def normalize_scope(self,scope: Mapping[str,Any])->IssuerCredentialScope:
        scope=own_record(scope)
        if scope is None:raise ValueError("Invalid tenant scope")
        tenant=scope.get("tenantId")
        if type(tenant) is not str or not re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",tenant):
            raise ValueError("Invalid tenant scope")
        cui=normalize_cui(scope.get("issuerCui"))
        if not cui:
            raise ValueError("Invalid issuer tax identifier")
        return {"tenantId":tenant,"issuerCui":cui}

    def _aad(self,scope: Mapping[str,Any],version: int)->bytes:
        if not _version(version):
            raise ValueError("Invalid token version")
        s=self.normalize_scope(scope)
        return _json(["anaf:issuer-credentials:v1",s["tenantId"],s["issuerCui"],version])

    def seal(self,scope: IssuerCredentialScope,version: int,tokens: IssuerOAuthTokens)->SealedIssuerTokens:
        tokens=own_record(tokens)
        if not _pair(tokens):
            raise ValueError("Invalid OAuth token pair")
        payload=_json({"accessToken":tokens["accessToken"],"refreshToken":tokens["refreshToken"]})
        if len(payload)>32768:
            raise ValueError("OAuth token pair exceeds encrypted payload limit")
        nonce=os.urandom(12)
        value=AESGCM(self._keys[self._active]).encrypt(nonce,payload,self._aad(scope,version))
        return {"keyId":self._active,"encryptedTokens":".".join(map(_encode,(nonce,value[-16:],value[:-16])))}

    def open(self,record: EncryptedIssuerCredentialRecord,scope: IssuerCredentialScope)->IssuerOAuthTokens:
        try:
            record=own_record(record)
            if record is None or self.normalize_scope(scope)!=self.normalize_scope(record) or type(record.get("state")) is not str or record["state"]!="active" or type(record.get("keyId")) is not str:
                raise ValueError()
            key=self._keys[record["keyId"]]
            envelope=record["encryptedTokens"]
            if type(envelope) is not str or len(envelope)>44000:
                raise ValueError()
            parts=envelope.split(".")
            if len(parts)!=3 or not all(parts):
                raise ValueError()
            nonce,tag,ciphertext=map(_decode,parts)
            if len(nonce)!=12 or len(tag)!=16 or len(ciphertext)>32768:
                raise ValueError()
            data=parse_strict_provider_json(AESGCM(key).decrypt(nonce,ciphertext+tag,self._aad(scope,record["version"])).decode())
            if not _pair(data):
                raise ValueError()
            return {"accessToken":data["accessToken"],"refreshToken":data["refreshToken"]}
        except Exception:
            raise ValueError("Issuer credential authentication failed") from None

def create_issuer_credential_cipher(config: IssuerCredentialCipherConfig)->IssuerCredentialCipher:
    return IssuerCredentialCipher(config)

async def save_issuer_credentials(store: IssuerCredentialStore,cipher: IssuerCredentialCipher,scope: IssuerCredentialScope,tokens: IssuerOAuthTokens)->bool:
    normalized=cipher.normalize_scope(scope)
    tokens=own_record(tokens)
    if not _pair(tokens):raise ValueError("Invalid OAuth token pair")
    prior=await store.read(dict(normalized))
    expected=None
    if prior is not None:
        prior=own_record(prior)
        if prior is None:raise ValueError("Invalid issuer credential state")
        expected=prior.get("version")
        if not _version(expected):
            raise ValueError("Invalid issuer credential state")
        if cipher.normalize_scope(prior)!=normalized or type(prior.get("state")) is not str or prior["state"]!="active" or expected>=9007199254740991:
            raise ValueError("Issuer credential update requires a valid active record")
        cipher.open(prior,normalized)
    version=(expected or 0)+1
    value=cipher.seal(normalized,version,tokens)
    return await store.compare_and_swap({"scope":dict(normalized),"expectedVersion":expected,"next":{**normalized,"version":version,"state":"active",**value}}) is True

async def read_issuer_credentials(store: IssuerCredentialStore,cipher: IssuerCredentialCipher,scope: IssuerCredentialScope)->IssuerOAuthTokens | None:
    normalized=cipher.normalize_scope(scope)
    record=await store.read(dict(normalized))
    if record is None:return None
    record=own_record(record)
    if record is None or type(record.get("state")) is not str or record["state"]!="active":
        return None
    return cipher.open(record,normalized)
