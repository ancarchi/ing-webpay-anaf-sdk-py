"""durable consent and settlement fences."""
import unittest
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.recurring_charges import process_recurring_charge_batch as run
NOW=datetime(2026,11,23,10,tzinfo=timezone.utc)
JOB={"chargeId":"charge-1","agreementId":"agreement-1","status":"reserved","providerOrderNumber":"ORDER-123","providerOrderId":None,"bindingId":"binding-1","recurrenceId":"recurrence-1","amountMinor":2500,"currency":"RON","consentVersion":"consent-1"}
MATCH={"orderStatus":2,"orderNumber":"ORDER-123","amountMinor":2500,"depositAmountMinor":2500,"currency":"RON","bindingId":"binding-1","recurrenceId":"recurrence-1"}
PENDING={**JOB,"status":"provider_pending","providerOrderId":"bank-1"}
def fixture(job=None):
    return {"store":SimpleNamespace(claim_due=AsyncMock(return_value=[dict(JOB) if job is None else job]),may_charge=AsyncMock(return_value=True),record_provider_pending=AsyncMock(return_value=True),record_paid=AsyncMock(return_value=True),schedule_status_check=AsyncMock(),require_manual_review=AsyncMock()),"transport":SimpleNamespace(create_charge=AsyncMock(return_value={"orderId":"bank-1"}),get_status=AsyncMock(return_value=dict(MATCH))),"now":NOW,"holder":"worker-1"}
