"""no local-age-based release."""
import asyncio,unittest
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import AsyncMock
from ing_anaf_sdk.stale_attempt_reconciler import StaleAttemptReconcilerDeps,reconcile_stale_attempts as run
NOW=datetime(2026,11,21,12,tzinfo=timezone.utc)
def attempt(id="a1",hours=2,provider="ing_webpay",status="awaiting_payment"):
    return {"attemptId":id,"orderId":"order_"+id,"status":status,"provider":provider,"attemptRef":"ref_"+id,"providerOrderId":"ext_SECRET_"+id,"checkoutUrl":"https://pay.example.test/SECRET_"+id,"createdAt":NOW-timedelta(hours=hours)}
def control(state="closed",cancel=None):
    c={"replayableCreate":False,"readState":AsyncMock(side_effect=state if isinstance(state,Exception) else None,return_value=state)}
    if cancel is not None:c["cancel"]=AsyncMock(side_effect=cancel if isinstance(cancel,Exception) else None,return_value=cancel)
    return c
def fixture(rows=None,controls=None):
    rows=[attempt()] if rows is None else rows
    async def list_stale(i):return [r for r in rows if r["createdAt"]<i["olderThan"]][:i["limit"]]
    s=SimpleNamespace(list_stale=AsyncMock(side_effect=list_stale),release=AsyncMock(return_value=True),escalate=AsyncMock(return_value=True))
    return StaleAttemptReconcilerDeps(s,{"ing_webpay":control()} if controls is None else controls,lambda:NOW,AsyncMock())
class StaleTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_and_processing(self):
        for status in ("awaiting_payment","processing"):
            f=fixture([attempt(status=status)])
            r=await run(f);self.assertEqual((r["examined"],r["released"],r["escalated"]),(1,1,0))
            f.store.release.assert_awaited_once_with("a1",status);f.alert.assert_not_awaited()
    async def test_cancel_requires_independent_read(self):
        for outcome in ("cancelled","already_closed"):
            for second in ("closed","payable","unknown"):
                c=control("payable",outcome);c["readState"].side_effect=["payable",second]
                f=fixture(controls={"ing_webpay":c});r=await run(f)
                self.assertEqual(r["released"],int(second=="closed"))
                self.assertEqual(r["left"],int(second!="closed"))
                self.assertEqual(c["readState"].await_count,2)
    async def test_no_release_on_age_or_ambiguity(self):
        cases=[(None,"no_provider_control"),(control("payable"),"cancel_unsupported"),(control(ConnectionError()),"provider_read_failed"),(control("unknown"),"provider_state_unknown"),(control("in_progress"),"provider_in_progress_stale"),(control("payable","in_progress"),"cancel_in_progress_stale"),(control("payable",ConnectionError()),"cancel_failed")]
        for c,reason in cases:
            for hours in (2,90):
                f=fixture([attempt(hours=hours)],{} if c is None else {"ing_webpay":c});r=await run(f)
                self.assertEqual(r["released"],0);f.store.release.assert_not_awaited()
                if hours==2:
                    self.assertEqual(r["left"],1);f.store.escalate.assert_not_awaited();f.alert.assert_not_awaited()
                else:
                    self.assertEqual(r["escalated"],1);f.store.escalate.assert_awaited_once_with("a1",reason)
                    f.alert.assert_awaited_once_with({"attemptId":"a1","provider":"ing_webpay","ageMs":90*3600000,"reason":reason})
    async def test_ignores_fresh_and_ineligible(self):
        c=control();f=fixture([attempt(hours=1/6),attempt("a2",hours=90,status="manual_review")],{"ing_webpay":c})
        self.assertEqual((await run(f))["examined"],0);c["readState"].assert_not_awaited();f.store.release.assert_not_awaited()
    async def test_literal_commit_races(self):
        for ack in (False,"true"):
            f=fixture();f.store.release.return_value=ack
            r=await run(f);self.assertEqual(r["raceLost"],1);f.store.escalate.assert_not_awaited();f.alert.assert_not_awaited()
            f=fixture([attempt(hours=90)],{});f.store.escalate.return_value=ack
            r=await run(f);self.assertEqual(r["raceLost"],1);f.alert.assert_not_awaited()
    async def test_failure_isolation_and_alert_redaction(self):
        f=fixture([attempt("a1",90,"bad"),attempt("a2",2)],{"bad":control(ConnectionError()),"ing_webpay":control()})
        f.alert.side_effect=ConnectionError()
        r=await run(f);self.assertEqual((r["escalated"],r["released"],r["alertFailures"]),(1,1,1))
        self.assertEqual(set(f.alert.call_args.args[0]),{"attemptId","provider","ageMs","reason"})
        f=fixture([attempt("a1"),attempt("a2")]);f.store.release.side_effect=[ConnectionError(),True]
        r=await run(f);self.assertEqual((r["errors"],r["released"]),(1,1))
    async def test_threshold_limit_and_idempotent_read(self):
        f=fixture([attempt("a1",2),attempt("a2",3),attempt("a3",4)],{})
        f=replace(f,check_after_ms=30*60000,manual_review_after_ms=5*3600000,limit=2)
        for _ in range(2):
            r=await run(f);self.assertEqual((r["examined"],r["left"],r["released"]),(2,2,0))
        f.store.list_stale.assert_awaited_with({"olderThan":NOW-timedelta(minutes=30),"limit":2})
    async def test_invalid_options_and_overlimit(self):
        f=fixture()
        for p in ({"check_after_ms":0},{"manual_review_after_ms":1},{"limit":0},{"limit":1001},{"provider_timeout_ms":0},{"provider_timeout_ms":1.5},{"provider_timeout_ms":60001},{"now":lambda:NOW.replace(tzinfo=None)}):
            with self.assertRaises(ValueError):await run(replace(f,**p))
        f.store.list_stale.assert_not_awaited()
        f.store.list_stale.side_effect=None;f.store.list_stale.return_value=[attempt(),attempt("a2")]
        with self.assertRaises(ValueError):await run(replace(f,limit=1))
        f.control["ing_webpay"]["readState"].assert_not_awaited()
    async def test_timeout_read_and_cancel(self):
        async def stall(*args):await asyncio.Event().wait()
        for phase in ("readState","cancel"):
            for hours in (2,90):
                c=control("payable","cancelled");c[phase].side_effect=stall
                f=replace(fixture([attempt(hours=hours)],{"ing_webpay":c}),provider_timeout_ms=10)
                r=await asyncio.wait_for(run(f),1);self.assertEqual(r["released"],0)
                self.assertEqual(r["left"],int(hours==2));self.assertEqual(r["escalated"],int(hours==90))
                if hours==90:f.store.escalate.assert_awaited_once_with("a1","provider_timeout")
    async def test_timeout_does_not_block_next(self):
        async def stall(*args):await asyncio.Event().wait()
        c=control();c["readState"].side_effect=stall
        f=replace(fixture([attempt("a1",2,"slow"),attempt("a2")],{"slow":c,"ing_webpay":control()}),provider_timeout_ms=10)
        r=await asyncio.wait_for(run(f),1);self.assertEqual((r["left"],r["released"]),(1,1))
        f.store.release.assert_awaited_once_with("a2","awaiting_payment")
    async def test_abort_before_and_during_provider(self):
        signal=asyncio.Event();signal.set()
        f=replace(fixture(),signal=signal)
        r=await run(f);self.assertTrue(r["aborted"]);self.assertEqual(r["examined"],0)
        f.store.release.assert_not_awaited();f.store.escalate.assert_not_awaited()
        signal.clear();entered=asyncio.Event()
        async def stall(*args):entered.set();await asyncio.Event().wait()
        c=control();c["readState"].side_effect=stall
        f=replace(fixture([attempt("a1"),attempt("a2")],{"ing_webpay":c}),signal=signal)
        task=asyncio.create_task(run(f));await asyncio.wait_for(entered.wait(),1);signal.set()
        r=await asyncio.wait_for(task,1);self.assertTrue(r["aborted"]);self.assertEqual(r["examined"],1)
        f.store.release.assert_not_awaited();f.store.escalate.assert_not_awaited()


    async def test_provider_cannot_change_release_identity_or_next_row(self):
        rows=[attempt("a1"),attempt("a2")]
        c=control()
        async def read(session):
            with self.assertRaises(TypeError):
                session["attemptId"]="foreign"
            rows[1]["attemptId"]="foreign"
            return "closed"
        c["readState"].side_effect=read
        f=fixture(rows,{"ing_webpay":c})
        result=await run(f)
        self.assertEqual(result["released"],2)
        self.assertEqual([call.args for call in f.store.release.await_args_list],[("a1","awaiting_payment"),("a2","awaiting_payment")])

    async def test_malformed_storage_rows_are_isolated(self):
        f=fixture()
        f.store.list_stale.side_effect=None
        f.store.list_stale.return_value=[None,{"attemptId":"bad id","provider":"ing_webpay","status":"awaiting_payment","createdAt":NOW},attempt("a1")]
        result=await run(f)
        self.assertEqual((result["errors"],result["examined"],result["released"]),(2,1,1))
        f.store.release.assert_awaited_once_with("a1","awaiting_payment")

    async def test_abort_after_provider_confirmation_before_release(self):
        signal=asyncio.Event()
        c=control()
        async def read(_):
            signal.set()
            return "closed"
        c["readState"].side_effect=read
        f=replace(fixture(controls={"ing_webpay":c}),signal=signal)
        result=await run(f)
        self.assertTrue(result["aborted"])
        self.assertEqual(result["released"],0)
        f.store.release.assert_not_awaited()


    async def test_duplicate_claims_never_release(self):
        f=fixture([attempt("a1"),attempt("a1"),attempt("a2")])
        r=await run(f)
        self.assertEqual((r["errors"],r["released"]),(2,1))
        f.store.release.assert_awaited_once_with("a2","awaiting_payment")

    async def test_nonliteral_provider_closure_never_releases(self):
        class Fake:
            def __eq__(self,other):return True
        f=fixture(controls={"ing_webpay":control(Fake())})
        r=await run(f)
        self.assertEqual((r["released"],r["left"]),(0,1))
        f.store.release.assert_not_awaited()

    async def test_empty_batch_and_exact_limit_terminate(self):
        f=fixture()
        f.store.list_stale.side_effect=None
        f.store.list_stale.return_value=[]
        r=await asyncio.wait_for(run(replace(f,limit=2)),1)
        self.assertEqual((r["examined"],r["released"],r["errors"]),(0,0,0))
        f.store.release.assert_not_awaited()
        f.store.list_stale.return_value=[attempt("a1"),attempt("a2")]
        r=await asyncio.wait_for(run(replace(f,limit=2)),1)
        self.assertEqual((r["examined"],r["released"],r["errors"]),(2,2,0))
