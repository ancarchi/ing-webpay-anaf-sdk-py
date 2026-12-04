"""VAT-aware UBL Invoice and CreditNote with deterministic XML element ordering."""
from __future__ import annotations
from datetime import date
import hashlib
import math
import re
from .ing_webpay_status_matcher import own_record
from typing import Any, TypedDict, NotRequired, Literal, Sequence

FiscalCurrency=Literal["RON","EUR"]
FiscalDocumentType=Literal["invoice","credit_note"]

class FiscalAddress(TypedDict):
    street: str
    number: str
    city: str
    countrySubentity: str
    countryCode: str

class FiscalParty(TypedDict):
    partyType: Literal["company","individual"]
    name: str
    taxId: NotRequired[str]
    registrationNumber: NotRequired[str]
    email: NotRequired[str]
    address: FiscalAddress

class FiscalLine(TypedDict):
    id: str
    description: str
    quantity: float
    unitCode: str
    unitNetAmountMinor: int
    vatRateBasisPoints: int

class FiscalInvoiceInput(TypedDict):
    invoiceNumber: str
    issueDate: str
    currency: FiscalCurrency
    issuer: FiscalParty
    customer: FiscalParty
    lines: Sequence[FiscalLine]

class FiscalCreditNoteInput(FiscalInvoiceInput):
    originalInvoiceNumber: str
    originalInvoiceDate: str

class FiscalTotals(TypedDict):
    netAmountMinor: int
    vatAmountMinor: int
    grossAmountMinor: int

class FiscalValidationError(ValueError):
    pass

_CUSTOMIZATION="urn:cen.eu:en16931:2017#compliant#urn:efactura.mfinante.ro:CIUS-RO:1.0.1"
_PROFILE="urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"
_NS='xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"'
_MAX=9007199254740991

def _escape(value: str)->str:
    return value.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;").replace("'","&apos;")

def _element(name: str,value: str)->str:
    return f"<{name}>{_escape(value)}</{name}>"

def _is_int(v: Any)->bool:
    return type(v) in (int,float) and -_MAX<=v<=_MAX and int(v)==v

def _safe(v: int)->int:
    if not 0<=v<=_MAX:
        raise FiscalValidationError("Fiscal monetary total exceeds safe integer range")
    return v

def _quantity(v: Any)->int:
    if type(v) not in (int,float) or not 0<v<=1_000_000:
        raise FiscalValidationError("Fiscal line quantity is invalid")
    scaled=v*1000
    rounded=math.floor(scaled+0.5)
    if rounded<1 or abs(scaled-rounded)>1e-9:
        raise FiscalValidationError("Fiscal line quantity supports at most three decimals")
    return rounded

def _net(line: FiscalLine)->int:
    q=_quantity(line["quantity"])
    unit=line["unitNetAmountMinor"]
    if not _is_int(unit) or unit<0:
        raise FiscalValidationError("Invalid fiscal line economics")
    return _safe((int(unit)*q+500)//1000)

def _vat(net: int,rate: int)->int:
    if not _is_int(rate) or not 0<=rate<=10000:
        raise FiscalValidationError("Fiscal line VAT rate is invalid")
    return _safe((net*int(rate)+5000)//10000)

def _snapshot_lines(lines: Any)->list[dict]:
    if type(lines) not in (list,tuple) or len(lines)>100:
        raise FiscalValidationError("Invalid fiscal document lines")
    result=[]
    for raw in lines:
        line=own_record(raw)
        if line is None or not all(k in line for k in ("quantity","unitNetAmountMinor","vatRateBasisPoints")):
            raise FiscalValidationError("Invalid fiscal line economics")
        result.append(line)
    return result

def _snapshot_invoice(raw: Any)->dict:
    document=own_record(raw)
    if document is None:
        raise FiscalValidationError("Invalid fiscal document record")
    for role in ("issuer","customer"):
        party=own_record(document.get(role))
        if party is None:
            raise FiscalValidationError("Invalid fiscal party record")
        address=own_record(party.get("address"))
        if address is None:
            raise FiscalValidationError("Invalid fiscal address record")
        party["address"]=address
        document[role]=party
    document["lines"]=_snapshot_lines(document.get("lines"))
    return document

def calculate_fiscal_totals(input: Any)->FiscalTotals:
    input=own_record(input)
    if input is None:
        raise FiscalValidationError("Invalid fiscal document record")
    net=vat=gross=0
    for line in _snapshot_lines(input.get("lines")):
        n=_net(line)
        v=_vat(n,line["vatRateBasisPoints"])
        net,vat,gross=_safe(net+n),_safe(vat+v),_safe(gross+n+v)
    return {"netAmountMinor":net,"vatAmountMinor":vat,"grossAmountMinor":gross}

def sha256_fiscal_artifact(xml: str)->str:
    return hashlib.sha256(xml.encode("utf-8")).hexdigest()

def sha256_fiscal_artifact_bytes(content: bytes)->str:
    return hashlib.sha256(content).hexdigest()

def _text(value: Any,label: str,max_length: int)->None:
    if type(value) is not str or not value.strip() or len(value.encode("utf-16-le",errors="surrogatepass"))//2>max_length:
        raise FiscalValidationError(f"{label} is invalid")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]",value):
        raise FiscalValidationError(f"{label} contains invalid XML characters")

def _document_number(value: Any,label: str)->None:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}",value):
        raise FiscalValidationError(f"{label} is invalid")

