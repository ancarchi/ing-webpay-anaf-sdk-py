"""cumulative credit capacity and exact replay."""
import unittest,hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_reversal import reserve_fiscal_credit_note as reserve
from ing_anaf_sdk.vat_ubl import FiscalValidationError
PARTY={"partyType":"company","name":"Synthetic issuer","taxId":"12345674","address":{"street":"Example","number":"1","city":"Cluj","countrySubentity":"RO-CJ","countryCode":"RO"}}
LINE={"id":"1","description":"Service","quantity":1,"unitCode":"C62","unitNetAmountMinor":1000,"vatRateBasisPoints":0}
INVOICE={"invoiceNumber":"INV-CREDIT","issueDate":"2026-11-23","currency":"RON","issuer":PARTY,"customer":{**PARTY,"name":"Synthetic buyer"},"lines":[LINE]}
INPUT={"accountScope":"tenant-1","originalDocumentId":"invoice-1","originalInvoice":INVOICE,"creditNoteNumber":"CN-1","reversalIssueDate":"2026-11-24","reason":"billing_error","partialAmountMinor":600}
def fixture():
    rows={}
    async def save(v):
        key=v["creditNoteNumber"]
        if key in rows:return {"kind":"existing","identity":rows[key]} if rows[key]==v else {"kind":"conflict"}
        if sum(r["creditGrossMinor"] for r in rows.values())+v["creditGrossMinor"]>v["originalGrossMinor"]:return {"kind":"limit_exceeded"}
        rows[key]=dict(v);return {"kind":"reserved","identity":dict(v)}
    return SimpleNamespace(rows=rows,store=SimpleNamespace(reserve=AsyncMock(side_effect=save)),authorize=AsyncMock(return_value=True))
async def run(f,**patch):return await reserve({**INPUT,**patch},authorize=f.authorize,store=f.store)
class CreditReservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_once_and_cumulative_limit(self):
        f=fixture();a=await run(f);self.assertEqual(a["kind"],"reserved")
        self.assertEqual(a["identity"]["creditGrossMinor"],600);self.assertEqual(a["identity"]["creditXmlSha256"],hashlib.sha256(a["xml"].encode()).hexdigest())
        self.assertEqual((await run(f))["kind"],"existing")
        self.assertEqual(await run(f,creditNoteNumber="CN-2"),{"kind":"limit_exceeded"})
        self.assertEqual((await run(f,creditNoteNumber="CN-3",partialAmountMinor=400))["kind"],"reserved");self.assertEqual(len(f.rows),2)
    async def test_changed_facts_conflict(self):
        f=fixture();await run(f);self.assertEqual(await run(f,partialAmountMinor=500),{"kind":"conflict"})
    async def test_literal_authorization(self):
        for ack in (False,"true"):
            f=fixture();f.authorize.return_value=ack
            self.assertEqual(await run(f),{"kind":"not_authorized"});f.store.reserve.assert_not_awaited()
    async def test_lost_acknowledgement_exact_replay(self):
        f=fixture();original=f.store.reserve.side_effect
        async def lost(v):await original(v);raise ConnectionError()
        f.store.reserve.side_effect=lost
        self.assertEqual(await run(f),{"kind":"manual_review"})
        f.store.reserve.side_effect=original;self.assertEqual((await run(f))["kind"],"existing")
        self.assertEqual(len(f.rows),1)
    async def test_invalid_before_authorization(self):
        f=fixture()
        for p in ({"accountScope":""},{"partialAmountMinor":1001},{"creditNoteNumber":""},{"creditNoteNumber":" "},{"creditNoteNumber":"\t"},{"creditNoteNumber":INVOICE["invoiceNumber"]},{"reversalIssueDate":"invalid"},{"partialAmountMinor":0},{"partialAmountMinor":-1},{"partialAmountMinor":1.5},{"partialAmountMinor":9007199254740992},{"originalDocumentId":""},{"originalInvoice":{**INVOICE,"issuer":{**PARTY,"partyType":"individual"}}},{"originalInvoice":{**INVOICE,"issuer":{**PARTY,"taxId":"invalid"}}},{"originalInvoice":{**INVOICE,"lines":[{**LINE,"vatRateBasisPoints":2100}]},"partialAmountMinor":3}):
            with self.assertRaises(FiscalValidationError):await run(f,**p)
        f.authorize.assert_not_awaited();f.store.reserve.assert_not_awaited()
    async def test_exact_durable_receipt(self):
        for raw in (None,{},{"kind":"reserved"},{"kind":"existing","identity":None}):
            f=fixture();f.store.reserve.side_effect=None;f.store.reserve.return_value=raw
            self.assertEqual(await run(f),{"kind":"manual_review"});f.store.reserve.assert_awaited_once()
        for kind,p in (("reserved",{"creditGrossMinor":1}),("reserved",{"originalDocumentId":"other"}),("reserved",{"creditXmlSha256":"bad"}),("unexpected",{})):
            f=fixture()
            async def invalid(v):return {"kind":kind,"identity":{**v,**p}}
            f.store.reserve.side_effect=invalid
            self.assertEqual(await run(f),{"kind":"manual_review"})


    async def test_nonliteral_reservation_kind_and_extra_receipt_field(self):
        class Fake:
            def __eq__(self,other):return True
        for kind in (Fake(),"reserved"):
            f=fixture()
            async def receipt(v):return {"kind":kind,"identity":{**v,"uncommitted":"extra"}}
            f.store.reserve.side_effect=receipt
            self.assertEqual(await run(f),{"kind":"manual_review"})