class RecurringTests(unittest.IsolatedAsyncioTestCase):
    async def test_consent_then_pending_not_paid(self):
        f=fixture();s=f["store"]
        self.assertEqual(await run(**f),{"claimed":1,"processed":1,"reviewRequired":0})
        s.may_charge.assert_awaited_once_with("charge-1","consent-1","worker-1")
        s.record_provider_pending.assert_awaited_once_with("charge-1","bank-1",NOW+timedelta(minutes=1),"worker-1")
        s.record_paid.assert_not_awaited()
    async def test_exact_settlement_and_deposit(self):
        f=fixture(dict(PENDING));s=f["store"]
        self.assertEqual((await run(**f))["reviewRequired"],0)
        s.record_paid.assert_awaited_once_with("charge-1","bank-1","worker-1")
        f["transport"].get_status.return_value={**MATCH,"depositAmountMinor":1}
        self.assertEqual((await run(**f))["reviewRequired"],1)
        self.assertEqual(s.record_paid.await_count,1)
    async def test_unknown_debit(self):
        f=fixture();f["transport"].create_charge.side_effect=TimeoutError()
        self.assertEqual((await run(**f))["reviewRequired"],1)
        f["store"].require_manual_review.assert_awaited_once_with("charge-1","provider_charge_outcome_unknown","worker-1")
        f["transport"].create_charge.assert_awaited_once()
    async def test_revocation_and_literal_marker(self):
        for ack in (False,"true"):
            f=fixture();f["store"].may_charge.return_value=ack
            self.assertEqual((await run(**f))["reviewRequired"],1)
            f["transport"].create_charge.assert_not_awaited()
    async def test_status_poll_not_debit(self):
        for status in (0,1,5,None):
            f=fixture(dict(PENDING));t=f["transport"]
            if status is None:t.get_status.side_effect=ConnectionError()
            else:t.get_status.return_value={**MATCH,"orderStatus":status,"depositAmountMinor":0}
            self.assertEqual((await run(**f))["reviewRequired"],0)
            f["store"].schedule_status_check.assert_awaited_once()
            self.assertEqual(f["store"].schedule_status_check.call_args.args[-1],"worker-1")
            t.create_charge.assert_not_awaited();f["store"].record_paid.assert_not_awaited()
    async def test_stale_settlement_holder(self):
        f=fixture(dict(PENDING));s=f["store"];s.record_paid.return_value=False
        self.assertEqual((await run(**f))["reviewRequired"],1)
        s.record_paid.assert_awaited_once_with("charge-1","bank-1","worker-1")
        s.require_manual_review.assert_awaited_once_with("charge-1","settlement_commit_not_confirmed","worker-1")
    async def test_snapshot_before_consent(self):
        job=dict(JOB);f=fixture(job)
        async def mutate(*args):job["amountMinor"]=1;return True
        f["store"].may_charge.side_effect=mutate
        await run(**f)
        self.assertEqual(f["transport"].create_charge.call_args.args[0]["amountMinor"],2500)
    async def test_bad_options_and_claim_batches(self):
        f=fixture();s=f["store"]
        for p in ({"max_count":0},{"max_count":51},{"max_count":1.5},{"holder":"bad holder"},{"now":"bad"},{"now":NOW.replace(tzinfo=None)}):
            with self.assertRaises(ValueError):await run(**{**f,**p})
        s.claim_due.assert_not_awaited()
        for rows in (None,[None],[JOB]*21,[JOB,JOB],[{**JOB,"chargeId":""}]):
            s.claim_due.return_value=rows
            with self.assertRaises(ValueError):await run(**f)
        s.may_charge.assert_not_awaited();f["transport"].create_charge.assert_not_awaited();f["transport"].get_status.assert_not_awaited()
    async def test_invalid_job_and_receipt(self):
        for p in ({"agreementId":""},{"consentVersion":""},{"status":"unknown"},{"bindingId":"bad id"},{"recurrenceId":"bad id"},{"amountMinor":0},{"amountMinor":1.5},{"providerOrderNumber":""},{"currency":"USD"},{"providerOrderId":"bank-existing"}):
            f=fixture({**JOB,**p})
            self.assertEqual((await run(**f))["reviewRequired"],1)
            f["store"].may_charge.assert_not_awaited();f["transport"].create_charge.assert_not_awaited()
        for reply in (None,{"orderId":1},{"orderId":"bad id"}):
            f=fixture();f["transport"].create_charge.return_value=reply
            self.assertEqual((await run(**f))["reviewRequired"],1);f["store"].record_provider_pending.assert_not_awaited()
        f=fixture();f["store"].record_provider_pending.return_value=False
        self.assertEqual((await run(**f))["reviewRequired"],1);f["store"].record_paid.assert_not_awaited()
        f=fixture({**PENDING,"providerOrderId":None})
        self.assertEqual((await run(**f))["reviewRequired"],1);f["transport"].get_status.assert_not_awaited()


    async def test_consent_exception_stops_batch_without_debit(self):
        f=fixture();s=f["store"]
        s.claim_due.return_value=[dict(JOB),{**JOB,"chargeId":"charge-2","providerOrderNumber":"ORDER-456"}]
        s.may_charge.side_effect=ConnectionError()
        with self.assertRaises(ConnectionError):
            await run(**f)
        s.may_charge.assert_awaited_once()
        s.require_manual_review.assert_not_awaited()
        f["transport"].create_charge.assert_not_awaited()

    async def test_review_write_failure_stops_batch_without_debit(self):
        f=fixture();s=f["store"]
        s.claim_due.return_value=[dict(JOB),{**JOB,"chargeId":"charge-2","providerOrderNumber":"ORDER-456"}]
        s.may_charge.return_value=False
        s.require_manual_review.side_effect=ConnectionError()
        with self.assertRaises(ConnectionError):
            await run(**f)
        s.may_charge.assert_awaited_once()
        s.require_manual_review.assert_awaited_once_with("charge-1","consent_or_cancellation_blocked","worker-1")
        f["transport"].create_charge.assert_not_awaited()


    async def test_dynamic_order_identifier_rejected_without_access(self):
        class DynamicReceipt(dict):
            def get(self,*args,**kwargs):
                raise AssertionError("untrusted bank identifier accessor")
            def __getitem__(self,key):
                raise AssertionError("untrusted bank identifier accessor")
        f=fixture()
        f["transport"].create_charge.return_value=DynamicReceipt(orderId="bank-1")
        self.assertEqual((await run(**f))["reviewRequired"],1)
        f["store"].record_provider_pending.assert_not_awaited()
        f["store"].require_manual_review.assert_awaited_once_with("charge-1","provider_charge_outcome_uncommitted","worker-1")
