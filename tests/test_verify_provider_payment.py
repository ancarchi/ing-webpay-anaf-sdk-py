"""durable binding and independent verification."""
import unittest
from dataclasses import replace
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock,Mock
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
from ing_anaf_sdk.verify_provider_payment import PaymentVerificationDependencies,PaymentRecoveryPorts,create_provider_payment_verifier,reconcile_payment_registration as recover
BINDING={"bindingId":"binding-1","intentId":"intent-1","provider":"ing_webpay","environment":"uat","accountScope":"merchant-main","externalOrderId":"ing-order-1","providerOrderNumber":"IIQ1","amountMinor":12500,"currency":"RON"}
RESPONSE={"ErrorCode":"0","OrderStatus":2,"OrderNumber":"IIQ1","Amount":12500,"depositAmount":12500,"currency":"946","Pan":"****1234","cardholderName":"PRIVATE"}
FETCHED={"status":"received","requestedExternalOrderId":"ing-order-1","response":RESPONSE}
OBS={"provider":"ing_webpay","requestedExternalOrderId":"ing-order-1","providerOrderNumber":"IIQ1","providerStatus":2,"amountMinor":12500,"depositedAmountMinor":12500,"currency":"RON"}
SCOPE={"attemptId":"attempt-1","accountScope":"merchant-main"}
ROW={**SCOPE,"revision":1,"binding":BINDING,"previouslyVerified":False}
UNKNOWN={"status":"outcome_unknown"}
REVIEW={"status":"review_required"}
def dependencies():
    return PaymentVerificationDependencies(SimpleNamespace(read=AsyncMock(return_value={"status":"found","binding":dict(BINDING)})),SimpleNamespace(read=AsyncMock(return_value=dict(FETCHED))),create_ing_webpay_status_matcher(),SimpleNamespace(record=AsyncMock(return_value={"status":"recorded"})))
def fixture():
    return PaymentRecoveryPorts(AsyncMock(return_value=True),AsyncMock(return_value=dict(ROW)),AsyncMock(return_value="bound"),dependencies(),AsyncMock(return_value="recorded"))
