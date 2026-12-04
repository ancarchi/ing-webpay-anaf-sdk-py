"""monetary exactness, XML and credit references."""
import re,unittest
from ing_anaf_sdk.vat_ubl import create_invoice_ubl as invoice,create_credit_note_ubl as credit,calculate_fiscal_totals as totals,sha256_fiscal_artifact as sha,sha256_fiscal_artifact_bytes as sha_bytes,FiscalValidationError
from ing_anaf_sdk.fiscal_reversal import build_fiscal_credit_note as reversal
PARTY={"partyType":"company","name":"Example Business","taxId":"EXAMPLE123","address":{"street":"Example Street","number":"1","city":"Cluj","countrySubentity":"RO-CJ","countryCode":"RO"}}
LINE={"id":"1","description":"Service A","quantity":2,"unitCode":"C62","unitNetAmountMinor":1250,"vatRateBasisPoints":2100}
LINE2={**LINE,"id":"2","description":"Service B","quantity":1,"unitNetAmountMinor":1000,"vatRateBasisPoints":1100}
DOC={"invoiceNumber":"INV-TEST-1","issueDate":"2026-11-23","currency":"RON","issuer":PARTY,"customer":{**PARTY,"name":"Sample Buyer"},"lines":[LINE,LINE2]}
REF={"originalInvoiceNumber":"INV-ORIGINAL","originalInvoiceDate":"2026-11-01"}
def reverse(doc=DOC,**patch): return reversal({"creditNoteNumber":"CN-TEST","reversalIssueDate":"2026-11-24","originalInvoice":doc,"reason":"customer_refund",**patch})
class VatUblTests(unittest.TestCase):
    def test_mixed_tax_and_xml(self):
        self.assertEqual(totals(DOC),{"netAmountMinor":3500,"vatAmountMinor":635,"grossAmountMinor":4135})
        xml=invoice({**DOC,"customer":{**PARTY,"name":"A & B"}})
        for token in ("<Invoice ","A &amp; B","<cbc:Percent>21.00</cbc:Percent>","<cbc:Percent>11.00</cbc:Percent>",'currencyID="RON">41.35'): self.assertIn(token,xml)
        self.assertEqual(len(sha(xml)),64);self.assertEqual(sha(xml),sha_bytes(xml.encode()))
    def test_credit(self):
        xml=credit(reverse())
        self.assertIn("<CreditNote ",xml);self.assertIn("INV-TEST-1",xml)
        with self.assertRaisesRegex(FiscalValidationError,"mixed VAT"): reverse(partialAmountMinor=121)
        self.assertEqual(totals(reverse({**DOC,"lines":[LINE]},partialAmountMinor=121))["grossAmountMinor"],121)
        with self.assertRaises(FiscalValidationError): reverse(reversalIssueDate="2026-11-22")
    def test_invalid_document(self):
        issuer_without_id={k:v for k,v in PARTY.items() if k!="taxId"}
        for patch in ({"invoiceNumber":"!"},{"issueDate":"2026-2-01"},{"issueDate":"2026-02-30"},{"issueDate":"2026-99-99"},{"currency":"USD"},{"lines":[]},{"lines":[LINE]*101},{"lines":[{**LINE,"unitNetAmountMinor":0}]},{"issuer":issuer_without_id},{"issuer":{**PARTY,"taxId":"?"}},{"issuer":{**PARTY,"name":" "}},{"issuer":{**PARTY,"address":{**PARTY["address"],"countryCode":"123"}}},{"customer":{**PARTY,"partyType":"individual","taxId":" "}},{"issuer":{**PARTY,"registrationNumber":"x"*65}},{"issuer":{**PARTY,"email":"x"*255}}):
            with self.subTest(patch=str(patch)[:80]),self.assertRaises(FiscalValidationError): invoice({**DOC,**patch})
    def test_invalid_line(self):
        for patch in ({"quantity":float("nan")},{"quantity":float("inf")},{"quantity":0},{"quantity":-1},{"quantity":1000001},{"quantity":1.0001},{"unitCode":"C 62"},{"unitNetAmountMinor":-1},{"unitNetAmountMinor":1.5},{"vatRateBasisPoints":-1},{"vatRateBasisPoints":10001},{"vatRateBasisPoints":1.5},{"unitNetAmountMinor":9007199254740991,"quantity":2},{"id":""},{"description":"x"*201}):
            with self.subTest(patch=patch),self.assertRaises(FiscalValidationError): invoice({**DOC,"lines":[{**LINE,**patch}]})
    def test_zero_vat_escaped_text_and_references(self):
        customer={k:v for k,v in PARTY.items() if k!="taxId"}
        customer.update(partyType="individual",name="A < B > C \"D\" 'E'")
        doc={**DOC,"currency":"EUR","issuer":{**PARTY,"registrationNumber":"J-TEST","email":"issuer@example.test"},"customer":customer,"lines":[{**LINE,"quantity":1.125,"vatRateBasisPoints":0}]}
        xml=invoice(doc)
        for token in ("1.125","Not subject to VAT","&lt;","&gt;","&quot;","&apos;","J-TEST","issuer@example.test"): self.assertIn(token,xml)
        self.assertIn("INV-ORIGINAL",credit({**doc,**REF}))
        for patch in ({"originalInvoiceNumber":""},{"originalInvoiceDate":""},{"originalInvoiceNumber":"!"},{"originalInvoiceDate":"invalid"}):
            with self.assertRaises(FiscalValidationError): credit({**doc,**REF,**patch})
    def test_categories_and_personal_identifier(self):
        xml=invoice({**DOC,"customer":{**PARTY,"partyType":"individual","taxId":"SYNTHETIC-ID"},"lines":[LINE,{**LINE2,"vatRateBasisPoints":0}]})
        def sections(tag): return re.findall(r"<cac:"+tag+r">(.*?)</cac:"+tag+r">",xml,re.S)
        for tag in ("TaxCategory","ClassifiedTaxCategory"):
            standard,zero=sections(tag)
            self.assertIn("<cbc:ID>S</cbc:ID>",standard);self.assertIn("<cbc:Percent>21.00</cbc:Percent>",standard);self.assertNotIn("TaxExemptionReason",standard)
            self.assertIn("<cbc:ID>O</cbc:ID>",zero);self.assertNotIn("<cbc:Percent>",zero);self.assertIn("<cbc:TaxExemptionReason>Not subject to VAT</cbc:TaxExemptionReason>",zero)
        self.assertNotIn("<cac:PartyIdentification>",sections("AccountingSupplierParty")[0])
        self.assertIn("<cac:PartyIdentification><cbc:ID>SYNTHETIC-ID</cbc:ID></cac:PartyIdentification>",sections("AccountingCustomerParty")[0])
    def test_exact_arithmetic(self):
        half={**DOC,"lines":[{**LINE,"quantity":1.005,"unitNetAmountMinor":100,"vatRateBasisPoints":0}]}
        self.assertEqual(totals(half),{"netAmountMinor":101,"vatAmountMinor":0,"grossAmountMinor":101})
        self.assertIn('<cbc:PayableAmount currencyID="RON">1.01</cbc:PayableAmount>',invoice(half))
        large={**DOC,"lines":[{**LINE,"quantity":1,"unitNetAmountMinor":4000000000000069}]}
        self.assertEqual(totals(large),{"netAmountMinor":4000000000000069,"vatAmountMinor":840000000000014,"grossAmountMinor":4840000000000083})
        xml=invoice(large)
        self.assertEqual(xml.count('<cbc:TaxAmount currencyID="RON">8400000000000.14</cbc:TaxAmount>'),2)
        self.assertIn('<cbc:PayableAmount currencyID="RON">48400000000000.83</cbc:PayableAmount>',xml)
        note=reverse(large,partialAmountMinor=4840000000000083)
        self.assertEqual(totals(note)["grossAmountMinor"],4840000000000083)
        self.assertIn("48400000000000.83",credit(note))
    def test_overflow(self):
        line={**LINE,"quantity":1,"unitNetAmountMinor":9007199254740991,"vatRateBasisPoints":0}
        self.assertEqual(totals({"lines":[line]})["grossAmountMinor"],9007199254740991)
        self.assertIn("90071992547409.91",invoice({**DOC,"lines":[line]}))
        for lines in ([line,{**line,"id":"2","unitNetAmountMinor":2}],[{**line,"vatRateBasisPoints":2100}]):
            doc={**DOC,"lines":lines}
            for fn,inp in ((totals,doc),(invoice,doc),(credit,{**doc,**REF})):
                with self.assertRaises(FiscalValidationError): fn(inp)
    def test_standalone_totals(self):
        for patch in ([{"quantity":v} for v in (float("nan"),float("inf"),0,-1,1000001,1.0001)]+[{"unitNetAmountMinor":v} for v in (-1,1.5,9007199254740992)]+[{"vatRateBasisPoints":v} for v in (float("nan"),float("inf"),-1,10001,1.5)]):
            with self.assertRaises(FiscalValidationError): totals({"lines":[{**LINE,**patch}]})
        self.assertEqual(totals({"lines":[{**LINE,"quantity":1000000,"unitNetAmountMinor":1,"vatRateBasisPoints":10000}]}),{"netAmountMinor":1000000,"vatAmountMinor":1000000,"grossAmountMinor":2000000})
        self.assertEqual(totals({"lines":[{**LINE,"quantity":.001,"unitNetAmountMinor":500,"vatRateBasisPoints":0}]}),{"netAmountMinor":1,"vatAmountMinor":0,"grossAmountMinor":1})


    def test_sub_milli_quantity_and_nonliteral_xml_inputs(self):
        class PretendString(str):
            def replace(self,*args):raise AssertionError("unexpected custom XML renderer")
        class PretendRecord(dict):
            def get(self,*args):raise AssertionError("unexpected custom record accessor")
        for q in (1e-15,1e-13,0.00001):
            with self.assertRaises(FiscalValidationError):totals({"lines":[{**LINE,"quantity":q}]})
        for patch in ({"currency":PretendString("RON")},{"issuer":PretendRecord(PARTY)},{"lines":[PretendRecord(LINE)]},{"customer":{**PARTY,"name":PretendString("Buyer")}}):
            with self.assertRaises(FiscalValidationError):invoice({**DOC,**patch})
        for p in ({"reversalIssueDate":"2026-11-31"},{"reason":"unapproved"}):
            with self.assertRaises(FiscalValidationError):reverse(**p)
