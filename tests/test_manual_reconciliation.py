"""no official verification claim."""
import hashlib,json,unittest
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.manual_reconciliation import request_manual_reconciliation as request,approve_manual_reconciliation as approve
FACTS={"documentId":"INV-1","issuerCui":"12345674","buyerTaxId":"12345674","issueDate":"2026-11-24","grossMinor":1210,"currency":"RON"}
NOW=datetime(2026,11,24,10,tzinfo=timezone.utc)
SOURCE={"attemptId":"attempt-1","xmlSha256":"a"*64,"state":"uncertain","facts":FACTS}
INPUT={"attempt_id":"attempt-1","operator_id":"operator-1","upload_index":"12345","observed_facts":FACTS,"justification":"Authenticated operator evidence reviewed"}
def fixture():
    decision=None
    async def create(i):
        nonlocal decision
        decision={**i,"id":"decision-1","revision":1,"state":"pending","requestedAt":NOW,"expiresAt":NOW+timedelta(minutes=1)}
        return dict(decision)
    async def read(id):return dict(decision) if decision else None
    async def commit(i):
        nonlocal decision
        if not decision or decision["state"]!="pending" or i["expectedRevision"]!=decision["revision"]:return False
        decision={**decision,"state":"approved"};return True
    return SimpleNamespace(read_source=AsyncMock(return_value=dict(SOURCE)),current_evidence_digest=AsyncMock(return_value="b"*64),request=AsyncMock(side_effect=create),read_decision=AsyncMock(side_effect=read),approve_and_reconcile=AsyncMock(side_effect=commit))
