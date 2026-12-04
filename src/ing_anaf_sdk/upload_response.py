"""A verified upload index or an inconclusive provider response."""
import re
from typing import TypedDict,Literal
from .anaf_header import parse_anaf_header


class _AcceptedUpload(TypedDict):
    kind: Literal["accepted"]
    uploadIndex: str

class _UnverifiedUpload(TypedDict):
    kind: Literal["unverified"]
    reason: str

AnafUploadAcknowledgement = _AcceptedUpload | _UnverifiedUpload

def parse_anaf_upload_acknowledgement(xml: str) -> AnafUploadAcknowledgement:
    header = parse_anaf_header(xml)
    if header is None:
        return {"kind": "unverified", "reason": "invalid_xml_envelope"}
    if header.get("ExecutionStatus") != "0" or "errorMessage" in header:
        return {"kind": "unverified", "reason": "unconfirmed_execution_status"}
    index = header.get("index_incarcare")
    if index is None or not re.fullmatch(r"[0-9]{1,32}", index):
        return {"kind": "unverified", "reason": "invalid_or_missing_upload_index"}
    return {"kind": "accepted", "uploadIndex": index}