async def verify(d,request="binding-1"):return await create_provider_payment_verifier(d).verify(request)
class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_persisted_evidence_and_replay(self):
        for ack in ("recorded","replayed"):
            d=dependencies();d.evidence.record.return_value={"status":ack}
            self.assertEqual(await verify(d),{"status":"verified"})
            d.transport.read.assert_awaited_once_with({k:BINDING[k] for k in ("externalOrderId","environment","accountScope")})
            d.evidence.record.assert_awaited_once_with({**BINDING,"providerStatus":2,"depositedAmountMinor":12500})
    async def test_contradictory_bank_evidence(self):
        d=dependencies()
        for patch in ({"OrderNumber":"OTHER"},{"depositAmount":12499},{"Amount":12499},{"currency":"978"}):
            d.transport.read.return_value={**FETCHED,"response":{**RESPONSE,**patch}}
            self.assertEqual(await verify(d),REVIEW)
        d.transport.read.return_value={**FETCHED,"requestedExternalOrderId":"other"}
        self.assertEqual(await verify(d),REVIEW)
        d.evidence.record.assert_not_awaited()
    async def test_pending_not_paid_and_unknown_commit(self):
        d=dependencies()
        for code,expected in ((1,"pending"),(6,"not_paid")):
            d.transport.read.return_value={**FETCHED,"response":{**RESPONSE,"OrderStatus":code,"depositAmount":0}}
            self.assertEqual(await verify(d),{"status":expected})
        d.evidence.record.assert_not_awaited()
        d.transport.read.return_value=FETCHED;d.evidence.record.return_value=UNKNOWN
        self.assertEqual(await verify(d),UNKNOWN)
        d.evidence.record.side_effect=ConnectionError()
        self.assertEqual(await verify(d),UNKNOWN)
    async def test_missing_and_untrusted_claim(self):
        d=dependencies();d.binding.read.return_value={"status":"missing"}
        self.assertEqual(await verify(d),UNKNOWN);d.transport.read.assert_not_awaited()
        d.binding.read.reset_mock()
        for raw in ("","bad id",{"bindingId":"binding-1","paid":True},None):
            self.assertEqual(await verify(d,raw),{"status":"invalid_request"})
        d.binding.read.assert_not_awaited()
    async def test_eur_and_live_scope(self):
        d=dependencies();row={**BINDING,"currency":"EUR","environment":"live","accountScope":"merchant-secondary"}
        d.binding.read.return_value={"status":"found","binding":row}
        self.assertEqual(await verify(d),REVIEW);d.evidence.record.assert_not_awaited()
        d.transport.read.return_value={**FETCHED,"response":{**RESPONSE,"currency":"978"}}
        self.assertEqual(await verify(d),{"status":"verified"})
        d.evidence.record.assert_awaited_once_with({**row,"providerStatus":2,"depositedAmountMinor":12500})
    async def test_all_invalid_bindings_before_bank_access(self):
        class Hostile(dict):
            def get(self,*args):raise AssertionError("binding accessor executed")
        d=dependencies()
        rows=[None,[],False,123,"binding",Hostile(BINDING),MappingProxyType(BINDING),{**BINDING,1:"extra"}]
        rows.extend({**BINDING,**p} for p in ({"bindingId":"foreign"},{"intentId":""},{"provider":"other"},{"environment":"other"},{"accountScope":"bad scope"},{"externalOrderId":"bad order"},{"providerOrderNumber":12},{"providerOrderNumber":"bad order"},{"amountMinor":0},{"amountMinor":1.5},{"currency":"USD"}))
        for row in rows:
            d.binding.read.return_value={"status":"found","binding":row};self.assertEqual(await verify(d),UNKNOWN)
        d.transport.read.assert_not_awaited();d.evidence.record.assert_not_awaited()
    async def test_inconsistent_matcher(self):
        matcher=SimpleNamespace(match=Mock())
        d=replace(dependencies(),matcher=matcher)
        for p in ({"provider":"other"},{"requestedExternalOrderId":"other"},{"providerOrderNumber":"other"},{"providerStatus":1},{"amountMinor":1},{"depositedAmountMinor":1},{"currency":"EUR"},{"providerStatus":True}):
            matcher.match.return_value={"status":"matched_success","observation":{**OBS,**p}}
            self.assertEqual(await verify(d),REVIEW)
        for status in ("not_paid","pending","outcome_unknown"):
            matcher.match.return_value={"status":status};self.assertEqual(await verify(d),{"status":status})
        d.transport.read.return_value=UNKNOWN;self.assertEqual(await verify(d),UNKNOWN)
        d.transport.read.side_effect=ConnectionError();self.assertEqual(await verify(d),UNKNOWN)
        d.evidence.record.assert_not_awaited()
    async def test_registration_recovery(self):
        f=fixture();self.assertEqual(await recover(SCOPE,f),{"status":"verified"})
        f.record_observation.assert_awaited_once_with({**SCOPE,"expectedRevision":1,"status":"verified","contradiction":False})
        f.verification.transport.read.assert_awaited_once()
    async def test_no_receipt_and_denial(self):
        f=fixture();f.read_attempt.return_value={**ROW,"binding":None}
        self.assertEqual(await recover(SCOPE,f),{"status":"manual_review_required"})
        f.bind_recovered.assert_not_awaited();f.verification.transport.read.assert_not_awaited()
        f=fixture();f.authorize.return_value=False
        self.assertEqual(await recover(SCOPE,f),{"status":"not_authorized"});f.read_attempt.assert_not_awaited()
    async def test_recovered_binding_mismatch_and_unknown_commit(self):
        f=fixture();f.verification.binding.read.return_value={"status":"found","binding":{**BINDING,"amountMinor":1}}
        self.assertEqual(await recover(SCOPE,f),UNKNOWN);f.verification.transport.read.assert_not_awaited()
        f=fixture();f.record_observation.return_value="outcome_unknown"
        self.assertEqual(await recover(SCOPE,f),UNKNOWN)
    async def test_invalid_recovery_scope_and_rows(self):
        f=fixture()
        for p in ({"attemptId":""},{"accountScope":"bad scope"}):
            self.assertEqual(await recover({**SCOPE,**p},f),{"status":"not_authorized"})
        f.authorize.assert_not_awaited()
        for row in [None,*({**ROW,**p} for p in ({"attemptId":"other"},{"accountScope":"other"},{"revision":0},{"revision":1.5},{"previouslyVerified":"true"},{"binding":{**BINDING,"bindingId":""}},{"binding":{**BINDING,"accountScope":"other"}}))]:
            f.read_attempt.return_value=row;self.assertEqual(await recover(SCOPE,f),UNKNOWN)
        f.read_attempt.return_value=ROW;f.bind_recovered.return_value="outcome_unknown"
        self.assertEqual(await recover(SCOPE,f),UNKNOWN)
        f.read_attempt.side_effect=ConnectionError();self.assertEqual(await recover(SCOPE,f),UNKNOWN)
        f.verification.transport.read.assert_not_awaited();f.record_observation.assert_not_awaited()
    async def test_preserve_verified_evidence(self):
        for status in ("pending","not_paid","mismatch","outcome_unknown"):
            f=fixture();f.read_attempt.return_value={**ROW,"revision":2,"previouslyVerified":True}
            f=replace(f,verification=replace(f.verification,matcher=SimpleNamespace(match=Mock(return_value={"status":status}))))
            contradiction=status!="outcome_unknown";expected="review_required" if contradiction else status
            self.assertEqual(await recover(SCOPE,f),{"status":expected})
            f.record_observation.assert_awaited_once_with({**SCOPE,"expectedRevision":2,"status":expected,"contradiction":contradiction})
        f=fixture();f.read_attempt.return_value={**ROW,"binding":None,"revision":2,"previouslyVerified":True};f.record_observation.return_value="replayed"
        self.assertEqual(await recover(SCOPE,f),REVIEW)
        f.record_observation.assert_awaited_once_with({**SCOPE,"expectedRevision":2,"status":"review_required","contradiction":True})
        f.verification.transport.read.assert_not_awaited()


class LiteralEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_nonliteral_binding_and_commit_are_never_verified(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe comparison")
            def __ne__(self,other):raise AssertionError("unsafe comparison")
        for field in ("bindingId","environment","provider","currency"):
            d=dependencies()
            d.binding.read.return_value={"status":"found","binding":{**BINDING,field:Fake()}}
            self.assertEqual(await verify(d),UNKNOWN)
            d.transport.read.assert_not_awaited()
        d=dependencies();d.evidence.record.return_value={"status":Fake()}
        self.assertEqual(await verify(d),UNKNOWN)
        d=dependencies();d.transport.read.return_value={**FETCHED,"requestedExternalOrderId":Fake()}
        self.assertEqual(await verify(d),REVIEW)
        d.evidence.record.assert_not_awaited()

    async def test_nonliteral_recovery_acknowledgement(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe comparison")
        f=fixture();f.bind_recovered.return_value=Fake()
        self.assertEqual(await recover(SCOPE,f),UNKNOWN)
        f.verification.transport.read.assert_not_awaited()
        f.record_observation.assert_not_awaited()
