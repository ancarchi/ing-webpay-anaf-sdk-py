"""Conservative ANAF status correlation; not signature verification."""
import re
from collections.abc import Mapping, Sequence
from typing import Any,TypedDict,Literal
from .ing_webpay_status_matcher import own_record


class _AnafDownloadEvidence(TypedDict):
    kind: Literal["ready","rejected"]
    downloadId: str

class _AnafStatusWithoutEvidence(TypedDict):
    kind: Literal["processing","unknown"]

AnafStatusEvidence = _AnafDownloadEvidence | _AnafStatusWithoutEvidence

def _valid_id(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9]{1,32}", value) is not None


def interpret_anaf_status(result: Mapping[str, Any]) -> AnafStatusEvidence:
    result=own_record(result)
    if result is None or type(result.get("status")) is not str:
        return {"kind":"unknown"}
    value=result["status"].strip().lower()
    download_id=result.get("downloadId")
    if value=="in prelucrare" and (download_id is None or (type(download_id) is str and download_id=="")):
        return {"kind":"processing"}
    if not _valid_id(download_id):
        return {"kind":"unknown"}
    if value in ("ok","nok"):
        return {"kind":"ready" if value=="ok" else "rejected","downloadId":download_id}
    return {"kind":"unknown"}


def messages_for_upload(messages: Sequence[Mapping[str, Any]], upload_index: str) -> list[Mapping[str, Any]]:
    if not _valid_id(upload_index):
        raise ValueError("Invalid upload index")
    if type(messages) not in (list,tuple) or len(messages)>10000:
        raise ValueError("Invalid ANAF message inventory")
    result=[]
    for item in messages:
        row=own_record(item)
        if row is None or type(row.get("requestId")) is not str or not _valid_id(row.get("id")):
            raise ValueError("Invalid ANAF message identity")
        if row["requestId"]==upload_index:
            result.append(row)
    return result