def _date(value: Any,label: str)->None:
    try:
        if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value) or date.fromisoformat(value).isoformat()!=value:
            raise ValueError()
    except ValueError:
        raise FiscalValidationError(f"{label} is invalid") from None

def _validate_party(party: FiscalParty,label: str)->None:
    _text(party.get("name"),f"{label} name",200)
    kind=party.get("partyType")
    if type(kind) is not str or kind not in ("company","individual"):
        raise FiscalValidationError(f"{label} party type is invalid")
    tax=party.get("taxId")
    if kind=="company" and (type(tax) is not str or not re.fullmatch(r"[A-Za-z0-9.-]{2,32}",tax.strip())):
        raise FiscalValidationError(f"{label} company tax ID is required and invalid")
    if kind=="individual" and "taxId" in party:
        _text(tax,f"{label} tax ID",32)
    for field,title,length in (("registrationNumber","registration number",64),("email","email",254)):
        if field in party:
            _text(party[field],f"{label} {title}",length)
    address=party["address"]
    for field,title,length in (("street","street",200),("number","address number",32),("city","city",120),("countrySubentity","region",32)):
        _text(address.get(field),f"{label} {title}",length)
    if type(address.get("countryCode")) is not str or not re.fullmatch(r"[A-Za-z]{2,3}",address["countryCode"]):
        raise FiscalValidationError(f"{label} country code is invalid")

def _validate(input: FiscalInvoiceInput)->None:
    _document_number(input.get("invoiceNumber"),"Fiscal document number")
    _date(input.get("issueDate"),"Fiscal issue date")
    if type(input.get("currency")) is not str or input["currency"] not in ("RON","EUR"):
        raise FiscalValidationError("Fiscal currency is unsupported")
    _validate_party(input["issuer"],"Issuer")
    _validate_party(input["customer"],"Customer")
    lines=input["lines"]
    if not 1<=len(lines)<=100:
        raise FiscalValidationError("Fiscal document must contain 1 to 100 lines")
    for line in lines:
        _text(line.get("id"),"Fiscal line ID",32)
        _text(line.get("description"),"Fiscal line description",200)
        _text(line.get("unitCode"),"Fiscal line unit code",10)
        if not re.fullmatch(r"[A-Za-z0-9-]+",line["unitCode"]):
            raise FiscalValidationError("Fiscal line unit code is invalid")
        _vat(_net(line),line["vatRateBasisPoints"])
    if calculate_fiscal_totals(input)["grossAmountMinor"]<=0:
        raise FiscalValidationError("Fiscal document total must be positive")

def _money(minor: int)->str:
    return f"{int(minor)//100}.{int(minor)%100:02d}"

def _money_element(name: str,minor: int,currency: str)->str:
    return f'<{name} currencyID="{currency}">{_money(minor)}</{name}>'

def _format_quantity(quantity: float)->str:
    scaled=_quantity(quantity)
    return f"{scaled//1000}.{scaled%1000:03d}".rstrip("0").rstrip(".")

def _party(element: str,party: FiscalParty)->str:
    tax=party.get("taxId")
    name=party["name"]
    identifier="" if tax is None else f'<cac:PartyTaxScheme>{_element("cbc:CompanyID",tax)}<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>'
    personal="" if party["partyType"]!="individual" or tax is None else f'<cac:PartyIdentification>{_element("cbc:ID",tax)}</cac:PartyIdentification>'
    legal_id=party.get("registrationNumber",tax)
    legal="" if legal_id is None else f'<cac:PartyLegalEntity>{_element("cbc:RegistrationName",name)}{_element("cbc:CompanyID",legal_id)}</cac:PartyLegalEntity>'
    contact="" if "email" not in party else f'<cac:Contact>{_element("cbc:ElectronicMail",party["email"])}</cac:Contact>'
    a=party["address"]
    address="".join(("<cac:PostalAddress>",_element("cbc:StreetName",a["street"]+" "+a["number"]),_element("cbc:CityName",a["city"]),_element("cbc:CountrySubentity",a["countrySubentity"]),"<cac:Country>",_element("cbc:IdentificationCode",a["countryCode"].upper()),"</cac:Country></cac:PostalAddress>"))
    return f'<{element}><cac:Party><cac:PartyName>{_element("cbc:Name",name)}</cac:PartyName>{personal}{address}{identifier}{legal}{contact}</cac:Party></{element}>'

