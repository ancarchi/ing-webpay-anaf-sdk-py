"""Tests for submission worker."""
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock,call
from ing_anaf_sdk.submission_worker import run_fiscal_submission_batch as run
JOB={"jobId":"job-1","issuerCui":"12345674","submissionId":"submission-1","state":"prepared"}
def fixture():
    return {"enabled":True,"store":SimpleNamespace(claim_prepared=AsyncMock(return_value=[dict(JOB)]),authorized_to_dispatch=AsyncMock(return_value=True),require_review=AsyncMock()),"handler":SimpleNamespace(process=AsyncMock(return_value="accepted")),"now":datetime(2026,11,23,11,tzinfo=timezone.utc),"worker_id":"worker-1"}
def report(claimed,processed,review): return {"claimed":claimed,"processed":processed,"reviewRequired":review}
class SubmissionWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_and_disabled(self):
        f=fixture();self.assertEqual(await run(**f),report(1,1,0))
        job,claim=f["store"].authorized_to_dispatch.call_args.args
        self.assertEqual(job,JOB["jobId"]);self.assertTrue(claim.startswith("worker-1:"))
        f["handler"].process.assert_awaited_once()
        f=fixture();self.assertEqual(await run(**{**f,"enabled":False}),report(0,0,0))
        f["store"].claim_prepared.assert_not_awaited()
    async def test_stale_or_nonliteral_approval(self):
        for value in (False,"true"):
            f=fixture();f["store"].authorized_to_dispatch.return_value=value
            self.assertEqual(await run(**f),report(1,0,1));f["handler"].process.assert_not_awaited()
    async def test_unknown_no_retry(self):
        f=fixture();f["handler"].process.side_effect=ConnectionError()
        self.assertEqual(await run(**f),report(1,0,1))
        f["handler"].process.assert_awaited_once();f["store"].require_review.assert_awaited_once()
        f["store"].require_review.side_effect=ConnectionError()
        self.assertEqual(await run(**f),report(1,0,1))
    async def test_snapshot(self):
        f=fixture();row=dict(JOB);f["store"].claim_prepared.return_value=[row]
        async def mutate(*_): row["issuerCui"]="999999";return True
        f["store"].authorized_to_dispatch.side_effect=mutate
        await run(**f)
        self.assertEqual(f["handler"].process.call_args.args[0]["issuerCui"],JOB["issuerCui"])
    async def test_invalid_options(self):
        f=fixture()
        for patch in [{"batch_size":0},{"batch_size":101},{"batch_size":1.5},{"lease_ms":999},{"lease_ms":3600001},{"lease_ms":1.5},{"worker_id":"bad id"},{"worker_id":1},{"now":"invalid"},{"now":datetime(2026,1,1)}]:
            with self.subTest(patch=patch),self.assertRaises(ValueError): await run(**{**f,**patch})
        f["store"].claim_prepared.assert_not_awaited()
    async def test_malformed_rows_before_any_dispatch(self):
        f=fixture()
        rows=[None,[JOB]*21,[None],[{**JOB,"state":"call_started"}],[JOB,{**JOB,"jobId":"job-2"}],[JOB,{**JOB,"submissionId":"other"}]]
        rows.extend([{**JOB,k:v}] for k in ("jobId","submissionId","issuerCui") for v in (1,"bad id"))
        for value in rows:
            f["store"].claim_prepared.return_value=value
            with self.subTest(rows=str(value)[:100]),self.assertRaises(ValueError): await run(**f)
        f["handler"].process.assert_not_awaited()
    async def test_results(self):
        for outcome in ("already_recorded","verified_rejection","manual_review","unknown"):
            f=fixture();f["handler"].process.return_value=outcome
            processed=int(outcome in ("already_recorded","verified_rejection"))
            self.assertEqual(await run(**f),report(1,processed,1-processed))
            self.assertEqual(f["store"].require_review.await_count,1-processed)


    async def test_nonliteral_worker_state_or_result(self):
        class Fake:
            def __eq__(self,other):return True
            def __ne__(self,other):return False
        f=fixture();f["store"].claim_prepared.return_value=[{**JOB,"state":Fake()}]
        with self.assertRaises(ValueError):await run(**f)
        f["handler"].process.assert_not_awaited()
        f=fixture();f["handler"].process.return_value=Fake()
        self.assertEqual(await run(**f),report(1,0,1))

    async def test_review_write_failure_matches_reference_fallback(self):
        for authorized in (False,True):
            for fallback_fails in (False,True):
                with self.subTest(authorized=authorized,fallback_fails=fallback_fails):
                    f=fixture();store=f["store"];handler=f["handler"]
                    store.authorized_to_dispatch.return_value=authorized
                    handler.process.return_value="manual_review"
                    store.require_review.side_effect=[ConnectionError(),ConnectionError() if fallback_fails else None]
                    self.assertEqual(await run(**f),report(1,0,2))
                    claim=store.authorized_to_dispatch.call_args.args[1]
                    reason="provider_submission_outcome_unverified" if authorized else "lease_or_submission_state_changed"
                    self.assertEqual(store.require_review.await_args_list,[call("job-1",claim,reason),call("job-1",claim,"worker_execution_outcome_unknown")])
                    self.assertEqual(handler.process.await_count,int(authorized))
