"""Versioned AES-256-GCM envelope for account-scoped secret custody."""
from __future__ import annotations
import base64
from dataclasses import dataclass,field
import hashlib
import hmac
import os
import re
from .ing_webpay_status_matcher import own_record
from typing import Mapping,TypedDict
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_KEY_ID=re.compile(r"[A-Za-z0-9_-]{1,32}")
_SCOPE=re.compile(r"[A-Za-z0-9._:@-]{1,128}")


def _encode(value: bytes)->str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str)->bytes:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_-]*",value):
        raise ValueError("Invalid ciphertext encoding")
    raw=base64.b64decode(value+"="*((-len(value))%4),altchars=b"-_",validate=True)
    if _encode(raw)!=value:
        raise ValueError("Invalid ciphertext encoding")
    return raw


@dataclass(frozen=True,slots=True)
class SecretVaultConfig:
    active_key_id: str
    keys: Mapping[str,bytes]=field(repr=False)
    fingerprint_key: bytes=field(repr=False)
    purpose: str


class EncryptedReference(TypedDict):
    keyId: str
    envelope: str


class SecretVault:
    def __init__(self,config: SecretVaultConfig):
        if type(config) is not SecretVaultConfig or type(config.active_key_id) is not str or type(config.purpose) is not str or not _KEY_ID.fullmatch(config.active_key_id) or not _KEY_ID.fullmatch(config.purpose):
            raise ValueError("Invalid key ID or encryption purpose")
        keys=own_record(config.keys)
        if keys is None or not 1<=len(keys)<=64 or any(not _KEY_ID.fullmatch(k) or type(v) not in (bytes,bytearray) or len(v)!=32 for k,v in keys.items()):
            raise ValueError("Expected named 256-bit keys")
        self._keys={k:bytes(v) for k,v in keys.items()}
        if config.active_key_id not in self._keys or type(config.fingerprint_key) not in (bytes,bytearray) or len(config.fingerprint_key)<32:
            raise ValueError("Active key or fingerprint key is missing")
        self._active_key_id=config.active_key_id
        self._purpose=config.purpose
        self._fingerprint_key=bytes(config.fingerprint_key)
        if any(hmac.compare_digest(self._fingerprint_key,key) for key in self._keys.values()):
            raise ValueError("Fingerprint and encryption keys must differ")

    @property
    def active_key_id(self)->str:
        return self._active_key_id

    def _aad(self,account_scope: str)->bytes:
        if type(account_scope) is not str or not _SCOPE.fullmatch(account_scope):
            raise ValueError("Invalid account scope")
        return f"ing-webpay:{self._purpose}:{account_scope}".encode()

    @staticmethod
    def _reference(plaintext: str)->bytes:
        if type(plaintext) is not str or not 1<=len(plaintext)<=4096:
            raise ValueError("Invalid opaque reference")
        try:
            if len(plaintext.encode("utf-16-le"))//2>4096:
                raise ValueError("Invalid opaque reference")
            payload=plaintext.encode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid opaque reference encoding") from None
        if len(payload)>8192:
            raise ValueError("Opaque reference exceeds ciphertext limit")
        return payload

    def encrypt(self,plaintext: str,account_scope: str)->EncryptedReference:
        payload=self._reference(plaintext)
        nonce=os.urandom(12)
        encrypted=AESGCM(self._keys[self.active_key_id]).encrypt(nonce,payload,self._aad(account_scope))
        return {"keyId":self.active_key_id,"envelope":".".join(map(_encode,(nonce,encrypted[-16:],encrypted[:-16])))}

    def decrypt(self,value: EncryptedReference,account_scope: str)->str:
        value=own_record(value)
        if value is None or set(value)!={"keyId","envelope"} or type(value.get("keyId")) is not str or value["keyId"] not in self._keys:
            raise ValueError("Unknown encryption key version")
        envelope=value.get("envelope")
        if type(envelope) is not str or len(envelope)>11000:
            raise ValueError("Invalid ciphertext envelope")
        parts=envelope.split(".")
        if len(parts)!=3:
            raise ValueError("Invalid ciphertext envelope")
        nonce,tag,payload=map(_decode,parts)
        if len(nonce)!=12 or len(tag)!=16 or not 1<=len(payload)<=8192:
            raise ValueError("Invalid ciphertext parameters")
        try:
            plaintext=AESGCM(self._keys[value["keyId"]]).decrypt(nonce,payload+tag,self._aad(account_scope)).decode("utf-8")
            self._reference(plaintext)
            return plaintext
        except Exception:
            raise ValueError("Ciphertext authentication failed") from None

    def fingerprint(self,reference: str,account_scope: str)->str:
        return hmac.new(self._fingerprint_key,self._aad(account_scope)+b"\0"+self._reference(reference),hashlib.sha256).hexdigest()


def create_secret_vault(config: SecretVaultConfig)->SecretVault:
    return SecretVault(config)