BAD_FACTS=[{"documentId":""},{"issuerCui":"bad"},{"buyerTaxId":"bad"},{"issueDate":1},{"issueDate":"invalid"},{"issueDate":"2026-99-99"},{"issueDate":"2026-02-30"},{"grossMinor":0},{"grossMinor":1.5},{"currency":"USD"}]
class ManualReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def approve(self,s,d,**p): return await approve(s,**{"id":d["id"],"approver_id":"operator-2","now":NOW,**p})
    async def test_independent_one_use_commit(self):
        s=fixture();d=await request(s,**INPUT)
        with self.assertRaisesRegex(ValueError,"Independent"):await self.approve(s,d,approver_id="operator-1")
        self.assertTrue(await self.approve(s,d))
        with self.assertRaises(ValueError): await self.approve(s,d)
        s.approve_and_reconcile.assert_awaited_once()
    async def test_mismatches_and_invalid_request(self):
        s=fixture()
        with self.assertRaisesRegex(ValueError,"match"):await request(s,**{**INPUT,"observed_facts":{**FACTS,"grossMinor":1200}})
        for p in ({"attempt_id":""},{"operator_id":"bad id"},{"upload_index":"bad"},{"justification":12},{"justification":"short"},{"justification":"x"*2001}):
            with self.assertRaises(ValueError): await request(s,**{**INPUT,**p})
        for p in BAD_FACTS:
            with self.assertRaises(ValueError): await request(s,**{**INPUT,"observed_facts":{**FACTS,**p}})
        s.request.assert_not_awaited()
    async def test_untrusted_source(self):
        for row in (None,{**SOURCE,"attemptId":"foreign"},{**SOURCE,"xmlSha256":"bad"},{**SOURCE,"state":"accepted"}):
            s=fixture();s.read_source.return_value=row
            with self.assertRaises(ValueError): await request(s,**INPUT)
            s.request.assert_not_awaited()
        s=fixture();s.current_evidence_digest.return_value="bad"
        with self.assertRaises(ValueError): await request(s,**INPUT)
        s.request.assert_not_awaited()
    async def test_bad_original_even_if_observed_same(self):
        for p in BAD_FACTS:
            s=fixture();bad={**FACTS,**p};s.read_source.return_value={**SOURCE,"facts":bad}
            with self.assertRaises(ValueError): await request(s,**{**INPUT,"observed_facts":bad})
            s.current_evidence_digest.assert_not_awaited();s.request.assert_not_awaited()
    async def test_invalid_acknowledgement(self):
        s=fixture();d=await request(s,**INPUT);s.request.side_effect=None
        for p in ({"id":""},{"attemptId":""},{"requestedBy":""},{"uploadIndex":"bad"},{"xmlSha256":"bad"},{"factsSha256":"bad"},{"evidenceSha256":"bad"},{"revision":0},{"revision":1.5},{"state":"approved"},{"requestedAt":"bad"},{"expiresAt":"bad"},{"requestedAt":NOW.replace(tzinfo=None)},{"expiresAt":NOW.replace(tzinfo=None)},{"expiresAt":d["requestedAt"]},{"requestedBy":"other"}):
            s.request.return_value={**d,**p}
            with self.assertRaises(ValueError):await request(s,**INPUT)
        s.approve_and_reconcile.assert_not_awaited()
    async def test_expired_changed_evidence_and_source(self):
        s=fixture();d=await request(s,**INPUT)
        with self.assertRaisesRegex(ValueError,"unexpired"):await self.approve(s,d,now=d["expiresAt"])
        s.current_evidence_digest.return_value="c"*64
        with self.assertRaisesRegex(ValueError,"changed"):await self.approve(s,d)
        s.current_evidence_digest.return_value="b"*64
        for p in ({"id":""},{"approver_id":""},{"now":"bad"},{"now":NOW.replace(tzinfo=None)},{"now":NOW-timedelta(seconds=1)},{"id":"other"}):
            with self.assertRaises(ValueError):await self.approve(s,d,**p)
        for row in ({**SOURCE,"xmlSha256":"d"*64},{**SOURCE,"facts":{**FACTS,"grossMinor":1}}):
            s.read_source.return_value=row
            with self.assertRaises(ValueError):await self.approve(s,d)
        s.approve_and_reconcile.assert_not_awaited()
    async def test_literal_cas_and_independent_digest(self):
        s=fixture();s.read_source.return_value={**SOURCE,"state":"needs_operator"}
        d=await request(s,**INPUT)
        digest=hashlib.sha256(json.dumps(["manual-reconciliation:v1",*[FACTS[k] for k in ("documentId","issuerCui","buyerTaxId","issueDate","grossMinor","currency")]],separators=(",",":")).encode()).hexdigest()
        self.assertEqual(d["factsSha256"],digest)
        s.approve_and_reconcile.side_effect=None;s.approve_and_reconcile.return_value="true"
        self.assertFalse(await self.approve(s,d))
        s.approve_and_reconcile.assert_awaited_once_with({**{k:d[k] for k in ("id","attemptId","uploadIndex","xmlSha256","evidenceSha256")},"factsSha256":digest,"expectedRevision":1,"approverId":"operator-2","now":NOW})


    async def test_nonliteral_evidence_digest_cannot_commit(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe comparison")
            def __ne__(self,other):raise AssertionError("unsafe comparison")
        s=fixture();d=await request(s,**INPUT)
        s.current_evidence_digest.return_value=Fake()
        with self.assertRaises(ValueError):await self.approve(s,d)
        s.approve_and_reconcile.assert_not_awaited()

    async def test_fold_boundary_uses_absolute_instants(self):
        from datetime import tzinfo
        class FoldZone(tzinfo):
            def utcoffset(self,dt):
                return timedelta(hours=3-dt.fold)
        first=datetime(2026,10,25,3,30,tzinfo=FoldZone(),fold=0)
        second=first.replace(fold=1)
        s=fixture()
        d=await request(s,**INPUT)
        s.read_decision.side_effect=None
        s.read_decision.return_value={**d,"requestedAt":first,"expiresAt":second}
        with self.assertRaisesRegex(ValueError,"unexpired"):
            await self.approve(s,d,now=second)
        s.approve_and_reconcile.assert_not_awaited()
        s.approve_and_reconcile.side_effect=None
        s.approve_and_reconcile.return_value=True
        self.assertTrue(await self.approve(s,d,now=first.replace(minute=45)))
        self.assertEqual(s.approve_and_reconcile.call_args.args[0]["now"],datetime(2026,10,25,0,45,tzinfo=timezone.utc))
        self.assertIs(s.approve_and_reconcile.call_args.args[0]["now"].tzinfo,timezone.utc)
