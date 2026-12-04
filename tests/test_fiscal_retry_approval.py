"""explicit risk acceptance and one-use approval."""
import hashlib,unittest
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_retry_approval import request_fiscal_retry as request,approve_fiscal_retry as approve,consume_fiscal_retry as consume,FiscalReviewRequired

XML=b"<Invoice/>"
SHA=hashlib.sha256(XML).hexdigest()
EVIDENCE=hashlib.sha256(b"trusted-source-observation").hexdigest()
NOW=datetime(2026,11,23,12,tzinfo=timezone.utc)
SOURCE={"attemptId":"attempt-1","issuerCui":"12345674","archiveKey":"archive/1","xmlSha256":SHA,"state":"uncertain"}
DECISION={"decisionId":"decision-1","attemptId":"attempt-1","requestedBy":"operator-A","evidenceSha256":EVIDENCE,"requestedAt":NOW-timedelta(minutes=1),"expiresAt":NOW+timedelta(minutes=1),"revision":1,"state":"pending"}
AUTHORIZED={"newAttemptId":"attempt-2","issuerCui":"12345674","archiveKey":"archive/1","xmlSha256":SHA}
REQUEST={"attempt_id":"attempt-1","operator_id":"operator-A","justification":"Reconciliation attempts completed","acknowledges_duplicate_risk":True}
APPROVAL={"decision_id":"decision-1","approver_id":"operator-B","now":NOW}
def fixture():
    approved=consumed=False
    async def accept(i):
        nonlocal approved
        approved=True;return True
    async def take(d,o):
        nonlocal consumed
        if not approved or consumed:return None
        consumed=True;return dict(AUTHORIZED)
    return SimpleNamespace(read_source=AsyncMock(return_value=dict(SOURCE)),request=AsyncMock(return_value=dict(DECISION)),read_decision=AsyncMock(return_value=dict(DECISION)),current_evidence_digest=AsyncMock(return_value=EVIDENCE),approve=AsyncMock(side_effect=accept),consume=AsyncMock(side_effect=take))
class RetryApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_only(self):
        s=fixture()
        with self.assertRaises(FiscalReviewRequired):await request(s,**{**REQUEST,"acknowledges_duplicate_risk":False})
        self.assertEqual(await request(s,**REQUEST),DECISION)
        s.read_source.return_value={**SOURCE,"state":"call_started"}
        self.assertEqual(await request(s,**{**REQUEST,"justification":"  "+REQUEST["justification"]+"  "}),DECISION)
        s.request.assert_awaited_with({"attemptId":"attempt-1","operatorId":"operator-A","justification":REQUEST["justification"],"riskAccepted":True})
        s.consume.assert_not_awaited()
    async def test_independent_approval_and_exact_once(self):
        s=fixture();archive=AsyncMock(return_value=XML)
        with self.assertRaises(FiscalReviewRequired):await approve(s,**{**APPROVAL,"approver_id":"operator-A"})
        self.assertTrue(await approve(s,**APPROVAL))
        args={"decision_id":"decision-1","operator_id":"operator-B","read_archive":archive}
        self.assertEqual(await consume(s,**args),AUTHORIZED)
        with self.assertRaises(FiscalReviewRequired):await consume(s,**args)
        archive.assert_awaited_once_with("archive/1")
    async def test_stale_evidence_and_expiry(self):
        s=fixture();s.current_evidence_digest.return_value="f"*64
        with self.assertRaises(FiscalReviewRequired):await approve(s,**APPROVAL)
        with self.assertRaises(FiscalReviewRequired):await approve(s,**{**APPROVAL,"now":NOW+timedelta(minutes=2)})
        s.approve.assert_not_awaited()
    async def test_changed_archive(self):
        s=fixture();await approve(s,**APPROVAL)
        with self.assertRaises(FiscalReviewRequired):await consume(s,decision_id="decision-1",operator_id="operator-B",read_archive=AsyncMock(return_value=b"<modified/>"))
    async def test_invalid_request_before_read(self):
        s=fixture()
        for p in ({"attempt_id":""},{"operator_id":""},{"justification":123},{"justification":"short"},{"justification":"x"*2001},{"acknowledges_duplicate_risk":1}):
            with self.assertRaises(FiscalReviewRequired):await request(s,**{**REQUEST,**p})
        s.read_source.assert_not_awaited();s.request.assert_not_awaited()
    async def test_bad_source(self):
        for row in (None,{**SOURCE,"attemptId":"other"},{**SOURCE,"xmlSha256":"bad"},{**SOURCE,"state":"accepted"}):
            s=fixture();s.read_source.return_value=row
            with self.assertRaises(FiscalReviewRequired):await request(s,**REQUEST)
            s.request.assert_not_awaited()
    async def test_bad_request_receipts(self):
        s=fixture()
        patches=[{"decisionId":""},{"decisionId":123},{"requestedAt":"invalid"},{"expiresAt":"invalid"},{"requestedAt":NOW.replace(tzinfo=None)},{"expiresAt":NOW.replace(tzinfo=None)},{"expiresAt":NOW-timedelta(minutes=2)},{"revision":0},{"revision":1.5},{"attemptId":"other"},{"requestedBy":"operator-C"},{"evidenceSha256":"bad"},{"state":"approved"}]
        for row in [None,*({**DECISION,**p} for p in patches)]:
            s.request.return_value=row
            with self.assertRaises(FiscalReviewRequired):await request(s,**REQUEST)
        s.approve.assert_not_awaited()
    async def test_approval_identity_clock_and_persisted_decision(self):
        s=fixture()
        for p in ({"decision_id":""},{"approver_id":""},{"now":"invalid"},{"now":NOW.replace(tzinfo=None)},{"now":DECISION["expiresAt"]},{"now":DECISION["requestedAt"]-timedelta(seconds=1)}):
            with self.assertRaises(FiscalReviewRequired):await approve(s,**{**APPROVAL,**p})
        for p in (None,{"decisionId":"other"},{"attemptId":""},{"requestedBy":""},{"requestedBy":123},{"evidenceSha256":"bad"},{"state":"consumed"},{"requestedAt":NOW.replace(tzinfo=None)},{"expiresAt":DECISION["requestedAt"]},{"revision":0},{"revision":1.5}):
            s.read_decision.return_value=None if p is None else {**DECISION,**p}
            with self.assertRaises(FiscalReviewRequired):await approve(s,**APPROVAL)
        s.current_evidence_digest.assert_not_awaited();s.approve.assert_not_awaited()
    async def test_exact_cas_and_literal_acknowledgement(self):
        s=fixture();s.read_decision.return_value={**DECISION,"revision":7,"requestedAt":NOW}
        s.approve.side_effect=None
        for value in (False,"true"):
            s.approve.return_value=value
            self.assertFalse(await approve(s,**APPROVAL))
            s.approve.assert_awaited_with({"decisionId":"decision-1","expectedRevision":7,"expectedEvidenceSha256":EVIDENCE,"approverId":"operator-B"})
    async def test_bad_consumption_before_archive(self):
        s=fixture();s.consume.side_effect=None;archive=AsyncMock(return_value=XML)
        args={"decision_id":"decision-1","operator_id":"operator-B","read_archive":archive}
        for p in ({"decision_id":""},{"operator_id":""}):
            with self.assertRaises(FiscalReviewRequired):await consume(s,**{**args,**p})
        s.consume.assert_not_awaited()
        for p in (None,{"newAttemptId":""},{"xmlSha256":"bad"},{"archiveKey":""},{"issuerCui":"invalid"}):
            s.consume.return_value=None if p is None else {**AUTHORIZED,**p}
            with self.assertRaises(FiscalReviewRequired):await consume(s,**args)
        archive.assert_not_awaited()


    async def test_nonliteral_evidence_digest_cannot_approve(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe comparison")
            def __ne__(self,other):raise AssertionError("unsafe comparison")
        s=fixture();s.current_evidence_digest.return_value=Fake()
        with self.assertRaises(FiscalReviewRequired):await approve(s,**APPROVAL)
        s.approve.assert_not_awaited()

    async def test_archive_bytes_contract_after_consumption(self):
        s=fixture();await approve(s,**APPROVAL)
        with self.assertRaises(FiscalReviewRequired):
            await consume(s,decision_id="decision-1",operator_id="operator-B",read_archive=AsyncMock(return_value=bytearray(XML)))

    async def test_dst_fold_compares_absolute_approval_instants(self):
        from datetime import tzinfo
        class FoldZone(tzinfo):
            def utcoffset(self,dt):
                return timedelta(hours=3-dt.fold)
        zone=FoldZone()
        first=datetime(2026,10,25,3,30,tzinfo=zone,fold=0)
        second=first.replace(fold=1)
        s=fixture()
        decision={**DECISION,"requestedAt":first,"expiresAt":second}
        s.request.return_value=decision
        d=await request(s,**REQUEST)
        self.assertEqual(d["requestedAt"],datetime(2026,10,25,0,30,tzinfo=timezone.utc))
        self.assertEqual(d["expiresAt"],datetime(2026,10,25,1,30,tzinfo=timezone.utc))
        s.read_decision.return_value=decision
        self.assertTrue(await approve(s,**{**APPROVAL,"now":first.replace(minute=45)}))
        s.approve.reset_mock()
        with self.assertRaises(FiscalReviewRequired):
            await approve(s,**{**APPROVAL,"now":second})
        s.approve.assert_not_awaited()

    async def test_invalid_timezone_fails_closed_before_evidence_or_approval(self):
        from datetime import tzinfo
        class InvalidZone(tzinfo):
            def utcoffset(self,dt):
                raise RuntimeError("invalid synthetic offset")
        invalid=NOW.replace(tzinfo=InvalidZone())
        s=fixture()
        with self.assertRaises(FiscalReviewRequired):
            await approve(s,**{**APPROVAL,"now":invalid})
        s.read_decision.assert_not_awaited()
        s.read_decision.return_value={**DECISION,"expiresAt":invalid}
        with self.assertRaises(FiscalReviewRequired):
            await approve(s,**APPROVAL)
        s.current_evidence_digest.assert_not_awaited()
        s.approve.assert_not_awaited()
