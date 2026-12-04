"""ANAF certificate authorization code flow with durable, browser-bound one-use state."""
from __future__ import annotations
import asyncio
import base64
from dataclasses import dataclass,field
from datetime import datetime,timezone,timedelta
import hashlib
import json
import re
import secrets
from typing import Protocol,TypedDict
from urllib.parse import urlencode,urlsplit
from .http_transport import BoundedHttpTransport,HttpTransport,_await_before,_checked_response
from .oauth_body import valid_oauth_token,read_oauth_body
from .strict_json import parse_strict_provider_json

ANAF_AUTHORIZATION_URL="https://logincert.anaf.ro/anaf-oauth2/v1/authorize"
ANAF_AUTHORIZATION_TOKEN_URL="https://logincert.anaf.ro/anaf-oauth2/v1/token"

class AnafAuthorizationFlowError(Exception):
    pass

class AuthorizationStateIdentity(TypedDict):
    stateHash: str
    browserHash: str

class AuthorizationStateRecord(AuthorizationStateIdentity):
    expiresAt: datetime

class AuthorizationStateStore(Protocol):
    """Save hashed state; consume atomically only once if browser and TTL match."""
    async def save(self,item: AuthorizationStateRecord)->None: ...
    async def consume(self,item: AuthorizationStateIdentity)->bool: ...

@dataclass(frozen=True,slots=True)
class AnafOAuthApplication:
    client_id: str
    redirect_uri: str

@dataclass(frozen=True,slots=True)
class AnafAuthorizationRequest:
    authorization_url: str=field(repr=False)
    state: str=field(repr=False)
    browser_nonce: str=field(repr=False)

@dataclass(frozen=True,slots=True)
class AnafAuthorizationTokens:
    access_token: str=field(repr=False)
    refresh_token: str=field(repr=False)
    expires_at: datetime

def _hash(value: str)->str:
    return hashlib.sha256(value.encode()).hexdigest()

def _state_hash(state: str,app: AnafOAuthApplication)->str:
    return _hash(json.dumps(["anaf-oauth-state:v2",state,app.client_id,app.redirect_uri],ensure_ascii=False,separators=(",",":")))

def _validate(app: AnafOAuthApplication)->None:
    if type(app) is not AnafOAuthApplication or type(app.client_id) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,256}",app.client_id) or type(app.redirect_uri) is not str:
        raise AnafAuthorizationFlowError("Invalid ANAF OAuth client ID")
    try:
        if not 1<=len(app.redirect_uri)<=2048:
            raise ValueError()
        app.redirect_uri.encode("utf-8")
        uri=urlsplit(app.redirect_uri)
        if uri.scheme!="https" or not uri.hostname or uri.username is not None or uri.password is not None or "#" in app.redirect_uri or "?" in app.redirect_uri or re.search(r"[\x00-\x20\x7f\\]",app.redirect_uri):
            raise ValueError()
        _=uri.port
    except (ValueError,TypeError,UnicodeError):
        raise AnafAuthorizationFlowError("Registered callback URL must use HTTPS") from None

async def create_anaf_authorization_request(app: AnafOAuthApplication,states: AuthorizationStateStore)->AnafAuthorizationRequest:
    _validate(app)
    app=AnafOAuthApplication(app.client_id,app.redirect_uri)
    state=secrets.token_urlsafe(32)
    nonce=secrets.token_urlsafe(32)
    await states.save({"stateHash":_state_hash(state,app),"browserHash":_hash(nonce),"expiresAt":datetime.now(timezone.utc)+timedelta(minutes=5)})
    url=ANAF_AUTHORIZATION_URL+"?"+urlencode({"response_type":"code","client_id":app.client_id,"redirect_uri":app.redirect_uri,"state":state})
    return AnafAuthorizationRequest(url,state,nonce)

async def exchange_anaf_authorization_code(*,code: str,state: str,browser_nonce: str,app: AnafOAuthApplication,client_secret: str,states: AuthorizationStateStore,transport: HttpTransport | None=None)->AnafAuthorizationTokens:
    _validate(app)
    app=AnafOAuthApplication(app.client_id,app.redirect_uri)
    if not all(type(v) is str and re.fullmatch(p,v) for v,p in ((state,r"[A-Za-z0-9_-]{32,128}"),(browser_nonce,r"[A-Za-z0-9_-]{32,128}"),(code,r"[!-~]{1,4096}"),(client_secret,r"[!-~]{1,4096}"))):
        raise AnafAuthorizationFlowError("Invalid OAuth callback or client credentials")
    if await states.consume({"stateHash":_state_hash(state,app),"browserHash":_hash(browser_nonce)}) is not True:
        raise AnafAuthorizationFlowError("Expired or mismatched OAuth browser state")
    transport=transport if transport is not None else BoundedHttpTransport()
    auth=base64.b64encode(f"{app.client_id}:{client_secret}".encode()).decode("ascii")
    body=urlencode({"grant_type":"authorization_code","code":code,"redirect_uri":app.redirect_uri}).encode("ascii")
    try:
        deadline=asyncio.get_running_loop().time()+20
        response=await _await_before(deadline,lambda:transport.request(method="POST",url=ANAF_AUTHORIZATION_TOKEN_URL,headers={"content-type":"application/x-www-form-urlencoded","authorization":"Basic "+auth},body=body,timeout_ms=20000,max_bytes=65536))
        response=_checked_response(response,65536)
    except Exception:
        raise AnafAuthorizationFlowError("ANAF OAuth code exchange unavailable") from None
    if response.redirected or not 200<=response.status<300:
        raise AnafAuthorizationFlowError("ANAF authorization code rejected")
    try:
        raw=read_oauth_body(response.body)
        result=parse_strict_provider_json(raw)
    except (ValueError,UnicodeError):
        raise AnafAuthorizationFlowError("Malformed ANAF OAuth response") from None
    if not isinstance(result,dict):
        raise AnafAuthorizationFlowError("Invalid ANAF OAuth token object")
    seconds=result.get("expires_in")
    if isinstance(seconds,str) and re.fullmatch(r"[0-9]{1,10}",seconds):
        seconds=int(seconds)
    if not valid_oauth_token(result.get("access_token")) or not valid_oauth_token(result.get("refresh_token")) or "error" in result or type(seconds) not in (int,float) or not 1<=seconds<=365*24*3600 or int(seconds)!=seconds:
        raise AnafAuthorizationFlowError("Incomplete ANAF OAuth token response")
    return AnafAuthorizationTokens(result["access_token"],result["refresh_token"],datetime.now(timezone.utc)+timedelta(seconds=seconds))
