"""CIUS-RO non-VAT Invoice/CreditNote renderer; advisory until official validation."""
from __future__ import annotations
from decimal import Context,Decimal,ROUND_HALF_UP,localcontext
import math,re
from datetime import date
from .ing_webpay_status_matcher import own_record
from typing import TypedDict,NotRequired,Literal
from .fiscal_identity import INDIVIDUAL_PLACEHOLDER_ID,iso_county_code,cius_city_name,normalize_cnp,normalize_cui
from .vat_ubl import _escape,_element,_CUSTOMIZATION,_NS

class FiscalParty(TypedDict):
    name: str
    taxId: str
    tradeRegister: NotRequired[str]
    street: str
    city: str
    county: str
    country: str

class FiscalLine(TypedDict):
    name: str
    quantity: float
    unitPrice: float

class OriginalReference(TypedDict):
    number: str
    issueDate: str

class FiscalDocument(TypedDict):
    kind: Literal["invoice","credit_note"]
    number: str
    issueDate: str
    dueDate: NotRequired[str]
    reverse: NotRequired[OriginalReference]
    supplier: FiscalParty
    client: FiscalParty
    lines: list[FiscalLine]
    currency: str
    vatExemptionNote: str

class IncompleteFiscalDataError(ValueError):
    pass

def _text(value,limit,*,empty=False):
    if type(value) is not str or len(value)>limit or (not empty and not value.strip()) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]",value):
        raise IncompleteFiscalDataError("Invalid fiscal document text.")

def _date(value):
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
        raise IncompleteFiscalDataError("Invalid fiscal document date.")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise IncompleteFiscalDataError("Invalid fiscal document date.") from None

def _party_snapshot(raw):
    p=own_record(raw)
    if p is None:
        raise IncompleteFiscalDataError("Invalid fiscal party.")
    for field,limit in (("name",200),("street",255),("city",128),("county",128),("taxId",64),("country",3)):
        _text(p.get(field),limit,empty=field=="country")
    if p["country"] and not re.fullmatch(r"[A-Za-z]{2,3}",p["country"]):
        raise IncompleteFiscalDataError("Invalid fiscal country.")
    if "tradeRegister" in p:_text(p["tradeRegister"],64,empty=True)
    return p

def _party(p: FiscalParty,role: str)->tuple[str,str,str]:
    county=iso_county_code(p["county"])
    if not county:
        raise IncompleteFiscalDataError(f"{role}: unrecognized county.")
    city=cius_city_name(p["city"],county)
    if not city:
        raise IncompleteFiscalDataError(f"{role}: city does not match the county. Bucharest requires SECTOR1 through SECTOR6.")
    raw=p["taxId"].strip()
    code=INDIVIDUAL_PLACEHOLDER_ID if raw==INDIVIDUAL_PLACEHOLDER_ID else normalize_cnp(raw) if len(raw)==13 else normalize_cui(raw)
    if not code:
        # Avoid leaking partial personal identifiers in exception messages.
        raise IncompleteFiscalDataError(f"{role}: invalid tax identifier ({len(raw)} characters).")
    return county,city,code

def validate_fiscal_party(p: FiscalParty,role: str)->str | None:
    try:
        _party(_party_snapshot(p),role)
        return None
    except IncompleteFiscalDataError as error:
        return str(error)

def _fixed(value: float)->str:
    # Round the underlying binary floating-point value, not its decimal display.
    if type(value) not in (int,float) or not -1e21<value<1e21:
        raise IncompleteFiscalDataError("Invalid monetary value.")
    with localcontext(Context(prec=80,rounding=ROUND_HALF_UP)):
        return format(Decimal.from_float(float(value)).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP),"f")

def _money(name: str,value: float,currency: str)->str:
    return f'<{name} currencyID="{_escape(currency)}">{_fixed(value)}</{name}>'

