"""Exact non-VAT document admission and independently inspected XML output."""
import unittest
from xml.etree import ElementTree
from ing_anaf_sdk.cius import IncompleteFiscalDataError
from test_cius import invoice,credit,build,SELLER,BUYER

NS={"cac":"urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2","cbc":"urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"}


class CiusMutationBoundaries(unittest.TestCase):
    def test_document_exact_text_limits(self):
        for field,size in (("number",64),("vatExemptionNote",2000)):
            self.assertIn("x"*size,build(invoice(**{field:"x"*size}))["xml"])
            with self.assertRaisesRegex(IncompleteFiscalDataError,"document text"):
                build(invoice(**{field:"x"*(size+1)}))
        for size in (64,65):
            ref={"number":"x"*size,"issueDate":"2026-08-25"}
            if size==64:
                self.assertIn("x"*size,build(credit(reverse=ref))["xml"])
            else:
                with self.assertRaisesRegex(IncompleteFiscalDataError,"document text"):
                    build(credit(reverse=ref))
        for raw in ("",None,"2026-08-2","20260825","2026-02-30"):
            with self.assertRaises(IncompleteFiscalDataError):
                build(invoice(dueDate=raw))
        self.assertIn("<cbc:DueDate>2026-09-01</cbc:DueDate>",build(invoice(dueDate="2026-09-01"))["xml"])

    def test_party_text_boundaries_and_fallbacks(self):
        for field,size,base in (("name",200,"Synthetic"),("street",255,"Street"),("city",128,"Cluj"),("county",128,"CJ"),("taxId",64,"12345674"),("tradeRegister",64,"J12/1/2026")):
            value=base.ljust(size)
            if field in ("name","street","city","tradeRegister"):
                value=base+"x"*(size-len(base))
            with self.subTest(field=field):
                self.assertIn("<cac:AccountingSupplierParty>",build(invoice(supplier={**SELLER,field:value}))["xml"])
                with self.assertRaisesRegex(IncompleteFiscalDataError,"document text"):
                    build(invoice(supplier={**SELLER,field:value+"x"}))
        for country in ("","ROU"):
            root=ElementTree.fromstring(build(invoice(supplier={**SELLER,"country":country,"tradeRegister":""}))["xml"])
            path="cac:AccountingSupplierParty/cac:Party/"
            self.assertEqual(root.findtext(path+"cac:PostalAddress/cac:Country/cbc:IdentificationCode",namespaces=NS),country or "RO")
            self.assertEqual(root.findtext(path+"cac:PartyLegalEntity/cbc:CompanyID",namespaces=NS),"12345674")
        with self.assertRaisesRegex(IncompleteFiscalDataError,"document text"):
            build(invoice(supplier={**SELLER,"country":"ROXX"}))
        with self.assertRaises(IncompleteFiscalDataError):
            build(invoice(supplier={**SELLER,"tradeRegister":None}))

    def test_line_count_ids_and_zero_tax(self):
        lines=[{"name":"x"*200,"quantity":1,"unitPrice":1} for _ in range(100)]
        root=ElementTree.fromstring(build(invoice(lines=lines))["xml"])
        entries=root.findall("cac:InvoiceLine",NS)
        self.assertEqual([x.findtext("cbc:ID",namespaces=NS) for x in entries],[str(i) for i in range(1,101)])
        self.assertEqual([x.text for x in root.findall(".//cbc:TaxAmount",NS)],["0.00","0.00"])
        self.assertEqual(root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount",namespaces=NS),"100.00")
        with self.assertRaisesRegex(IncompleteFiscalDataError,"1 to 100"):
            build(invoice(lines=lines+[lines[0]]))
        with self.assertRaisesRegex(IncompleteFiscalDataError,"document text"):
            build(invoice(lines=[{**lines[0],"name":"x"*201}]))
        with self.assertRaisesRegex(IncompleteFiscalDataError,"quantity or price"):
            build(invoice(lines=[{**lines[0],"quantity":0}]))

    def test_exact_monetary_ceiling(self):
        for doc in (
            invoice(lines=[{"name":"Synthetic","quantity":1e10,"unitPrice":1e11}]),
            invoice(lines=[{"name":"Synthetic","quantity":1,"unitPrice":5e20}]*2),
            credit(lines=[{"name":"Synthetic","quantity":1,"unitPrice":-1e21}]),
            invoice(lines=[{"name":"Synthetic","quantity":1e21,"unitPrice":0}]),
        ):
            with self.assertRaises(IncompleteFiscalDataError):
                build(doc)
        xml=build(invoice(lines=[{"name":"Synthetic","quantity":1,"unitPrice":5e20}]))["xml"]
        self.assertIn(">500000000000000000000.00</cbc:PayableAmount>",xml)
