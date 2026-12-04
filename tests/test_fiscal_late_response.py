"""authenticated late receipt and incident fencing."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_late_response import reconcile_fiscal_late_response as reconcile
SHA="a"*64
ATTEMPT={"attemptId":"attempt-1","issuerCui":"12345674","xmlSha256":SHA,"state":"uncertain"}
RECEIPT={"attemptId":"attempt-1","xmlSha256":SHA,"uploadIndex":"12345678","origin":"original_authenticated_post"}
def fixture(state="uncertain"):
    return {"attempt_id":"attempt-1","store":SimpleNamespace(read_attempt=AsyncMock(return_value={**ATTEMPT,"state":state}),reconcile=AsyncMock(return_value=True),record_incident=AsyncMock(return_value=True)),"transport":SimpleNamespace(original_receipt=AsyncMock(return_value={"kind":"observed","receipt":dict(RECEIPT)}))}
def review(reason):return {"kind":"manual_review","reason":reason}
class LateResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_fenced_receipt(self):
        f=fixture();self.assertEqual(await reconcile(**f),{"kind":"reconciled","uploadIndex":"12345678"})
        f["store"].reconcile.assert_awaited_once_with({"attemptId":"attempt-1","xmlSha256":SHA,"uploadIndex":"12345678","expectedState":"uncertain"})
    async def test_receipt_binding_and_unavailability(self):
        for p in ({"xmlSha256":"b"*64},{"attemptId":"other"},{"uploadIndex":"guessed"},{"origin":"manual"}):
            f=fixture();f["transport"].original_receipt.return_value={"kind":"observed","receipt":{**RECEIPT,**p}}
            self.assertEqual(await reconcile(**f),review("receipt_binding_mismatch"))
            f["store"].reconcile.assert_not_awaited()
        f=fixture();f["transport"].original_receipt.side_effect=TimeoutError()
        self.assertEqual(await reconcile(**f),review("authenticated_receipt_unavailable"))
    async def test_active_and_prepared(self):
        for state,result in (("call_started",{"kind":"use_active_submission_flow"}),("prepared",review("unsupported_attempt_state"))):
            f=fixture(state);self.assertEqual(await reconcile(**f),result)
            f["store"].reconcile.assert_not_awaited()
    async def test_late_after_retry(self):
        f=fixture("retry_authorized_with_risk")
        self.assertEqual(await reconcile(**f),{"kind":"duplicate_risk_incident"})
        self.assertEqual(f["store"].record_incident.call_args.args[0]["reason"],"late_after_retry")
        f["store"].reconcile.assert_not_awaited()
    async def test_fenced_commit_failure(self):
        for ack in (False,"true"):
            f=fixture();f["store"].reconcile.return_value=ack
            self.assertEqual(await reconcile(**f),review("fenced_reconciliation_conflict"))
            f=fixture("retry_authorized_with_risk");f["store"].record_incident.return_value=ack
            self.assertEqual(await reconcile(**f),review("incident_commit_not_confirmed"))
        f=fixture("needs_operator");f["store"].reconcile.side_effect=ConnectionError()
        self.assertEqual(await reconcile(**f),review("fenced_reconciliation_conflict"))
        f=fixture("retry_authorized_with_risk");f["store"].record_incident.side_effect=ConnectionError()
        self.assertEqual(await reconcile(**f),review("incident_commit_not_confirmed"))
    async def test_invalid_ledger_before_transport(self):
        for p in ({"attemptId":"foreign"},{"issuerCui":"invalid"},{"xmlSha256":"bad"}):
            f=fixture();f["store"].read_attempt.return_value={**ATTEMPT,**p}
            self.assertEqual(await reconcile(**f),review("attempt_identity_unverified"))
            f["transport"].original_receipt.assert_not_awaited()
        f=fixture();f["store"].read_attempt.side_effect=ConnectionError()
        self.assertEqual(await reconcile(**f),review("ledger_unavailable"))
    async def test_replay_vs_conflicting_receipt(self):
        for state in ("accepted","reconciled"):
            f=fixture(state);f["store"].read_attempt.return_value={**ATTEMPT,"state":state,"uploadIndex":"12345678"}
            self.assertEqual(await reconcile(**f),{"kind":"already_recorded"})
            f["store"].read_attempt.return_value={**ATTEMPT,"state":state,"uploadIndex":"9"}
            self.assertEqual(await reconcile(**f),{"kind":"duplicate_risk_incident"})
            self.assertEqual(f["store"].record_incident.call_args.args[0]["reason"],"conflicting_receipt")
            f["store"].record_incident.side_effect=ConnectionError()
            self.assertEqual(await reconcile(**f),review("incident_commit_not_confirmed"))
            f["store"].reconcile.assert_not_awaited()


    async def test_nonliteral_receipt_cannot_reconcile(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe comparison")
            def __ne__(self,other):raise AssertionError("unsafe comparison")
        for field in ("origin","attemptId","xmlSha256"):
            f=fixture()
            f["transport"].original_receipt.return_value={"kind":"observed","receipt":{**RECEIPT,field:Fake()}}
            self.assertEqual(await reconcile(**f),review("receipt_binding_mismatch"))
            f["store"].reconcile.assert_not_awaited()
        f=fixture()
        f["store"].read_attempt.return_value={**ATTEMPT,"state":Fake()}
        self.assertEqual(await reconcile(**f),review("unsupported_attempt_state"))
        f["store"].reconcile.assert_not_awaited()