def _decimal_operand(value: float)->Decimal:
    if type(value) not in (int,float) or not -1e21<value<1e21:
        raise IncompleteFiscalDataError("Invalid fiscal quantity or price.")
    return Decimal(repr(float(value)))

def _number(value: float)->str:
    d=_decimal_operand(value)
    if not d:
        return "0"
    text=format(d,"f")
    return text.rstrip("0").rstrip(".") if "." in text else text

def _price(value: float)->str:
    text=_number(abs(value))
    whole,sep,fraction=text.partition(".")
    return whole+"."+fraction.ljust(2,"0")

def _line_amount(quantity: float,price: float)->Decimal:
    with localcontext(Context(prec=80,rounding=ROUND_HALF_UP)):
        amount=abs(_decimal_operand(quantity)*_decimal_operand(price))
        if amount>=Decimal("1e21"):
            raise IncompleteFiscalDataError("Invalid monetary value.")
        return amount.quantize(Decimal("0.01"))

def _address(p: FiscalParty,county: str,city: str)->str:
    return "".join(("<cac:PostalAddress>",_element("cbc:StreetName",p["street"].strip()),_element("cbc:CityName",city),_element("cbc:CountrySubentity",county),"<cac:Country>",_element("cbc:IdentificationCode",p["country"] or "RO"),"</cac:Country></cac:PostalAddress>"))

def _supplier(p: FiscalParty,county: str,city: str,code: str)->str:
    return "".join(("<cac:AccountingSupplierParty><cac:Party>",_address(p,county,city),"<cac:PartyTaxScheme>",_element("cbc:CompanyID",code),"<cac:TaxScheme><cbc:ID>!</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme><cac:PartyLegalEntity>",_element("cbc:RegistrationName",p["name"].strip()),_element("cbc:CompanyID",p.get("tradeRegister","").strip() or code),"</cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>"))

def _client(p: FiscalParty,county: str,city: str,code: str)->str:
    return "".join(("<cac:AccountingCustomerParty><cac:Party>",_address(p,county,city),"<cac:PartyLegalEntity>",_element("cbc:RegistrationName",p["name"].strip()),_element("cbc:CompanyID",code),"</cac:PartyLegalEntity></cac:Party></cac:AccountingCustomerParty>"))

def _tax(net: Decimal,currency: str)->str:
    def exact(name):return f'<{name} currencyID="{currency}">{net:.2f}</{name}>'
    return "".join(("<cac:TaxTotal>",_money("cbc:TaxAmount",0,currency),"<cac:TaxSubtotal>",exact("cbc:TaxableAmount"),_money("cbc:TaxAmount",0,currency),"<cac:TaxCategory><cbc:ID>O</cbc:ID><cbc:Percent>0.00</cbc:Percent><cbc:TaxExemptionReasonCode>VATEX-EU-O</cbc:TaxExemptionReasonCode><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal><cac:LegalMonetaryTotal>",*(exact("cbc:"+field) for field in ("LineExtensionAmount","TaxExclusiveAmount","TaxInclusiveAmount","PayableAmount")),"</cac:LegalMonetaryTotal>"))

def _line(line: FiscalLine,index: int,currency: str,credit: bool)->str:
    q=float(line["quantity"])
    p=float(line["unitPrice"])
    tag="CreditNoteLine" if credit else "InvoiceLine"
    quantity="CreditedQuantity" if credit else "InvoicedQuantity"
    return "".join((f"<cac:{tag}>",_element("cbc:ID",str(index+1)),f'<cbc:{quantity} unitCode="C62">{_number(q)}</cbc:{quantity}>',f'<cbc:LineExtensionAmount currencyID="{currency}">{_line_amount(q,p):.2f}</cbc:LineExtensionAmount>',"<cac:Item>",_element("cbc:Name",line["name"]),"<cac:ClassifiedTaxCategory><cbc:ID>O</cbc:ID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item><cac:Price>",f'<cbc:PriceAmount currencyID="{currency}">{_price(p)}</cbc:PriceAmount>',f"</cac:Price></cac:{tag}>"))

