"""atomic numbering and authorized refund."""
import unittest
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_numbering import allocate_fiscal_number as allocate
from ing_anaf_sdk.refund_lifecycle import execute_authorized_refund as execute
REQUEST={"refundId":"refund-1","providerOrderId":"bank-1","amountMinor":1000,"currency":"RON","reason":"customer_refund"}
REVIEW={"kind":"manual_review"}
def fixture():
    return {"authorize":AsyncMock(return_value=True),"store":SimpleNamespace(reserve=AsyncMock(return_value={"kind":"reserved"}),mark_executing=AsyncMock(return_value=True),mark_succeeded=AsyncMock(return_value=True),mark_review=AsyncMock()),"transport":SimpleNamespace(refund=AsyncMock(return_value={"confirmedReference":"receipt-1"}))}
class NumberingRefundTests(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_numbering(self):
        store=SimpleNamespace(next=AsyncMock(side_effect=[1,2,999999999]))
        self.assertEqual(await allocate(store," inv ",2026),"INV-2026-000001")
        self.assertEqual(await allocate(store,"inv",2026),"INV-2026-000002")
        self.assertEqual(await allocate(store,"cn",2027),"CN-2027-999999999")
        store.next.assert_awaited_with({"series":"CN","year":2027})
    async def test_invalid_numbering(self):
        store=SimpleNamespace(next=AsyncMock())
        for series,year in (("../",2026),("",2026),("x"*17,2026),("INV",1999),("INV",10000),("INV",2026.5),("INV",True)):
            with self.assertRaises(ValueError):await allocate(store,series,year)
        store.next.assert_not_awaited()
        for value in (0,-1,1.5,True,None,1000000000):
            store.next.return_value=value
            with self.assertRaises(ValueError):await allocate(store,"INV",2026)
    async def test_authorized_persisted_execution(self):
        f=fixture();s=f["store"]
        async def dispatch(i):
            f["authorize"].assert_awaited_once_with(REQUEST);s.reserve.assert_awaited_once_with(REQUEST);s.mark_executing.assert_awaited_once_with("refund-1")
            return {"confirmedReference":"receipt-1"}
        f["transport"].refund.side_effect=dispatch
        self.assertEqual(await execute(REQUEST,**f),{"kind":"succeeded"})
        s.mark_succeeded.assert_awaited_once_with("refund-1","receipt-1")
        s.mark_review.assert_not_awaited()
    async def test_authorization_and_reservation_fences(self):
        for value in (False,"true",1,None):
            f=fixture();f["authorize"].return_value=value
            self.assertEqual(await execute(REQUEST,**f),{"kind":"not_authorized"});f["store"].reserve.assert_not_awaited();f["transport"].refund.assert_not_awaited()
        for raw in (None,{},{"kind":"unknown"},{"kind":"existing"}):
            f=fixture();f["store"].reserve.return_value=raw
            self.assertEqual(await execute(REQUEST,**f),{"kind":"already_recorded"} if raw=={"kind":"existing"} else REVIEW)
            f["store"].mark_executing.assert_not_awaited();f["transport"].refund.assert_not_awaited()
        for ack in (False,"true"):
            f=fixture();f["store"].mark_executing.return_value=ack
            self.assertEqual(await execute(REQUEST,**f),REVIEW);f["transport"].refund.assert_not_awaited()
    async def test_unknown_outcome_and_lost_review(self):
        for lost in (False,True):
            f=fixture();f["transport"].refund.side_effect=TimeoutError()
            if lost:f["store"].mark_review.side_effect=ConnectionError()
            self.assertEqual(await execute(REQUEST,**f),REVIEW)
            f["store"].mark_review.assert_awaited_once_with("refund-1","refund_outcome_unknown")
            f["store"].mark_succeeded.assert_not_awaited();f["transport"].refund.assert_awaited_once()
            f["store"].reserve.return_value={"kind":"existing"}
            self.assertEqual(await execute(REQUEST,**f),{"kind":"already_recorded"});f["transport"].refund.assert_awaited_once()
    async def test_invalid_request_shape_and_fields(self):
        class Hostile(dict):
            def __getitem__(self,k):raise AssertionError("hostile request executed")
        class Coercible:
            def __str__(self):raise AssertionError("coercion")
        f=fixture()
        invalid=[None,123,"refund",[],Hostile(REQUEST),MappingProxyType(REQUEST)]
        invalid.extend({**REQUEST,**p} for p in ({"refundId":""},{"refundId":"x"*129},{"refundId":Coercible()},{"providerOrderId":123},{"providerOrderId":"bad id"},{"amountMinor":0},{"amountMinor":1.5},{"amountMinor":True},{"amountMinor":9007199254740992},{"currency":"USD"},{"reason":123},{"reason":" "},{"reason":"x"*257},{"reason":"line\nfeed"}))
        for raw in invalid:
            with self.assertRaisesRegex(ValueError,"Invalid refund request"):await execute(raw,**f)
        f["authorize"].assert_not_awaited();f["store"].reserve.assert_not_awaited();f["transport"].refund.assert_not_awaited()
    async def test_immutable_request_and_receipt(self):
        f=fixture();raw=dict(REQUEST);receipt={"confirmedReference":"receipt-original"}
        async def authorize(i):raw.update(amountMinor=999,providerOrderId="foreign");return True
        async def reserve(i):raw["refundId"]="foreign-refund";return {"kind":"reserved"}
        async def success(rid,ref):receipt["confirmedReference"]="changed";return True
        f["authorize"].side_effect=authorize;f["store"].reserve.side_effect=reserve;f["store"].mark_succeeded.side_effect=success;f["transport"].refund.return_value=receipt
        self.assertEqual(await execute(raw,**f),{"kind":"succeeded"})
        for port in (f["authorize"],f["store"].reserve,f["transport"].refund):port.assert_awaited_once_with(REQUEST)
        snapshot=f["transport"].refund.call_args.args[0]
        with self.assertRaises(TypeError):snapshot["amountMinor"]=1
        f["store"].mark_succeeded.assert_awaited_once_with("refund-1","receipt-original")
    async def test_invalid_receipts_and_literal_commit(self):
        class Hostile(dict):
            def get(self,*args):raise AssertionError("receipt accessor executed")
        for raw in (None,{},{"confirmedReference":123},{"confirmedReference":""},{"confirmedReference":"invalid reference"},{"confirmedReference":"x"*129},Hostile(confirmedReference="receipt-valid"),MappingProxyType({"confirmedReference":"receipt-valid"})):
            f=fixture();f["transport"].refund.return_value=raw
            self.assertEqual(await execute(REQUEST,**f),REVIEW)
            f["store"].mark_succeeded.assert_not_awaited();f["store"].mark_review.assert_awaited_once_with("refund-1","refund_receipt_uncommitted")
        for ack in (False,"true"):
            f=fixture();f["store"].mark_succeeded.return_value=ack
            self.assertEqual(await execute(REQUEST,**f),REVIEW)
            f["store"].mark_review.assert_awaited_once_with("refund-1","refund_receipt_uncommitted")
    async def test_exact_maximum_and_eur(self):
        f=fixture();raw={**REQUEST,"currency":"EUR","refundId":"r"*128,"providerOrderId":"b"*128,"reason":"x"*256}
        self.assertEqual(await execute(raw,**f),{"kind":"succeeded"});f["transport"].refund.assert_awaited_once_with(raw)
        f["store"].mark_succeeded.assert_awaited_once_with(raw["refundId"],"receipt-1")

    async def test_refund_lost_write_ahead_ack_never_dispatches(self):
        for port in ("reserve","mark_executing"):
            f=fixture()
            getattr(f["store"],port).side_effect=TimeoutError()
            self.assertEqual(await execute(REQUEST,**f),REVIEW)
            f["transport"].refund.assert_not_awaited()
            f["store"].mark_succeeded.assert_not_awaited()
            f["store"].mark_review.assert_not_awaited()
