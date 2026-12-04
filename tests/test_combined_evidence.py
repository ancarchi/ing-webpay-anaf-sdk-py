"""verified economics and capture write-ahead."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.combined_evidence import verify_combined_ing_payment as verify,ensure_authorized_capture as capture,CapturePorts
EXPECTED={"externalOrderId":"bank-123","orderNumber":"ORDER-123","amountMinor":1500,"currency":"EUR","bindingId":"binding-123"}
EXT={"orderStatus":2,"orderNumber":"ORDER-123","amountMinor":1500,"currency":"EUR","bindingId":"binding-123"}
BASIC={"ErrorCode":"0","OrderStatus":2,"OrderNumber":"ORDER-123","Amount":1500,"depositAmount":1500,"currency":978}
ORDER={**EXPECTED,"accountScope":"merchant-1"}
AUTHORIZED={**EXT,"orderStatus":1,"depositAmountMinor":0}
PAID={**EXT,"depositAmountMinor":1500}
REVIEW={"kind":"manual_review"}
def combined(**patch):return verify({"expected":EXPECTED,"extended":EXT,"basic":BASIC,**patch})
def fixture():
    started=False
    async def begin(i):
        nonlocal started
        if started:return "existing"
        started=True;return "started"
    return CapturePorts(AsyncMock(return_value=True),SimpleNamespace(begin=AsyncMock(side_effect=begin),record_verified=AsyncMock(return_value=True),mark_unknown=AsyncMock()),SimpleNamespace(status=AsyncMock(return_value=dict(AUTHORIZED)),capture=AsyncMock()))
class CombinedTests(unittest.IsolatedAsyncioTestCase):
    def test_verified_paths(self):
        self.assertEqual(combined(),{"kind":"verified","captureEvidence":"basic"})
        self.assertEqual(verify({"expected":EXPECTED,"extended":EXT}),{"kind":"review_required","reason":"deposit_unverified"})
        self.assertEqual(verify({"expected":EXPECTED,"extended":PAID}),{"kind":"verified","captureEvidence":"extended"})
        self.assertEqual(combined(extended=PAID),{"kind":"verified","captureEvidence":"extended"})
    def test_conflicting_evidence(self):
        for amount in (0,1499,1501,None):
            self.assertEqual(combined(extended={**EXT,"depositAmountMinor":amount}),{"kind":"review_required","reason":"deposit_unverified"})
        self.assertEqual(combined(basic={**BASIC,"OrderNumber":"OTHER"}),{"kind":"review_required","reason":"basic_order_mismatch"})
        for p in ({"currency":946},{"depositAmount":1}):
            self.assertEqual(combined(extended=PAID,basic={**BASIC,**p})["kind"],"review_required")
        for p in ({"orderStatus":1},{"orderNumber":"foreign"},{"amountMinor":0},{"currency":"RON"},{"bindingId":"foreign"}):
            self.assertEqual(combined(extended={**EXT,**p})["kind"],"review_required")
    def test_reason_matrix(self):
        cases=[({"expected":None},"invalid_evidence"),({"extended":None},"invalid_evidence"),({"expected":{**EXPECTED,"currency":"USD"}},"invalid_evidence"),({"expected":{**EXPECTED,"externalOrderId":""}},"invalid_external_order"),({"expected":{**EXPECTED,"externalOrderId":"bad id"}},"invalid_external_order")]
        for field,value,reason in (("orderNumber","","order_mismatch"),("amountMinor",0,"amount_mismatch"),("amountMinor",1.5,"amount_mismatch"),("bindingId","bad id","invalid_evidence")):
            cases.append(({"expected":{**EXPECTED,field:value},"extended":{**EXT,field:value}},reason))
        cases.extend([({"expected":{**EXPECTED,"clientId":"client"},"extended":{**EXT,"clientId":"other"}},"client_mismatch"),({"expected":{**EXPECTED,"recurrenceId":"rec"},"extended":{**EXT,"recurrenceId":"other"}},"recurrence_mismatch")])
        for p,reason in cases:
            self.assertEqual(combined(**p),{"kind":"review_required","reason":reason})
        self.assertEqual(combined(expected={**EXPECTED,"bindingId":""})["kind"],"review_required")
    async def test_write_ahead_capture(self):
        f=fixture();f.transport.status.side_effect=[AUTHORIZED,PAID]
        async def dispatch(i):
            f.store.begin.assert_awaited_once()
            self.assertEqual(i,{"orderId":"bank-123","amountMinor":1500})
        f.transport.capture.side_effect=dispatch
        self.assertEqual(await capture(ORDER,f),{"kind":"verified"})
        f.store.record_verified.assert_awaited_once_with(ORDER,PAID)
    async def test_already_paid_no_capture(self):
        f=fixture();f.transport.status.return_value=PAID
        self.assertEqual(await capture(ORDER,f),{"kind":"verified"})
        f.store.begin.assert_not_awaited();f.transport.capture.assert_not_awaited()
    async def test_bad_prior_evidence(self):
        for p in ({"orderNumber":"foreign"},{"amountMinor":1},{"bindingId":"foreign"},{"depositAmountMinor":1},{"depositAmountMinor":None},{"orderStatus":0}):
            f=fixture();f.transport.status.return_value={**AUTHORIZED,**p}
            self.assertEqual(await capture(ORDER,f),REVIEW)
            f.store.begin.assert_not_awaited();f.transport.capture.assert_not_awaited();f.store.record_verified.assert_not_awaited()
    async def test_lost_receipt_recovery(self):
        f=fixture();f.transport.capture.side_effect=TimeoutError()
        self.assertEqual(await capture(ORDER,f),REVIEW)
        self.assertEqual(await capture(ORDER,f),REVIEW)
        f.transport.capture.assert_awaited_once();f.store.mark_unknown.assert_awaited_once()
        f.transport.status.return_value=PAID
        self.assertEqual(await capture(ORDER,f),{"kind":"verified"})
        f.transport.capture.assert_awaited_once()
    async def test_authority_and_persistence(self):
        f=fixture();f.authorize.return_value=False
        self.assertEqual(await capture(ORDER,f),{"kind":"not_authorized"});f.transport.status.assert_not_awaited()
        f=fixture();f.store.record_verified.return_value=False;f.transport.status.side_effect=[AUTHORIZED,PAID]
        self.assertEqual(await capture(ORDER,f),REVIEW);f.store.mark_unknown.assert_awaited_once()
        f=fixture();f.transport.status.side_effect=[AUTHORIZED,{**PAID,"depositAmountMinor":100}]
        self.assertEqual(await capture(ORDER,f),REVIEW);f.store.record_verified.assert_not_awaited()
    async def test_invalid_identity_before_io(self):
        f=fixture()
        for p in ({"accountScope":""},{"accountScope":None},{"externalOrderId":"bad id"},{"externalOrderId":123},{"externalOrderId":""},{"externalOrderId":"x"*65},{"orderNumber":""},{"orderNumber":123},{"orderNumber":"bad id"},{"amountMinor":0},{"amountMinor":1.5},{"amountMinor":-1},{"amountMinor":float("nan")},{"currency":"USD"},{"bindingId":"bad binding"}):
            self.assertEqual(await capture({**ORDER,**p},f),REVIEW)
        f.authorize.assert_not_awaited();f.transport.status.assert_not_awaited();f.store.begin.assert_not_awaited()
    async def test_absent_prior_deposit_allowed(self):
        f=fixture();f.transport.status.side_effect=[{**EXT,"orderStatus":1},PAID]
        self.assertEqual(await capture(ORDER,f),{"kind":"verified"})
        f.transport.capture.assert_awaited_once_with({"orderId":"bank-123","amountMinor":1500})

    async def test_nonliteral_begin_cannot_dispatch(self):
        class Pretend:
            def __eq__(self,other):return True
            def __ne__(self,other):return False
        for ack in (Pretend(),True,1):
            f=fixture();f.store.begin.side_effect=None;f.store.begin.return_value=ack
            self.assertEqual(await capture(ORDER,f),REVIEW)
            f.transport.capture.assert_not_awaited()
            f.store.mark_unknown.assert_not_awaited()