def build_cius_xml(doc: FiscalDocument)->dict[str,str]:
    doc=own_record(doc)
    if doc is None or type(doc.get("lines")) not in (list,tuple) or not 1<=len(doc["lines"])<=100:
        raise IncompleteFiscalDataError("Invoice must contain 1 to 100 lines.")
    if type(doc.get("kind")) is not str or doc["kind"] not in ("invoice","credit_note"):
        raise IncompleteFiscalDataError("Invalid fiscal document kind.")
    credit=doc["kind"]=="credit_note"
    _text(doc.get("number"),64)
    _date(doc.get("issueDate"))
    if "dueDate" in doc:_date(doc["dueDate"])
    _text(doc.get("vatExemptionNote"),2000)
    if type(doc.get("currency")) is not str or doc["currency"] not in ("RON","EUR"):
        raise IncompleteFiscalDataError("Invalid fiscal currency.")
    ref=doc.get("reverse")
    if credit or ref is not None:
        ref=own_record(ref)
        if ref is None:
            raise IncompleteFiscalDataError("Credit note must reference the original invoice.")
        _text(ref.get("number"),64)
        _date(ref.get("issueDate"))
        if credit and (ref["number"]==doc["number"] or ref["issueDate"]>doc["issueDate"]):
            raise IncompleteFiscalDataError("Invalid original invoice reference.")
    doc["supplier"]=_party_snapshot(doc.get("supplier"))
    doc["client"]=_party_snapshot(doc.get("client"))
    f=_party(doc["supplier"],"Seller")
    c=_party(doc["client"],"Buyer")
    if not normalize_cui(f[2]):
        raise IncompleteFiscalDataError("Seller requires a valid company tax identifier.")
    lines=[]
    net=Decimal(0)
    for raw in doc["lines"]:
        line=own_record(raw)
        if line is None:
            raise IncompleteFiscalDataError("Invalid fiscal line.")
        _text(line.get("name"),200)
        for field in ("quantity","unitPrice"):
            _number(line.get(field))
        q,p=line["quantity"],line["unitPrice"]
        if q<=0 or (not credit and p<0):
            raise IncompleteFiscalDataError("Invalid fiscal quantity or price.")
        # Use the same decimal operands as the serialized UBL line.
        with localcontext(Context(prec=80,rounding=ROUND_HALF_UP)):
            net+=_line_amount(q,p)
        lines.append(line)
    if net>=Decimal("1e21"):
        raise IncompleteFiscalDataError("Invalid monetary total.")
    doc["lines"]=lines
    root="CreditNote" if credit else "Invoice"
    currency=doc["currency"]
    xml="".join(('<?xml version="1.0" encoding="UTF-8"?>',f'<{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2" {_NS}>',_element("cbc:CustomizationID",_CUSTOMIZATION),_element("cbc:ID",doc["number"]),_element("cbc:IssueDate",doc["issueDate"]),"" if credit else _element("cbc:DueDate",doc.get("dueDate",doc["issueDate"])),_element("cbc:CreditNoteTypeCode" if credit else "cbc:InvoiceTypeCode","381" if credit else "380"),_element("cbc:Note",doc["vatExemptionNote"]),_element("cbc:DocumentCurrencyCode",currency),f'<cac:BillingReference><cac:InvoiceDocumentReference>{_element("cbc:ID",ref["number"])}{_element("cbc:IssueDate",ref["issueDate"])}</cac:InvoiceDocumentReference></cac:BillingReference>' if ref else "",_supplier(doc["supplier"],*f),_client(doc["client"],*c),_tax(net,currency),*(_line(line,i,currency,credit) for i,line in enumerate(doc["lines"])),f"</{root}>"))
    return {"xml":xml,"standard":"CN" if credit else "UBL"}
