"""Direct ANAF e-Factura client. Unknown POST outcomes require reconciliation."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
import re
from typing import Any, Literal, NotRequired, TypedDict
from .http_transport import BoundedHttpTransport,HttpTransport,HttpResponse,_await_before,_checked_response
from .anaf_timeout import anaf_timeout_ms
from .anaf_header import parse_anaf_header
from .upload_response import parse_anaf_upload_acknowledgement
from .strict_json import parse_strict_provider_json
from .validator import detect_fiscal_validation_standard,AnafValidationUnavailable
from .oauth_body import valid_oauth_token

TEST_BASE_URL="https://webserviceapl.anaf.ro/test/FCTEL/rest"
PRODUCTION_BASE_URL="https://webserviceapl.anaf.ro/prod/FCTEL/rest"


class AnafExplicitError(Exception):
    pass


class AnafAuthorizationError(Exception):
    pass


class AnafAmbiguousError(Exception):
    pass


@dataclass(frozen=True,slots=True)
class AnafConfig:
    token: str = field(repr=False)
    cui: str
    production: bool = False


class SpvMessage(TypedDict):
    createdAt: str
    requestId: str
    messageType: str
    details: str
    id: str


class UploadAcknowledgement(TypedDict):
    uploadIndex: str


class UploadStatus(TypedDict):
    status: str
    downloadId: NotRequired[str]


def _identifier(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9]{1,32}",value) is not None


def _text(value: Any) -> str:
    # Normalize message-list scalar values to strings.
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is float and value.is_integer():
        return str(int(value))
    if isinstance(value,dict):
        return "[object Object]"
    if isinstance(value,list):
        return ",".join(_text(x) for x in value)
    return str(value)


def _error(status: int) -> Exception:
    if status in (401,403):
        return AnafAuthorizationError(f"ANAF authorization rejected (HTTP {status}).")
    if status==429 or status>=500:
        return AnafAmbiguousError(f"ANAF unavailable (HTTP {status}).")
    return AnafExplicitError(f"ANAF request rejected (HTTP {status})")


class AnafClient:
    def __init__(self,config: AnafConfig,transport: HttpTransport | None=None):
        if type(config) is not AnafConfig or type(config.production) is not bool or type(config.cui) is not str or not re.fullmatch(r"[0-9]{2,12}",config.cui):
            raise AnafExplicitError("Invalid ANAF client identity")
        self._config=AnafConfig(config.token,config.cui,config.production)
        self._transport=transport if transport is not None else BoundedHttpTransport()
        self._base=PRODUCTION_BASE_URL if self._config.production else TEST_BASE_URL

    async def _request(self,path: str,*,method: str="GET",body: bytes | None=None,limit: int=64*1024)->HttpResponse:
        if not valid_oauth_token(self._config.token):
            raise AnafAuthorizationError("ANAF access token is missing.")
        headers={"authorization":f"Bearer {self._config.token}"}
        if body is not None:
            headers["content-type"]="application/xml"
        timeout=anaf_timeout_ms()
        try:
            deadline=asyncio.get_running_loop().time()+timeout/1000
            response=await _await_before(deadline,lambda:self._transport.request(method=method,url=f"{self._base}/{path}",headers=headers,
                body=body,timeout_ms=timeout,max_bytes=limit))
            response=_checked_response(response,limit)
            if response.redirected or 300<=response.status<400:
                raise ValueError()
        except Exception:
            raise AnafAmbiguousError("ANAF request did not complete or response exceeded bounds.") from None
        if not 200<=response.status<300:
            raise _error(response.status)
        return response

    @staticmethod
    def _decode(response: HttpResponse)->str:
        try:
            return response.body.decode("utf-8")
        except UnicodeError:
            raise AnafAmbiguousError("Invalid ANAF response encoding") from None

    async def upload(self,xml: str,standard: Literal["UBL","CN"],b2c: bool)->UploadAcknowledgement:
        if type(xml) is not str or type(b2c) is not bool or type(standard) is not str or standard not in ("UBL","CN"):
            raise AnafExplicitError("Invalid ANAF upload parameters")
        try:
            body=xml.encode("utf-8")
        except UnicodeError:
            raise AnafExplicitError("Invalid ANAF XML encoding") from None
        if len(body)>5*1024*1024:
            raise AnafExplicitError("XML exceeds the accepted ANAF size limit.")
        try:
            detected=detect_fiscal_validation_standard(xml)
        except AnafValidationUnavailable:
            raise AnafExplicitError("Unsupported UBL document root") from None
        if (detected=="FACT1" and standard!="UBL") or (detected=="FCN" and standard!="CN"):
            raise AnafExplicitError("Upload standard does not match XML document type")
        route="uploadb2c" if b2c else "upload"
        response=await self._request(f"{route}?standard={standard}&cif={self._config.cui}",method="POST",body=body)
        ack=parse_anaf_upload_acknowledgement(self._decode(response))
        if ack["kind"]!="accepted":
            raise AnafAmbiguousError(f"ANAF upload status is unverified: {ack['reason']}")
        return {"uploadIndex":ack["uploadIndex"]}

    async def status(self,upload_index: str)->UploadStatus:
        if not _identifier(upload_index):
            raise AnafExplicitError("Invalid upload index.")
        response=await self._request(f"stareMesaj?id_incarcare={upload_index}")
        header=parse_anaf_header(self._decode(response))
        if header is None:
            raise AnafAmbiguousError("Invalid ANAF XML response envelope")
        if "errorMessage" in header:
            raise AnafExplicitError("ANAF returned an explicit status error")
        status=header.get("stare")
        if not status:
            raise AnafAmbiguousError("Status response is missing the required status attribute.")
        download=header.get("id_descarcare")
        if "id_descarcare" in header and not _identifier(download):
            raise AnafAmbiguousError("Invalid ANAF download identity")
        return {"status":status,"downloadId":download} if download else {"status":status}

    async def list_messages(self,days: int)->list[SpvMessage]:
        if type(days) not in (int,float) or not 1<=days<=60 or int(days)!=days:
            raise AnafExplicitError("Invalid message-list interval (expected 1–60 days).")
        response=await self._request(f"listaMesajeFactura?zile={int(days)}&cif={self._config.cui}",limit=1024*1024)
        try:
            data=parse_strict_provider_json(self._decode(response))
        except (ValueError,AnafAmbiguousError):
            raise AnafAmbiguousError("ANAF message list is not valid JSON.") from None
        if not isinstance(data,dict):
            raise AnafAmbiguousError("ANAF message list envelope is invalid.")
        raw=data.get("mesaje")
        if not isinstance(raw,list):
            error=data.get("eroare")
            if error is None:
                error=data.get("errorMessage")
            if isinstance(error,str) and re.match(r"^nu exist[ăa] mesaje(?:\s|$)",error.strip(),re.I):
                return []
            raise AnafAmbiguousError("ANAF message list has an unrecognized provider outcome.")
        if "eroare" in data or "errorMessage" in data:
            raise AnafAmbiguousError("ANAF message list contains conflicting provider fields.")
        result=[]
        for item in raw:
            if not isinstance(item,dict):
                raise AnafAmbiguousError("ANAF message list contains a malformed item.")
            # IDs from structured input must not be manufactured from containers.
            value=item.get("id")
            if not isinstance(value,(str,int,float)) or type(value) is bool or not _identifier(_text(value)) or not isinstance(item.get("tip"),str) or not item["tip"].strip():
                raise AnafAmbiguousError("ANAF message list item identity is unverified.")
            result.append({"createdAt":_text(item.get("data_creare")),"requestId":_text(item.get("id_solicitare")),
                           "messageType":item["tip"],"details":_text(item.get("detalii")),"id":_text(value)})
        return result

    async def download(self,download_id: str)->bytes:
        if not _identifier(download_id):
            raise AnafExplicitError("Invalid archive download ID.")
        return (await self._request(f"descarcare?id={download_id}",limit=10*1024*1024)).body


def create_anaf_client(config: AnafConfig,transport: HttpTransport | None=None)->AnafClient:
    return AnafClient(config,transport)
