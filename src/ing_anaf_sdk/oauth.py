"""ANAF OAuth2 refresh; decoded JWT claims are not signature verification."""
from __future__ import annotations
import asyncio
import base64
from dataclasses import dataclass,field
from datetime import datetime,timezone,timedelta
import re
from typing import Callable
from urllib.parse import urlencode
from .anaf_client import AnafAmbiguousError,AnafAuthorizationError
from .anaf_timeout import anaf_timeout_ms
from .http_transport import BoundedHttpTransport,HttpTransport,_await_before,_checked_response
from .oauth_body import read_oauth_body,valid_oauth_token
from .strict_json import parse_strict_provider_json

ENDPOINT_TOKEN="https://logincert.anaf.ro/anaf-oauth2/v1/token"
_MAX_SECONDS=366*24*3600


@dataclass(frozen=True,slots=True)
class OAuthConfig:
    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True,slots=True)
class RefreshedToken:
    access_token: str = field(repr=False)
    refresh: str = field(repr=False)
    expires_at: datetime


def _jwt_exp(token: str)->datetime:
    payload=token.split(".")[1]
    raw=base64.b64decode(payload+"="*((-len(payload))%4),altchars=b"-_",validate=True)
    data=parse_strict_provider_json(raw.decode("utf-8"))
    exp=data.get("exp") if isinstance(data,dict) else None
    if type(exp) not in (int,float):
        raise ValueError()
    return datetime.fromtimestamp(exp,tz=timezone.utc)


async def refresh_access_token(config: OAuthConfig,refresh: str,transport: HttpTransport | None=None,
                               now: Callable[[],datetime]=lambda:datetime.now(timezone.utc))->RefreshedToken:
    if type(config) is not OAuthConfig:
        raise AnafAuthorizationError("Invalid ANAF OAuth configuration.")
    client_id,client_secret=config.client_id,config.client_secret
    if type(client_id) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,256}",client_id) or type(client_secret) is not str or not re.fullmatch(r"[!-~]{1,4096}",client_secret):
        raise AnafAuthorizationError("ANAF OAuth client credentials are missing.")
    if not valid_oauth_token(refresh):
        raise AnafAuthorizationError("ANAF refresh token is missing.")
    transport=transport if transport is not None else BoundedHttpTransport()
    timeout=anaf_timeout_ms()
    auth=base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    try:
        deadline=asyncio.get_running_loop().time()+timeout/1000
        response=await _await_before(deadline,lambda:transport.request(method="POST",url=ENDPOINT_TOKEN,
                headers={"authorization":f"Basic {auth}","content-type":"application/x-www-form-urlencoded"},
                body=urlencode({"grant_type":"refresh_token","refresh_token":refresh}).encode("ascii"),timeout_ms=timeout,max_bytes=64*1024))
        response=_checked_response(response,64*1024)
    except Exception:
        raise AnafAmbiguousError("ANAF OAuth refresh did not complete") from None
    if response.redirected or 300<=response.status<400:
        raise AnafAmbiguousError("Unexpected ANAF OAuth redirect")
    if response.status in (400,401,403):
        raise AnafAuthorizationError(f"ANAF rejected the refresh token (HTTP {response.status}). Explicit certificate reauthorization is required.")
    if not 200<=response.status<300:
        raise AnafAmbiguousError(f"ANAF OAuth indisponibil (HTTP {response.status}).")
    try:
        data=parse_strict_provider_json(read_oauth_body(response.body))
        if not isinstance(data,dict):
            raise ValueError()
    except (ValueError,UnicodeError):
        raise AnafAmbiguousError("Invalid ANAF OAuth response.") from None
    if not valid_oauth_token(data.get("access_token")) or "error" in data or ("refresh_token" in data and not valid_oauth_token(data["refresh_token"])):
        raise AnafAmbiguousError("Invalid ANAF OAuth token response.")
    seconds=data.get("expires_in")
    if isinstance(seconds,str) and re.fullmatch(r"[0-9]{1,10}",seconds):
        seconds=int(seconds)
    if "expires_in" in data and (type(seconds) not in (int,float) or not 1<=seconds<=_MAX_SECONDS or int(seconds)!=seconds):
        raise AnafAmbiguousError("Invalid ANAF OAuth expiration.")
    try:
        start=now()
        if type(start) is not datetime or start.utcoffset() is None:
            raise ValueError()
        expires=start+timedelta(seconds=seconds) if "expires_in" in data else _jwt_exp(data["access_token"])
        if not timedelta(0)<expires-start<=timedelta(seconds=_MAX_SECONDS):
            raise ValueError()
    except (ValueError,TypeError,IndexError,OverflowError,OSError,AttributeError):
        raise AnafAmbiguousError("OAuth response has no valid expiration time.") from None
    return RefreshedToken(data["access_token"],data.get("refresh_token",refresh),expires)