def _category(rate: int,element: str)->str:
    tax="S" if rate>0 else "O"
    percentage=f"<cbc:Percent>{int(rate)//100}.{int(rate)%100:02d}</cbc:Percent>" if rate>0 else ""
    exemption="" if rate>0 else "<cbc:TaxExemptionReason>Not subject to VAT</cbc:TaxExemptionReason>"
    return f"<{element}><cbc:ID>{tax}</cbc:ID>{percentage}{exemption}<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></{element}>"

def _subtotals(input: FiscalInvoiceInput)->str:
    by_rate={}
    currency=input["currency"]
    for line in input["lines"]:
        rate=line["vatRateBasisPoints"]
        net=_net(line)
        vat=_vat(net,rate)
        n,v=by_rate.get(rate,(0,0))
        by_rate[rate]=(_safe(n+net),_safe(v+vat))
    return "".join(f'<cac:TaxSubtotal>{_money_element("cbc:TaxableAmount",n,currency)}{_money_element("cbc:TaxAmount",v,currency)}{_category(rate,"cac:TaxCategory")}</cac:TaxSubtotal>' for rate,(n,v) in by_rate.items())

def _line(line: FiscalLine,currency: str,credit: bool)->str:
    quantity="CreditedQuantity" if credit else "InvoicedQuantity"
    tag="CreditNoteLine" if credit else "InvoiceLine"
    return "".join((f"<cac:{tag}>",_element("cbc:ID",line["id"]),f'<cbc:{quantity} unitCode="{_escape(line["unitCode"])}">{_format_quantity(line["quantity"])}</cbc:{quantity}>',_money_element("cbc:LineExtensionAmount",_net(line),currency),"<cac:Item>",_element("cbc:Name",line["description"]),_category(line["vatRateBasisPoints"],"cac:ClassifiedTaxCategory"),"</cac:Item><cac:Price>",_money_element("cbc:PriceAmount",line["unitNetAmountMinor"],currency),f"</cac:Price></cac:{tag}>"))

def _render(input: FiscalInvoiceInput,credit: bool)->str:
    root="CreditNote" if credit else "Invoice"
    currency=input["currency"]
    totals=calculate_fiscal_totals(input)
    n,v,g=(totals[k] for k in ("netAmountMinor","vatAmountMinor","grossAmountMinor"))
    ref="" if not credit else f'<cac:BillingReference><cac:InvoiceDocumentReference>{_element("cbc:ID",input["originalInvoiceNumber"])}{_element("cbc:IssueDate",input["originalInvoiceDate"])}</cac:InvoiceDocumentReference></cac:BillingReference>'
    return "".join(('<?xml version="1.0" encoding="UTF-8"?>',f'<{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2" {_NS}>',_element("cbc:CustomizationID",_CUSTOMIZATION),_element("cbc:ProfileID",_PROFILE),_element("cbc:ID",input["invoiceNumber"]),_element("cbc:IssueDate",input["issueDate"]),_element("cbc:CreditNoteTypeCode" if credit else "cbc:InvoiceTypeCode","381" if credit else "380"),_element("cbc:DocumentCurrencyCode",currency),ref,_party("cac:AccountingSupplierParty",input["issuer"]),_party("cac:AccountingCustomerParty",input["customer"]),"<cac:TaxTotal>",_money_element("cbc:TaxAmount",v,currency),_subtotals(input),"</cac:TaxTotal><cac:LegalMonetaryTotal>",_money_element("cbc:LineExtensionAmount",n,currency),_money_element("cbc:TaxExclusiveAmount",n,currency),_money_element("cbc:TaxInclusiveAmount",g,currency),_money_element("cbc:PayableAmount",g,currency),"</cac:LegalMonetaryTotal>","".join(_line(line,currency,credit) for line in input["lines"]),f"</{root}>"))

def create_invoice_ubl(input: FiscalInvoiceInput)->str:
    input=_snapshot_invoice(input)
    _validate(input)
    return _render(input,False)

def create_credit_note_ubl(input: FiscalCreditNoteInput)->str:
    input=_snapshot_invoice(input)
    _validate(input)
    if type(input.get("originalInvoiceNumber")) is not str or type(input.get("originalInvoiceDate")) is not str or not input["originalInvoiceNumber"] or not input["originalInvoiceDate"]:
        raise FiscalValidationError("Credit note requires the original invoice number and date")
    _document_number(input["originalInvoiceNumber"],"Original invoice number")
    _date(input["originalInvoiceDate"],"Original invoice date")
    return _render(input,True)
