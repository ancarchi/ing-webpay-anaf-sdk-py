"""Full and partial credit notes and atomic fiscal-credit reservations."""
from __future__ import annotations
from collections.abc import Mapping,Awaitable,Callable
import re
from .ing_webpay_status_matcher import own_record
from types import MappingProxyType
from typing import Any,TypedDict,NotRequired,Literal,Protocol
from .vat_ubl import FiscalInvoiceInput,FiscalCreditNoteInput,FiscalValidationError,calculate_fiscal_totals,create_invoice_ubl,create_credit_note_ubl,sha256_fiscal_artifact,_is_int,_snapshot_invoice,_validate,_date
from .fiscal_identity import normalize_cui

FiscalReversalReason=Literal["customer_refund","chargeback_dispute","billing_error","service_cancellation","goodwill"]

class FiscalReversalInput(TypedDict):
    creditNoteNumber: str
    reversalIssueDate: str
    originalInvoice: FiscalInvoiceInput
    reason: FiscalReversalReason
    reasonDetails: NotRequired[str]
    partialAmountMinor: NotRequired[int]

class FiscalCreditReservation(TypedDict):
    accountScope: str
    issuerCui: str
    originalDocumentId: str
    originalXmlSha256: str
    originalInvoiceNumber: str
    originalInvoiceDate: str
    originalGrossMinor: int
    creditNoteNumber: str
    creditXmlSha256: str
    creditGrossMinor: int
    currency: str

class _FiscalCreditReserved(TypedDict):
    kind: Literal["reserved","existing"]
    identity: FiscalCreditReservation
    xml: str

class _FiscalCreditUnavailable(TypedDict):
    kind: Literal["limit_exceeded","conflict","not_authorized","manual_review"]

FiscalCreditReservationResult = _FiscalCreditReserved | _FiscalCreditUnavailable

class _CreditReservationAcknowledgement(TypedDict):
    kind: Literal["reserved","existing"]
    identity: FiscalCreditReservation

class _CreditReservationConflict(TypedDict):
    kind: Literal["limit_exceeded","conflict"]

FiscalCreditStoreResult = _CreditReservationAcknowledgement | _CreditReservationConflict

class FiscalCreditReservationStore(Protocol):
    """Atomic original identity, authorization scope, unique number and cumulative amount enforcement."""
    async def reserve(self,identity: Mapping[str,Any])->FiscalCreditStoreResult: ...

def _snapshot_reversal(raw: Any)->dict:
    value=own_record(raw)
    if value is None:
        raise FiscalValidationError("Invalid fiscal reversal record")
    value["originalInvoice"]=_snapshot_invoice(value.get("originalInvoice"))
    _validate(value["originalInvoice"])
    return value

def validate_fiscal_reversal(input: FiscalReversalInput)->None:
    _validate_reversal(_snapshot_reversal(input))

def _validate_reversal(input: FiscalReversalInput)->None:
    number=input.get("creditNoteNumber")
    original=input["originalInvoice"]
    if type(number) is not str or not number.strip():
        raise FiscalValidationError("Credit note number is required")
    if number.strip()==original["invoiceNumber"].strip():
        raise FiscalValidationError("Credit note number must be distinct from original invoice number")
    issue=input.get("reversalIssueDate")
    if type(issue) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",issue):
        raise FiscalValidationError("Reversal issue date must follow YYYY-MM-DD format")
    _date(issue,"Reversal issue date")
    if type(input.get("reason")) is not str or input["reason"] not in ("customer_refund","chargeback_dispute","billing_error","service_cancellation","goodwill"):
        raise FiscalValidationError("Invalid fiscal reversal reason")
    if issue<original["issueDate"]:
        raise FiscalValidationError("Reversal issue date cannot precede original invoice issue date")
    if "partialAmountMinor" in input:
        amount=input["partialAmountMinor"]
        if not _is_int(amount) or amount<=0:
            raise FiscalValidationError("Partial refund amount must be a positive integer")
        if amount>calculate_fiscal_totals(original)["grossAmountMinor"]:
            raise FiscalValidationError("Partial refund amount exceeds original invoice gross total")

