"""checkout identity, write-ahead and provider isolation."""
import unittest
from datetime import datetime,timezone,timedelta
from dataclasses import replace
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock,Mock
from ing_anaf_sdk.payment_initiation import PaymentInitiationDependencies,initiate_payment_session as initiate,create_ing_provider_session_control as ing_control
NOW=datetime(2026,1,1,0,5,tzinfo=timezone.utc)
URL="https://securepay-uat.ing.ro/pay"
ROW={"liveKey":"order-1","amountMinor":1000,"currency":"RON","attemptId":"attempt-1","orderId":"order-1","status":"awaiting_payment","provider":"ing","attemptRef":"stable-ref","providerOrderId":None,"checkoutUrl":None,"createdAt":NOW-timedelta(minutes=5)}
REVIEW={"kind":"manual_review"}
BLOCK={"kind":"provider_switch_blocked","currentProvider":"ing"}
def fixture():
    cell={"session":None}
    async def reserve(i):
        if cell["session"] is not None:return {"kind":"existing","session":dict(cell["session"])}
        cell["session"]={**ROW,"attemptRef":i["attemptRef"]};return {"kind":"reserved","session":dict(cell["session"])}
    async def complete(i):
        if cell["session"] is None:return False
        cell["session"].update(providerOrderId=i["providerOrderId"],checkoutUrl=i["checkoutUrl"]);return True
    async def close(i):cell["session"]=None;return True
    async def review(i):
        if cell["session"]:cell["session"]["status"]="manual_review"
    s=SimpleNamespace(reserve=AsyncMock(side_effect=reserve),complete=AsyncMock(side_effect=complete),close=AsyncMock(side_effect=close),mark_manual_review=AsyncMock(side_effect=review))
    d=PaymentInitiationDependencies(s,{"ing":ing_control(AsyncMock(return_value={"orderStatus":0}))},lambda u:u.startswith("https://securepay-uat.ing.ro/"),lambda:NOW,lambda:"stable-ref")
    i={**{k:ROW[k] for k in ("orderId","liveKey","provider","amountMinor","currency")},"createSession":AsyncMock(return_value={"id":"bank-order-1","url":URL})}
    return SimpleNamespace(store=s,deps=d,input=i,cell=cell)
def set_session(f,**p):f.cell["session"]={**ROW,**p}
async def run(f,**p):return await initiate(replace(f.deps,**p),f.input)
def control(state="payable",cancel=None,replay=False,provider="ing"):
    c={"replayableCreate":replay,"readState":AsyncMock(return_value=state)}
    if cancel is not None:c["cancel"]=cancel
    return {provider:c}
