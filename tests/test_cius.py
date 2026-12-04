"""synthetic Invoice/CreditNote rendering and identity."""
import unittest
from xml.etree import ElementTree
from ing_anaf_sdk.cius import build_cius_xml as build,validate_fiscal_party as validate,IncompleteFiscalDataError
SELLER={"name":"Example Seller SRL","taxId":"12345674","tradeRegister":"J12/345/2026","street":"Example Street 1","city":"Cluj-Napoca","county":"CJ","country":"RO"}
BUYER={"name":"Example Buyer SRL","taxId":"87654329","street":"Sample Customer Street 2","city":"Sector 1","county":"B","country":"RO"}
PERSON={"name":"Example Individual","taxId":"0"*13,"street":"Nespecificat","city":"Nespecificat","county":"CJ","country":"RO"}
NOTE="TVA neaplicabila, art. 310 Cod fiscal - regim special de scutire."
def invoice(**p):
    return {"kind":"invoice","number":"INV-000001","issueDate":"2026-08-25","supplier":SELLER,"client":BUYER,"lines":[{"name":"Monthly software service","quantity":1,"unitPrice":199.99}],"currency":"RON","vatExemptionNote":NOTE,**p}
def credit(**p):return invoice(**{"kind":"credit_note","number":"INV-000003","reverse":{"number":"INV-000001","issueDate":"2026-08-25"},**p})
def cnp(body):
    n=sum(int(d)*w for d,w in zip(body,(2,7,9,1,4,6,3,5,8,2,7,9)))%11
    return body+str(1 if n==10 else n)