def build_fiscal_credit_note(input: FiscalReversalInput)->FiscalCreditNoteInput:
    input=_snapshot_reversal(input)
    _validate_reversal(input)
    original=input["originalInvoice"]
    if "partialAmountMinor" in input:
        rates={line["vatRateBasisPoints"] for line in original["lines"]}
        if len(rates)!=1:
            raise FiscalValidationError("A partial credit note with mixed VAT rates requires explicit line allocation")
        rate=int(next(iter(rates)))
        gross=int(input["partialAmountMinor"])
        divisor=10000+rate
        net=(gross*10000+divisor//2)//divisor
        if net+(net*rate+5000)//10000!=gross:
            raise FiscalValidationError("Partial gross amount cannot be represented exactly with the VAT rate and minor units")
        lines=[{"id":"1","description":f'Partial reversal / credit note for {original["invoiceNumber"]} ({input["reason"]})',"quantity":1,"unitCode":"EA","unitNetAmountMinor":net,"vatRateBasisPoints":rate}]
    else:
        lines=[{**line,"id":str(index+1),"description":"Credit note: "+line["description"]} for index,line in enumerate(original["lines"])]
    return {"invoiceNumber":input["creditNoteNumber"].strip(),"issueDate":input["reversalIssueDate"].strip(),"currency":original["currency"],"issuer":original["issuer"],"customer":original["customer"],"lines":lines,"originalInvoiceNumber":original["invoiceNumber"].strip(),"originalInvoiceDate":original["issueDate"].strip()}

def _id(value: object)->bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,128}",value) is not None

async def reserve_fiscal_credit_note(input: Mapping[str,Any],*,authorize: Callable[[Mapping[str,Any]],Awaitable[bool]],store: FiscalCreditReservationStore)->FiscalCreditReservationResult:
    input=_snapshot_reversal(input)
    original=input["originalInvoice"]
    if not _id(input.get("accountScope")) or not _id(input.get("originalDocumentId")) or original["issuer"].get("partyType")!="company" or type(original["issuer"].get("taxId")) is not str:
        raise FiscalValidationError("Invalid fiscal credit reservation scope")
    issuer=normalize_cui(original["issuer"]["taxId"])
    if not issuer:
        raise FiscalValidationError("Invalid original issuer")
    original_xml=create_invoice_ubl(original)
    original_gross=calculate_fiscal_totals(original)["grossAmountMinor"]
    note=build_fiscal_credit_note(input)
    xml=create_credit_note_ubl(note)
    gross=calculate_fiscal_totals(note)["grossAmountMinor"]
    if not 0<gross<=original_gross:
        raise FiscalValidationError("Invalid fiscal credit reservation amount")
    identity=MappingProxyType({"accountScope":input["accountScope"],"issuerCui":issuer,"originalDocumentId":input["originalDocumentId"],"originalXmlSha256":sha256_fiscal_artifact(original_xml),"originalInvoiceNumber":original["invoiceNumber"],"originalInvoiceDate":original["issueDate"],"originalGrossMinor":original_gross,"creditNoteNumber":note["invoiceNumber"],"creditXmlSha256":sha256_fiscal_artifact(xml),"creditGrossMinor":gross,"currency":note["currency"]})
    if await authorize(identity) is not True:
        return {"kind":"not_authorized"}
    try:
        result=own_record(await store.reserve(identity))
        if result is None or type(result.get("kind")) is not str:
            return {"kind":"manual_review"}
        kind=result.get("kind")
        if kind in ("limit_exceeded","conflict"):
            return {"kind":kind}
        rec=own_record(result.get("identity"))
        if kind not in ("reserved","existing") or rec is None or set(rec)!=set(identity) or any(k not in rec or type(rec[k]) is not type(v) or rec[k]!=v for k,v in identity.items()):
            return {"kind":"manual_review"}
        return {"kind":kind,"identity":dict(identity),"xml":xml}
    except Exception:
        return {"kind":"manual_review"}
