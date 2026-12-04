"""acceptance is not settlement."""
import hashlib,json,unittest
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock
from ing_anaf_sdk.refund_settlement import dispatch_refund as dispatch,reconcile_refund_settlement as reconcile,reconcile_unknown_refund_settlement as recover
REQUEST={"refundId":"refund-1","providerOrderId":"order-1","accountScope":"merchant-1","environment":"uat","amountMinor":1000,"currency":"RON","reason":"Customer refund"}
SCOPE={k:REQUEST[k] for k in ("refundId","accountScope")}
EVIDENCE={**{k:v for k,v in REQUEST.items() if k!="reason"},"status":"settled","providerReference":"ref-1","settlementReference":"settled-1","settledAt":"2026-11-24T10:00:00.000Z"}
ACCEPTED={**REQUEST,"providerReference":"ref-1","revision":1}
UNKNOWN={**REQUEST,"state":"outcome_unknown","dispatchAttemptId":"attempt-1","providerReference":None,"revision":2}
RECOVERED={**EVIDENCE,"dispatchAttemptId":"attempt-1","sourceVersion":"source-1"}
def fixture():
    reserved=False;accepted=None
    async def reserve(i):
        nonlocal reserved
        if reserved:return "existing"
        reserved=True;return "reserved"
    async def accept(i,ref):
        nonlocal accepted
        accepted={**i,"providerReference":ref,"revision":1};return True
    async def read(*args):return accepted
    return SimpleNamespace(authorize=AsyncMock(return_value=True),store=SimpleNamespace(reserve=AsyncMock(side_effect=reserve),mark_executing=AsyncMock(return_value=True),record_accepted=AsyncMock(side_effect=accept),mark_unknown=AsyncMock(),read_accepted=AsyncMock(side_effect=read),record_settlement=AsyncMock(return_value=True)),transport=SimpleNamespace(submit=AsyncMock(return_value={"status":"accepted","providerReference":"ref-1"})),source=SimpleNamespace(lookup=AsyncMock(return_value=dict(EVIDENCE))))
def recovery():
    return SimpleNamespace(authorize=AsyncMock(return_value=True),store=SimpleNamespace(read_unknown_dispatch=AsyncMock(return_value=dict(UNKNOWN)),record_unknown_settlement=AsyncMock(return_value=True)),source=SimpleNamespace(lookup=AsyncMock(return_value=dict(RECOVERED))))