class PaymentInitiationTests(unittest.IsolatedAsyncioTestCase):
    async def test_write_ahead_and_reuse(self):
        f=fixture()
        async def create(i):
            f.store.reserve.assert_awaited_once()
            self.assertEqual(i,{"attemptRef":"stable-ref"})
            return {"id":"bank-order-1","url":URL}
        f.input["createSession"].side_effect=create
        self.assertEqual(await run(f),{"kind":"session","reused":False,"provider":"ing","sessionId":"bank-order-1","checkoutUrl":URL})
        f.store.complete.assert_awaited_once()
        self.assertTrue((await run(f))["reused"]);f.input["createSession"].assert_awaited_once()
    async def test_unknown_creation_retains_live_key(self):
        for unavailable in (False,True):
            f=fixture();f.input["createSession"].side_effect=TimeoutError()
            if unavailable:f.store.mark_manual_review.side_effect=ConnectionError()
            self.assertEqual(await run(f),REVIEW)
            self.assertEqual(await run(f),REVIEW if unavailable else {"kind":"payment_in_progress"})
            f.input["createSession"].assert_awaited_once();f.store.close.assert_not_awaited()
    async def test_failed_completion_or_url(self):
        for value in (False,"true",ConnectionError()):
            f=fixture();f.store.complete.side_effect=value if isinstance(value,Exception) else None;f.store.complete.return_value=value
            self.assertEqual(await run(f),REVIEW)
        f=fixture();self.assertEqual(await run(f,is_safe_url=lambda _: "true"),REVIEW);f.store.complete.assert_not_awaited()
    async def test_expiry_never_proves_closure(self):
        f=fixture();set_session(f,createdAt=NOW-timedelta(days=30))
        self.assertEqual(await run(f),REVIEW);f.store.close.assert_not_awaited();f.input["createSession"].assert_not_awaited()
    async def test_economic_binding(self):
        f=fixture();await run(f)
        for p in ({"amountMinor":2000},{"currency":"EUR"}):
            self.assertEqual(await initiate(f.deps,{**f.input,**p}),REVIEW)
        f.input["createSession"].assert_awaited_once()
    async def test_foreign_and_mutated_caller(self):
        f=fixture();set_session(f,orderId="other",providerOrderId="old-bank",checkoutUrl=URL)
        old=f.store.reserve.side_effect
        async def mutate(i):
            result=await old(i);f.input["orderId"]="other";return result
        f.store.reserve.side_effect=mutate
        self.assertEqual(await run(f),BLOCK);f.input["createSession"].assert_not_awaited()
    async def test_immutable_receipt(self):
        f=fixture();receipt={"id":"original","url":URL};f.input["createSession"].return_value=receipt
        old=f.store.complete.side_effect
        async def mutate(i):
            result=await old(i);receipt.update(id="foreign",url="https://example.invalid");return result
        f.store.complete.side_effect=mutate
        self.assertEqual((await run(f))["sessionId"],"original")
        self.assertEqual(f.cell["session"]["checkoutUrl"],URL)
    async def test_malformed_request_before_reserve(self):
        f=fixture()
        class Hostile(dict):
            def __getitem__(self,k):raise AssertionError("Hostile request evaluated")
        invalid=[None,[],False,123,"request",Hostile(f.input),MappingProxyType(f.input)]
        invalid.extend({**f.input,**p} for p in ({"createSession":None},{"orderId":""},{"liveKey":"bad key"},{"provider":""},{"amountMinor":0},{"amountMinor":1.5},{"currency":"ron"},{"currency":123}))
        for raw in invalid:
            with self.assertRaisesRegex(ValueError,"Invalid bound payment request"):await initiate(f.deps,raw)
        with self.assertRaises(ValueError):await run(f,new_attempt_ref=lambda:"")
        f.store.reserve.assert_not_awaited()
        d=PaymentInitiationDependencies(f.store,f.deps.control,f.deps.is_safe_url)
        self.assertEqual((await initiate(d,f.input))["kind"],"session")
    async def test_untrusted_receipts_before_policy(self):
        class Hostile(dict):
            def get(self,*a):raise AssertionError("Hostile receipt evaluated")
        for value in (None,[],{},123,False,"receipt",Hostile(id="bank",url=URL),{"id":"","url":URL},{"id":"bank","url":None},{"id":"bank","url":123},{"id":"bank","url":""}):
            f=fixture();f.input["createSession"].return_value=value;policy=Mock(return_value=True)
            self.assertEqual(await run(f,is_safe_url=policy),REVIEW);policy.assert_not_called();f.store.complete.assert_not_awaited()
            f.store.mark_manual_review.assert_awaited_once_with({"attemptId":"attempt-1","reason":"untrusted_checkout_return"})
    async def test_definitive_failure_only(self):
        for confirmed in (True,False):
            f=fixture();f.input["createSession"].side_effect=ValueError("synthetic rejection");f.store.close.side_effect=None;f.store.close.return_value=confirmed
            self.assertEqual(await run(f,is_definitive_failure=lambda _:True),{"kind":"definitive_failure"} if confirmed else REVIEW)
            f.store.close.assert_awaited_once_with({"attemptId":"attempt-1","reason":"failed","unpersistedOnly":True})
    async def test_fresh_reservation_replay_only_if_explicit(self):
        for replay in (False,True):
            f=fixture();set_session(f,createdAt=NOW,attemptRef="old")
            self.assertEqual((await run(f,control=control("unknown",replay=replay)))["kind"],"session" if replay else "initiation_in_progress")
            self.assertEqual(f.input["createSession"].await_count,int(replay))
    async def test_existing_provider_states(self):
        for state in ("unknown","unexpected","in_progress","closed","payable","missing","throw"):
            f=fixture();await run(f);c=control(state)
            if state=="missing":c={}
            if state=="throw":c["ing"]["readState"].side_effect=ConnectionError()
            f.store.close.side_effect=None;f.store.close.return_value=False
            self.assertEqual((await run(f,control=c,is_safe_url=lambda _:False))["kind"],"payment_in_progress" if state=="in_progress" else "initiation_in_progress" if state=="closed" else "manual_review")
            f.input["createSession"].assert_awaited_once()
    async def test_switch_needs_independent_closed_state(self):
        for outcome in ("in_progress","cancelled","already_closed","unexpected","throw","contradicted","unknown"):
            f=fixture();set_session(f,provider="old-provider",orderId="other",providerOrderId="old-bank",checkoutUrl=URL)
            cancel=AsyncMock(return_value=outcome if outcome!="contradicted" else "cancelled")
            if outcome=="throw":cancel.side_effect=ConnectionError()
            c=control(cancel=cancel,provider="old-provider")
            c["old-provider"]["readState"].side_effect=["unknown" if outcome=="unknown" else "payable","payable" if outcome=="contradicted" else "closed"]
            result=await run(f,control=c)
            success=outcome in ("cancelled","already_closed")
            self.assertEqual(result["kind"],"session" if success else "payment_in_progress" if outcome=="in_progress" else "provider_switch_blocked")
            self.assertEqual(f.store.close.await_count,int(success))
            if outcome=="unknown":cancel.assert_not_awaited()
    async def test_foreign_closed_requires_literal_commit(self):
        for value in (False,"true",True):
            f=fixture();set_session(f,provider="old-provider",orderId="other",providerOrderId="bank",checkoutUrl=URL)
            if value is not True:f.store.close.side_effect=None;f.store.close.return_value=value
            self.assertEqual((await run(f,control=control("closed",provider="old-provider")))["kind"],"session" if value is True else "initiation_in_progress")
            f.store.close.assert_awaited_once_with({"attemptId":"attempt-1","reason":"expired"})
    async def test_bounded_closed_races(self):
        f=fixture();f.store.reserve.side_effect=None;f.store.reserve.return_value={"kind":"existing","session":{**ROW,"providerOrderId":"bank","checkoutUrl":URL}}
        self.assertEqual(await run(f,control=control("closed")),{"kind":"initiation_in_progress"})
        self.assertEqual(f.store.close.await_count,4);f.input["createSession"].assert_not_awaited()
    async def test_invalid_reserved_and_existing_rows(self):
        common=[{"attemptId":""},{"orderId":""},{"provider":""},{"attemptRef":""},{"liveKey":"foreign"},{"amountMinor":0},{"amountMinor":1.1},{"currency":123},{"currency":"ron"},{"createdAt":"wrong"},{"createdAt":NOW.replace(tzinfo=None)},{"status":"invalid"},{"providerOrderId":"bad id","checkoutUrl":URL},{"providerOrderId":None,"checkoutUrl":URL},{"providerOrderId":"bank","checkoutUrl":""},{"providerOrderId":"bank","checkoutUrl":123}]
        f=fixture();f.store.reserve.side_effect=None;c=control()
        rows=[None,{"kind":"unexpected"},{"kind":"reserved","session":None}]
        rows.extend({"kind":"reserved","session":{**ROW,**p}} for p in common+[{"orderId":"foreign"},{"provider":"foreign"},{"attemptRef":"foreign"},{"status":"manual_review"},{"status":"processing"},{"amountMinor":1001},{"currency":"EUR"},{"providerOrderId":"bank","checkoutUrl":URL}])
        rows.extend({"kind":"existing","session":{**ROW,"orderId":"other","providerOrderId":"bank","checkoutUrl":URL,**p}} for p in common)
        for row in rows:
            f.store.reserve.return_value=row;self.assertEqual(await run(f,control=c),REVIEW)
        c["ing"]["readState"].assert_not_awaited();f.input["createSession"].assert_not_awaited();f.store.complete.assert_not_awaited();f.store.close.assert_not_awaited();f.store.mark_manual_review.assert_not_awaited()
    async def test_ing_control(self):
        status=AsyncMock(return_value={"orderStatus":2});c=ing_control(status)
        self.assertEqual(await c["readState"](ROW),"unknown");status.assert_not_awaited()
        for code,expected in ((0,"payable"),(2,"in_progress"),(6,"unknown"),(1,"unknown"),("2","unknown"),(None,"unknown")):
            status.return_value={"orderStatus":code}
            self.assertEqual(await c["readState"]({**ROW,"providerOrderId":"bank"}),expected)
        self.assertNotIn("cancel",c);self.assertFalse(c["replayableCreate"])


    async def test_provider_control_snapshot_and_literal_state(self):
        f=fixture()
        set_session(f,providerOrderId="old-bank",checkoutUrl=URL)
        controls=control("payable")
        original=f.store.reserve.side_effect
        async def mutate(i):
            row=await original(i)
            controls["ing"]["readState"]=AsyncMock(return_value="closed")
            return row
        f.store.reserve.side_effect=mutate
        self.assertTrue((await run(f,control=controls))["reused"])
        f.store.close.assert_not_awaited()
        class Fake:
            def __eq__(self,other):return True
        f=fixture();set_session(f,providerOrderId="old-bank",checkoutUrl=URL)
        self.assertEqual(await run(f,control=control(Fake())),REVIEW)
        f.store.close.assert_not_awaited();f.input["createSession"].assert_not_awaited()

    async def test_url_policy_exception_retains_attempt_without_checkout(self):
        for existing in (False,True):
            f=fixture()
            if existing:
                set_session(f,providerOrderId="bank",checkoutUrl=URL)
            self.assertEqual(await run(f,is_safe_url=Mock(side_effect=RuntimeError("policy unavailable"))),REVIEW)
            f.store.complete.assert_not_awaited()
            f.store.close.assert_not_awaited()
            f.store.mark_manual_review.assert_awaited_once_with({"attemptId":"attempt-1","reason":"stored_url_untrusted" if existing else "untrusted_checkout_return"})
            self.assertEqual(f.input["createSession"].await_count,0 if existing else 1)

    async def test_failure_classifier_exception_does_not_release_reservation(self):
        f=fixture()
        f.input["createSession"].side_effect=TimeoutError()
        self.assertEqual(await run(f,is_definitive_failure=Mock(side_effect=RuntimeError())),REVIEW)
        f.store.close.assert_not_awaited()
        f.store.mark_manual_review.assert_awaited_once_with({"attemptId":"attempt-1","reason":"provider_creation_unknown"})

    async def test_unconfirmed_close_never_creates_replacement_session(self):
        f=fixture()
        f.input["createSession"].side_effect=RuntimeError()
        f.store.close.side_effect=ConnectionError()
        self.assertEqual(await run(f,is_definitive_failure=lambda _:True),REVIEW)
        f.store.mark_manual_review.assert_awaited_once_with({"attemptId":"attempt-1","reason":"definitive_close_unavailable"})
        f.input["createSession"].assert_awaited_once()
        f=fixture()
        set_session(f,providerOrderId="bank",checkoutUrl=URL)
        f.store.close.side_effect=ConnectionError()
        self.assertEqual(await run(f,control=control("closed")),{"kind":"initiation_in_progress"})
        f.input["createSession"].assert_not_awaited()
        f.store.reserve.assert_awaited_once()