class CiusTests(unittest.TestCase):
    def test_invoice_and_non_vat(self):
        result=build(invoice());xml=result["xml"];self.assertEqual(result["standard"],"UBL")
        self.assertTrue(xml.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertEqual(ElementTree.fromstring(xml).tag,"{urn:oasis:names:specification:ubl:schema:xsd:Invoice-2}Invoice")
        for fragment in ('<cbc:CustomizationID>urn:cen.eu:en16931:2017#compliant#urn:efactura.mfinante.ro:CIUS-RO:1.0.1</cbc:CustomizationID>','<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>','<cbc:DueDate>2026-08-25</cbc:DueDate>','<cbc:TaxExemptionReasonCode>VATEX-EU-O</cbc:TaxExemptionReasonCode>','<cbc:TaxAmount currencyID="RON">0.00</cbc:TaxAmount>',f'<cbc:Note>{NOTE}</cbc:Note>','<cbc:CompanyID>12345674</cbc:CompanyID>','<cac:TaxScheme><cbc:ID>!</cbc:ID></cac:TaxScheme>','<cbc:CityName>SECTOR1</cbc:CityName>','<cbc:CountrySubentity>RO-B</cbc:CountrySubentity>'):
            self.assertIn(fragment,xml)
        lines=xml[xml.index("<cac:ClassifiedTaxCategory>"):]
        self.assertIn("<cbc:ID>O</cbc:ID>",lines);self.assertNotIn("<cbc:Percent>",lines);self.assertNotIn("Sector 1",xml)
    def test_decimal_totals(self):
        xml=build(invoice(lines=[{"name":"Sample digital service","quantity":2,"unitPrice":24.99}]))["xml"]
        for fragment in ('<cbc:PayableAmount currencyID="RON">49.98</cbc:PayableAmount>','<cbc:LineExtensionAmount currencyID="RON">49.98</cbc:LineExtensionAmount>','<cbc:InvoicedQuantity unitCode="C62">2</cbc:InvoicedQuantity>'):
            self.assertIn(fragment,xml)
    def test_credit_note_reference_and_positive_amount(self):
        result=build(credit(lines=[{"name":"Sample digital service","quantity":1,"unitPrice":-24.99}]))
        xml=result["xml"];self.assertEqual(result["standard"],"CN")
        self.assertEqual(ElementTree.fromstring(xml).tag,"{urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2}CreditNote")
        for fragment in ('<cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>','<cac:CreditNoteLine>','<cbc:CreditedQuantity unitCode="C62">1</cbc:CreditedQuantity>','<cac:BillingReference>','<cbc:ID>INV-000001</cbc:ID>','<cbc:PayableAmount currencyID="RON">24.99</cbc:PayableAmount>'):
            self.assertIn(fragment,xml)
        self.assertNotIn("<cbc:InvoiceTypeCode>",xml);self.assertNotIn("-24.99",xml)
        with self.assertRaises(IncompleteFiscalDataError):build(credit(reverse=None))
    def test_escape_and_placeholder(self):
        xml=build(invoice(client={**BUYER,"name":'Example & Co <SRL> "Prim"'}))["xml"]
        self.assertIn("Example &amp; Co &lt;SRL&gt; &quot;Prim&quot;",xml);self.assertNotIn("<SRL>",xml)
        self.assertIn("<cbc:CompanyID>"+("0"*13)+"</cbc:CompanyID>",build(invoice(client=PERSON))["xml"])
    def test_rejected_parties_and_empty_lines(self):
        for p in ({"supplier":{**SELLER,"county":"Wallonia"}},{"client":{**BUYER,"city":"Bucuresti"}},{"supplier":{**SELLER,"taxId":"[CUI missing]"}},{"client":{**BUYER,"taxId":"87654321"}},{"lines":[]}):
            with self.assertRaises(IncompleteFiscalDataError):build(invoice(**p))
        self.assertIsNone(validate(SELLER,"supplier"))
        for p in ({"name":""},{"street":""},{"county":"bad"},{"taxId":"1"}):
            self.assertIsInstance(validate({**SELLER,**p},"supplier"),str)
        self.assertIsInstance(validate({**SELLER,"name":None},"supplier"),str)
    def test_synthetic_personal_identity_and_redacted_error(self):
        person={**BUYER,"name":"Synthetic Test Buyer","street":"Fictional Test Street 12","city":"Cluj-Napoca","county":"CJ"}
        for body in ("190010141001","900010141001"):
            tax=cnp(body);xml=build(invoice(client={**person,"taxId":tax}))["xml"]
            customer=xml[xml.index("<cac:AccountingCustomerParty>"):]
            for fragment in (f"<cbc:CompanyID>{tax}</cbc:CompanyID>","<cbc:RegistrationName>Synthetic Test Buyer</cbc:RegistrationName>","<cbc:StreetName>Fictional Test Street 12</cbc:StreetName>","<cbc:CityName>Cluj-Napoca</cbc:CityName>","<cbc:CountrySubentity>RO-CJ</cbc:CountrySubentity>"):
                self.assertIn(fragment,customer)
            self.assertNotIn("Nespecificat",xml)
            invalid=tax[:-1]+str((int(tax[-1])+1)%10)
            with self.assertRaisesRegex(IncompleteFiscalDataError,"tax identifier") as error:build(invoice(client={**person,"taxId":invalid}))
            self.assertNotIn(invalid,str(error.exception))
        with self.assertRaises(IncompleteFiscalDataError):build(invoice(client={**person,"taxId":"9"*13}))
    def test_nonfinite_python_numeric_hardening(self):
        for quantity,price in ((float("nan"),1),(1,float("inf")),(True,1)):
            with self.assertRaises(IncompleteFiscalDataError):build(invoice(lines=[{"name":"Synthetic","quantity":quantity,"unitPrice":price}]))


    def test_rounded_line_totals_and_invalid_document_fields(self):
        lines=[{"name":"Synthetic service","quantity":1,"unitPrice":0.006} for _ in range(3)]
        xml=build(invoice(lines=lines))["xml"]
        self.assertIn('<cbc:PayableAmount currencyID="RON">0.03</cbc:PayableAmount>',xml)
        for patch in ({"currency":"USD"},{"issueDate":"2026-02-30"},{"number":"INV\ud800"},{"supplier":{**SELLER,"taxId":"0"*13}},{"lines":[{"name":"Synthetic","quantity":-1,"unitPrice":10}]},{"lines":[{"name":"Synthetic","quantity":1,"unitPrice":-10}]}):
            with self.assertRaises(IncompleteFiscalDataError):build(invoice(**patch))

    def test_totals_independent_of_caller_decimal_context(self):
        from decimal import localcontext
        lines=[{"name":"Synthetic service","quantity":1,"unitPrice":123.45},{"name":"Synthetic service","quantity":1,"unitPrice":0.06}]
        expected=build(invoice(lines=lines))
        with localcontext() as ctx:
            ctx.prec=2
            self.assertEqual(build(invoice(lines=lines)),expected)
        self.assertIn('<cbc:PayableAmount currencyID="RON">123.51</cbc:PayableAmount>',expected["xml"])

    def test_fractional_unit_price_and_decimal_quantity(self):
        ns={"cac":"urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2","cbc":"urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"}
        for make,tag,quantity_tag,sign in ((invoice,"InvoiceLine","InvoicedQuantity",1),(credit,"CreditNoteLine","CreditedQuantity",-1)):
            with self.subTest(tag=tag):
                root=ElementTree.fromstring(build(make(lines=[{"name":"Synthetic","quantity":3,"unitPrice":sign*0.006},{"name":"Synthetic","quantity":1,"unitPrice":sign*1.005},{"name":"Synthetic","quantity":0.0000001,"unitPrice":sign*10000000}]))["xml"])
                lines=root.findall("cac:"+tag,ns)
                self.assertEqual([x.findtext("cac:Price/cbc:PriceAmount",namespaces=ns) for x in lines],["0.006","1.005","10000000.00"])
                self.assertEqual([x.findtext("cbc:"+quantity_tag,namespaces=ns) for x in lines],["3","1","0.0000001"])
                self.assertEqual([x.findtext("cbc:LineExtensionAmount",namespaces=ns) for x in lines],["0.02","1.01","1.00"])
                self.assertEqual(root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount",namespaces=ns),"2.03")

    def test_caller_decimal_traps_do_not_change_line_arithmetic(self):
        from decimal import localcontext,Inexact,Rounded,ROUND_DOWN
        doc=invoice(lines=[{"name":"Synthetic","quantity":1,"unitPrice":1.005}])
        expected=build(doc)
        with localcontext() as ctx:
            ctx.prec=2
            ctx.rounding=ROUND_DOWN
            ctx.traps[Inexact]=True
            ctx.traps[Rounded]=True
            self.assertEqual(build(doc),expected)