async def send(f,i=REQUEST):return await dispatch(i,authorize=f.authorize,store=f.store,transport=f.transport)
async def check(f,i=SCOPE):return await reconcile(i,authorize=f.authorize,store=f.store,source=f.source)
async def lost(f,i=SCOPE):return await recover(i,authorize=f.authorize,store=f.store,source=f.source)
def digest(tag,e,fields):return hashlib.sha256(json.dumps([tag,*[e[k] for k in fields]],separators=(",",":")).encode()).hexdigest()
class SettlementTests(unittest.IsolatedAsyncioTestCase):
    async def test_accept_once_then_independent_settlement(self):
        f=fixture()
        self.assertEqual(await send(f),"accepted")
        self.assertEqual(await send(f),"existing")
        f.transport.submit.assert_awaited_once();f.store.record_settlement.assert_not_awaited()
        self.assertEqual(await check(f),"settled")
        fields=("refundId","providerOrderId","accountScope","environment","amountMinor","currency","providerReference","settlementReference","settledAt")
        f.store.record_settlement.assert_awaited_once_with(ACCEPTED,EVIDENCE,digest("refund-settlement:v1",EVIDENCE,fields))
    async def test_unknown_dispatch_not_repeated(self):
        f=fixture();f.transport.submit.side_effect=TimeoutError()
        self.assertEqual(await send(f),"manual_review");self.assertEqual(await send(f),"existing")
        f.transport.submit.assert_awaited_once();f.store.mark_unknown.assert_awaited_once()
    async def test_unauthorized_and_pending(self):
        f=fixture();f.authorize.return_value=False
        self.assertEqual(await send(f),"not_authorized");self.assertEqual(await check(f),"not_authorized")
        f.store.reserve.assert_not_awaited();f.store.read_accepted.assert_not_awaited();f.transport.submit.assert_not_awaited();f.source.lookup.assert_not_awaited()
        f=fixture();await send(f);f.source.lookup.return_value={"status":"pending"}
        self.assertEqual(await check(f),"pending");f.store.record_settlement.assert_not_awaited()
    async def test_invalid_requests(self):
        f=fixture()
        for p in ({"refundId":""},{"providerOrderId":" "},{"accountScope":""},{"environment":"invalid"},{"currency":"USD"},{"amountMinor":0},{"amountMinor":1.5},{"reason":" "},{"reason":"x"*257},{"reason":"x\n"}):
            with self.assertRaises(ValueError):await send(f,{**REQUEST,**p})
        for p in ({"refundId":""},{"accountScope":""},{"refundId":None},{"accountScope":None},{"refundId":123},{"accountScope":"bad scope"}):
            with self.assertRaisesRegex(ValueError,"Invalid refund lookup"):await check(f,{**SCOPE,**p})
        f.authorize.assert_not_awaited();f.transport.submit.assert_not_awaited();f.store.read_accepted.assert_not_awaited()
    async def test_dispatch_barriers(self):
        for port,value in (("reserve","conflict"),("mark_executing",False),("mark_executing","true")):
            f=fixture();m=getattr(f.store,port);m.side_effect=None;m.return_value=value
            self.assertEqual(await send(f),"manual_review");f.transport.submit.assert_not_awaited()
        f=fixture();f.store.record_accepted.side_effect=None;f.store.record_accepted.return_value=False;f.store.mark_unknown.side_effect=ConnectionError()
        self.assertEqual(await send(f),"manual_review");self.assertEqual(await send(f),"existing");f.transport.submit.assert_awaited_once()
        for reply in (None,{"status":"pending","providerReference":"ref-1"},{"status":"accepted","providerReference":""}):
            f=fixture();f.transport.submit.return_value=reply
            self.assertEqual(await send(f),"manual_review");f.store.record_accepted.assert_not_awaited();f.store.mark_unknown.assert_awaited_once_with(REQUEST)
    async def test_conflicting_settlement_facts(self):
        f=fixture();await send(f)
        for p in ({"amountMinor":999},{"currency":"EUR"},{"accountScope":"other"},{"environment":"live"},{"providerOrderId":"other"},{"providerReference":"other"},{"refundId":"other"},{"settlementReference":""},{"settledAt":"bad"},{"settledAt":"2026-99-99T00:00:00.000Z"},{"settledAt":"2026-02-30T00:00:00.000Z"},{"settledAt":123},{"settledAt":"2026-11-24T10:00:00Z"},{"settlementReference":123}):
            f.source.lookup.return_value={**EVIDENCE,**p}
            self.assertEqual(await check(f),"manual_review")
        for raw in (None,{"status":"unavailable"}):
            f.source.lookup.return_value=raw;self.assertEqual(await check(f),"manual_review")
        f.source.lookup.side_effect=ConnectionError()
        self.assertEqual(await check(f),"manual_review");f.store.record_settlement.assert_not_awaited()
    async def test_bad_accepted_record_and_literal_commit(self):
        f=fixture();self.assertEqual(await check(f),"manual_review")
        f.store.read_accepted.side_effect=None
        for p in ({"refundId":"other"},{"accountScope":"other"},{"providerReference":""},{"revision":0},{"revision":1.5},{"reason":""},{"amountMinor":0},{"environment":"invalid"},{"currency":"USD"},{"providerOrderId":""},{"revision":-1},{"revision":"1"},{"revision":9007199254740992},{"reason":123},{"amountMinor":1.5},{"providerReference":123}):
            f.store.read_accepted.return_value={**ACCEPTED,**p}
            self.assertEqual(await check(f),"manual_review")
        f.source.lookup.assert_not_awaited();f.store.record_settlement.assert_not_awaited()
        f.store.read_accepted.return_value=ACCEPTED
        for value in (False,"true"):
            f.store.record_settlement.return_value=value;self.assertEqual(await check(f),"manual_review")
    async def test_recover_exact_digest(self):
        f=recovery();self.assertEqual(await lost(f),"settled")
        fields=("refundId","providerOrderId","accountScope","environment","amountMinor","currency","dispatchAttemptId","providerReference","settlementReference","sourceVersion","settledAt")
        f.source.lookup.assert_awaited_once_with(UNKNOWN)
        f.store.record_unknown_settlement.assert_awaited_once_with(UNKNOWN,RECOVERED,digest("unknown-refund-settlement:v1",RECOVERED,fields))
    async def test_recovery_scope_before_authority(self):
        f=recovery()
        class NonPlain(dict):
            def __getitem__(self,k):raise AssertionError("Executable scope accessed")
        for raw in (None,[],False,1,"scope",MappingProxyType(SCOPE),NonPlain(SCOPE),{**SCOPE,"extra":True},{**SCOPE,"refundId":""},{**SCOPE,"accountScope":""}):
            self.assertEqual(await lost(f,raw),"manual_review")
        f.authorize.assert_not_awaited()
    async def test_recovery_bad_original(self):
        f=recovery()
        for p in (None,{"state":"reserved"},{"refundId":"other"},{"accountScope":"other"},{"amountMinor":0},{"dispatchAttemptId":""},{"providerReference":""},{"revision":0},{"revision":1.5},{"providerOrderId":""},{"reason":123}):
            f.store.read_unknown_dispatch.return_value=None if p is None else {**UNKNOWN,**p}
            self.assertEqual(await lost(f),"manual_review")
        f.source.lookup.assert_not_awaited()
    async def test_recovery_bad_evidence(self):
        f=recovery();f.store.read_unknown_dispatch.return_value={**UNKNOWN,"providerReference":"ref-1"}
        for p in ({"dispatchAttemptId":"other"},{"amountMinor":999},{"accountScope":"foreign"},{"environment":"live"},{"currency":"EUR"},{"providerOrderId":"foreign"},{"refundId":"other"},{"sourceVersion":""},{"settledAt":"invalid"},{"status":"unavailable"},{"providerReference":""},{"providerReference":"other"},{"settlementReference":""},{"settledAt":123},{"settledAt":"2026-11-24T10:00:00Z"},{"settledAt":"2026-99-99T10:00:00.000Z"},{"settledAt":"2026-02-30T10:00:00.000Z"},{"extra":True}):
            f.source.lookup.return_value={**RECOVERED,**p};self.assertEqual(await lost(f),"manual_review")
        class NonPlain(dict):
            def __getitem__(self,k):raise AssertionError("Executable evidence accessed")
        f.source.lookup.return_value=NonPlain(RECOVERED)
        self.assertEqual(await lost(f),"manual_review");f.store.record_unknown_settlement.assert_not_awaited()
    async def test_recovery_denied_pending_and_uncommitted(self):
        f=recovery();f.authorize.return_value=False
        self.assertEqual(await lost(f),"not_authorized");f.store.read_unknown_dispatch.assert_not_awaited()
        f.authorize.return_value=True;f.source.lookup.return_value={"status":"pending"}
        self.assertEqual(await lost(f),"pending");f.store.record_unknown_settlement.assert_not_awaited()
        f.source.lookup.return_value=RECOVERED;f.store.record_unknown_settlement.return_value=False
        self.assertEqual(await lost(f),"manual_review")


    async def test_nonliteral_identity_and_acknowledgements(self):
        class Hostile:
            def __eq__(self,other):raise AssertionError("untrusted equality")
            def __ne__(self,other):raise AssertionError("untrusted equality")
        for field in ("currency","environment","reason"):
            f=fixture()
            with self.assertRaises(ValueError):await send(f,{**REQUEST,field:Hostile()})
            f.authorize.assert_not_awaited()
        f=fixture();f.store.reserve.side_effect=None;f.store.reserve.return_value=Hostile()
        self.assertEqual(await send(f),"manual_review");f.transport.submit.assert_not_awaited()
        f=fixture();await send(f)
        for field in ("status","accountScope","currency","providerReference","settlementReference"):
            f.source.lookup.return_value={**EVIDENCE,field:Hostile()}
            self.assertEqual(await check(f),"manual_review")
        f.store.record_settlement.assert_not_awaited()
        f=recovery();f.source.lookup.return_value={**RECOVERED,"dispatchAttemptId":Hostile()}
        self.assertEqual(await lost(f),"manual_review")
        f.store.record_unknown_settlement.assert_not_awaited()

    async def test_lost_reservation_or_execution_ack_never_dispatches(self):
        for port in ("reserve","mark_executing"):
            f=fixture()
            getattr(f.store,port).side_effect=TimeoutError()
            self.assertEqual(await send(f),"manual_review")
            f.transport.submit.assert_not_awaited()
            f.store.record_accepted.assert_not_awaited()
            f.store.mark_unknown.assert_not_awaited()

    async def test_accepted_settlement_rejects_extra_evidence_fields(self):
        f=fixture()
        await send(f)
        for raw in ({**EVIDENCE,"unexpected":"synthetic"},{**EVIDENCE,"status":"pending"},{"status":"pending","extra":True}):
            f.source.lookup.return_value=raw
            self.assertEqual(await check(f),"manual_review")
        f.store.record_settlement.assert_not_awaited()
