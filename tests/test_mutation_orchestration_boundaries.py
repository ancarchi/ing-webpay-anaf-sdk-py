"""Exact orchestration, time and persistence boundaries; synthetic ports only."""
import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from ing_anaf_sdk.submission_worker import run_fiscal_submission_batch
from ing_anaf_sdk.fiscal_attempt_reaper import reap_expired_fiscal_attempts
from ing_anaf_sdk.stale_attempt_reconciler import (
    StaleAttemptReconcilerDeps, reconcile_stale_attempts,
)
from ing_anaf_sdk.fiscal_retry_approval import (
    FiscalReviewRequired, request_fiscal_retry, approve_fiscal_retry, consume_fiscal_retry,
)
from ing_anaf_sdk.renewal_period import renewal_period_fingerprint, reserve_recurring_period
from ing_anaf_sdk.payment_initiation import (
    PaymentInitiationDependencies, initiate_payment_session,
)

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
MAX_SAFE = 9007199254740991
DIGEST = hashlib.sha256(b"synthetic").hexdigest()


class WorkerMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_batch_lease_and_dispatch_options(self):
        for size, lease in ((1, 1000), (100, 3600000)):
            store = SimpleNamespace(
                claim_prepared=AsyncMock(return_value=[{
                    "jobId": "j" * 128, "submissionId": "s" * 128,
                    "issuerCui": "1" * 12, "state": "prepared",
                }]),
                authorized_to_dispatch=AsyncMock(return_value=True),
                require_review=AsyncMock(),
            )
            handler = SimpleNamespace(process=AsyncMock(return_value="accepted"))
            result = await run_fiscal_submission_batch(
                enabled=True, store=store, handler=handler, now=NOW,
                worker_id="w" * 128, batch_size=size, lease_ms=lease,
            )
            self.assertEqual(result, {"claimed": 1, "processed": 1, "reviewRequired": 0})
            claim = store.claim_prepared.call_args.args[0]
            self.assertEqual(claim["maxCount"], size)
            self.assertEqual(claim["now"], NOW)
            self.assertEqual(claim["leaseUntil"], NOW + timedelta(milliseconds=lease))
            self.assertTrue(claim["claimId"].startswith("w" * 128 + ":"))
            store.authorized_to_dispatch.assert_awaited_once_with("j" * 128, claim["claimId"])
            self.assertEqual(handler.process.call_args.args[1], claim["claimId"])
            store.require_review.assert_not_awaited()
        store.claim_prepared.reset_mock()
        for options in ({"batch_size": 0}, {"batch_size": 101}, {"lease_ms": 999},
                        {"lease_ms": 3600001}, {"worker_id": "w" * 129}):
            with self.assertRaises(ValueError):
                await run_fiscal_submission_batch(**{
                    "enabled": True, "store": store, "handler": handler,
                    "now": NOW, "worker_id": "w", **options,
                })
        store.claim_prepared.assert_not_awaited()

    async def test_exact_capacity_and_authorization_barrier(self):
        jobs = [{"jobId": f"job-{i}", "submissionId": f"sub-{i}",
                 "issuerCui": "12", "state": "prepared"} for i in range(100)]
        store = SimpleNamespace(
            claim_prepared=AsyncMock(return_value=jobs),
            authorized_to_dispatch=AsyncMock(return_value=1),
            require_review=AsyncMock(),
        )
        handler = SimpleNamespace(process=AsyncMock(return_value="accepted"))
        args = dict(enabled=True, store=store, handler=handler, now=NOW,
                    worker_id="w", batch_size=100)
        self.assertEqual(await run_fiscal_submission_batch(**args),
                         {"claimed": 100, "processed": 0, "reviewRequired": 100})
        self.assertEqual(store.require_review.await_count, 100)
        handler.process.assert_not_awaited()
        store.authorized_to_dispatch.reset_mock()
        store.claim_prepared.return_value = jobs + [{**jobs[0], "jobId": "overflow", "submissionId": "overflow"}]
        with self.assertRaises(ValueError):
            await run_fiscal_submission_batch(**args)
        store.authorized_to_dispatch.assert_not_awaited()
        handler.process.assert_not_awaited()


class ReaperMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_reaper_capacity_and_literal_transitions(self):
        for limit in (1, 1000):
            rows = [{"attemptId": "a" * 128, "state": "prepared", "riskAuthorized": False}]
            store = SimpleNamespace(list_expired=AsyncMock(return_value=rows),
                                    transition=AsyncMock(return_value=True))
            self.assertEqual(await reap_expired_fiscal_attempts(store, now=NOW, limit=limit),
                             {"inspected": 1, "transitioned": 1, "unchanged": 0})
            store.list_expired.assert_awaited_once_with(limit, NOW)
            store.transition.assert_awaited_once_with({
                "attemptId": "a" * 128, "expectedState": "prepared",
                "riskAuthorized": False, "next": "not_sent",
                "reason": "expired_without_confirmed_provider_outcome",
            })
        for limit in (0, 1001, True):
            with self.assertRaises(ValueError):
                await reap_expired_fiscal_attempts(store, now=NOW, limit=limit)
        store.list_expired.return_value = [
            {"attemptId": "a", "state": "prepared", "riskAuthorized": True},
            {"attemptId": "b", "state": "call_started", "riskAuthorized": False},
            {"attemptId": "c", "state": "call_started", "riskAuthorized": True},
        ]
        store.transition.reset_mock()
        store.transition.side_effect = [True, 1, False]
        self.assertEqual(await reap_expired_fiscal_attempts(store, now=NOW),
                         {"inspected": 3, "transitioned": 1, "unchanged": 2})
        self.assertEqual([x.args[0]["next"] for x in store.transition.call_args_list],
                         ["needs_operator", "uncertain", "uncertain"])


class ReconciliationMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_age_thresholds_and_millisecond_units(self):
        check, manual = 1000, 2000
        rows = [{"attemptId": name, "provider": "p", "status": "awaiting_payment",
                 "createdAt": NOW - timedelta(milliseconds=age)}
                for name, age in (("too-new", 999), ("check", 1000), ("before-manual", 1999), ("manual", 2000))]
        store = SimpleNamespace(list_stale=AsyncMock(return_value=rows),
                                release=AsyncMock(return_value=True),
                                escalate=AsyncMock(return_value=True))
        read = AsyncMock(return_value="unknown")
        alert = AsyncMock()
        deps = StaleAttemptReconcilerDeps(store, {"p": {"readState": read}},
                  lambda: NOW, alert, check_after_ms=check, manual_review_after_ms=manual,
                  limit=1000, provider_timeout_ms=60000)
        self.assertEqual(await reconcile_stale_attempts(deps), {
            "examined": 3, "released": 0, "escalated": 1, "left": 2,
            "raceLost": 0, "errors": 0, "alertFailures": 0, "aborted": False,
        })
        store.list_stale.assert_awaited_once_with({"olderThan": NOW - timedelta(milliseconds=1000), "limit": 1000})
        self.assertEqual(read.await_count, 3)
        store.release.assert_not_awaited()
        store.escalate.assert_awaited_once_with("manual", "provider_state_unknown")
        alert.assert_awaited_once_with({"attemptId": "manual", "provider": "p", "ageMs": 2000.0, "reason": "provider_state_unknown"})

    async def test_literal_release_ack_and_minimum_configuration(self):
        row = {"attemptId": "a", "provider": "p", "status": "processing", "createdAt": NOW - timedelta(seconds=1)}
        store = SimpleNamespace(list_stale=AsyncMock(return_value=[row]),
                                release=AsyncMock(return_value=1), escalate=AsyncMock())
        # Use a non-minimal real provider timeout to avoid scheduler-dependent failures.
        deps = StaleAttemptReconcilerDeps(store, {"p": {"readState": AsyncMock(return_value="closed")}},
                  lambda: NOW, AsyncMock(), check_after_ms=1, manual_review_after_ms=1,
                  limit=1, provider_timeout_ms=60000)
        result = await reconcile_stale_attempts(deps)
        self.assertEqual(result["raceLost"], 1)
        self.assertEqual(result["released"], 0)
        store.release.assert_awaited_once_with("a", "processing")
        store.escalate.assert_not_awaited()


class RenewalMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_commitment_and_reservation_boundaries(self):
        for size, amount in ((1, 1), (128, MAX_SAFE)):
            data = {"accountScope": "a" * size, "subscriptionId": "s" * size,
                    "periodStart": "2026-01-01", "periodEnd": "2026-01-02",
                    "amountMinor": amount, "currency": "EUR", "consentVersion": "v" * size}
            canonical = ["recurring-renewal:v1", data["accountScope"], data["subscriptionId"],
                         data["periodStart"], data["periodEnd"], amount, "EUR", data["consentVersion"]]
            expected = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(renewal_period_fingerprint(data), expected)
            store = SimpleNamespace(claim=AsyncMock(return_value={"kind": "claimed", "reservation": {
                "reservationId": "r" * size, "status": "reserved", "fingerprint": expected}}),
                mark_unknown=AsyncMock())
            self.assertEqual(await reserve_recurring_period(store, data),
                             {"kind": "claimed", "reservationId": "r" * size, "fingerprint": expected})
            store.claim.assert_awaited_once_with({**data, "fingerprint": expected})
            store.mark_unknown.assert_not_awaited()
        for changes in ({"amountMinor": 0}, {"amountMinor": MAX_SAFE + 1},
                        {"accountScope": "a" * 129}, {"periodEnd": data["periodStart"]}):
            with self.assertRaises(ValueError):
                renewal_period_fingerprint({**data, **changes})


class RetryMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    def decision(self, **changes):
        return {"decisionId": "d", "attemptId": "a", "requestedBy": "operator",
                "evidenceSha256": DIGEST, "requestedAt": NOW,
                "expiresAt": NOW + timedelta(seconds=1), "revision": MAX_SAFE,
                "state": "pending", **changes}

    async def test_exact_justification_and_independent_approval_window(self):
        store = SimpleNamespace(
            read_source=AsyncMock(return_value={"attemptId": "a", "xmlSha256": DIGEST, "state": "uncertain"}),
            request=AsyncMock(return_value=self.decision()),
            read_decision=AsyncMock(return_value=self.decision()),
            current_evidence_digest=AsyncMock(return_value=DIGEST),
            approve=AsyncMock(return_value=True),
        )
        for justification in ("x" * 12, "x" * 2000):
            self.assertEqual(await request_fiscal_retry(store, attempt_id="a", operator_id="operator",
                             justification=justification, acknowledges_duplicate_risk=True), self.decision())
            self.assertEqual(store.request.call_args.args[0]["justification"], justification)
        store.read_source.reset_mock()
        for justification in ("x" * 11, "x" * 2001):
            with self.assertRaises(FiscalReviewRequired):
                await request_fiscal_retry(store, attempt_id="a", operator_id="operator",
                                           justification=justification, acknowledges_duplicate_risk=True)
        store.read_source.assert_not_awaited()
        self.assertTrue(await approve_fiscal_retry(store, decision_id="d", approver_id="approver", now=NOW))
        store.approve.assert_awaited_once_with({"decisionId": "d", "expectedRevision": MAX_SAFE,
                                               "expectedEvidenceSha256": DIGEST, "approverId": "approver"})
        for instant in (NOW - timedelta(microseconds=1), NOW + timedelta(seconds=1)):
            with self.assertRaises(FiscalReviewRequired):
                await approve_fiscal_retry(store, decision_id="d", approver_id="approver", now=instant)
        store.approve.assert_awaited_once()

    async def test_exact_original_archive_and_digest_binding(self):
        for size, key, issuer in ((1, "k", "12"), (5000000, "k" * 1024, "1" * 12)):
            payload = b"x" * size
            row = {"newAttemptId": "a" * 128, "issuerCui": issuer, "archiveKey": key,
                   "xmlSha256": hashlib.sha256(payload).hexdigest()}
            store = SimpleNamespace(consume=AsyncMock(return_value=row))
            read = AsyncMock(return_value=payload)
            self.assertEqual(await consume_fiscal_retry(store, decision_id="d", operator_id="o", read_archive=read), row)
            store.consume.assert_awaited_once_with("d", "o")
            read.assert_awaited_once_with(key)
            read.return_value = b"y" * size
            with self.assertRaises(FiscalReviewRequired):
                await consume_fiscal_retry(store, decision_id="d", operator_id="o", read_archive=read)
        overflow = b"x" * 5000001
        store.consume.return_value = {**row, "xmlSha256": hashlib.sha256(overflow).hexdigest()}
        read.return_value = overflow
        with self.assertRaises(FiscalReviewRequired):
            await consume_fiscal_retry(store, decision_id="d", operator_id="o", read_archive=read)


class PaymentMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_creation_age_and_no_automatic_replay(self):
        for seconds, expected in ((59.999, "initiation_in_progress"), (60, "manual_review")):
            create = AsyncMock()
            request = {"orderId": "o" * 128, "liveKey": "l" * 128, "provider": "p",
                       "amountMinor": MAX_SAFE, "currency": "EUR", "createSession": create}
            row = {k: v for k, v in request.items() if k != "createSession"}
            row.update(attemptId="a", attemptRef="ref", status="awaiting_payment",
                       createdAt=NOW - timedelta(seconds=seconds), providerOrderId=None, checkoutUrl=None)
            store = SimpleNamespace(reserve=AsyncMock(return_value={"kind": "existing", "session": row}),
                                    mark_manual_review=AsyncMock(), complete=AsyncMock(), close=AsyncMock())
            deps = PaymentInitiationDependencies(store, {"p": {"replayableCreate": False}},
                        lambda _: True, now=lambda: NOW, new_attempt_ref=lambda: "r")
            self.assertEqual(await initiate_payment_session(deps, request), {"kind": expected})
            create.assert_not_awaited()
            store.complete.assert_not_awaited()
            store.close.assert_not_awaited()
            if seconds == 60:
                store.mark_manual_review.assert_awaited_once_with({"attemptId": "a", "reason": "unresolved_creation_lease"})
            else:
                store.mark_manual_review.assert_not_awaited()

    async def test_four_reservation_retry_cap(self):
        create = AsyncMock()
        request = {"orderId": "o", "liveKey": "l", "provider": "p",
                   "amountMinor": 1, "currency": "RON", "createSession": create}
        row = {k: v for k, v in request.items() if k != "createSession"}
        row.update(attemptId="a", attemptRef="ref", status="awaiting_payment", createdAt=NOW,
                   providerOrderId="existing", checkoutUrl="https://example.test/checkout")
        store = SimpleNamespace(reserve=AsyncMock(return_value={"kind": "existing", "session": row}),
                                close=AsyncMock(return_value=True), complete=AsyncMock(), mark_manual_review=AsyncMock())
        state = AsyncMock(return_value="closed")
        deps = PaymentInitiationDependencies(store, {"p": {"readState": state}},
                    lambda _: True, now=lambda: NOW, new_attempt_ref=lambda: "r")
        self.assertEqual(await initiate_payment_session(deps, request), {"kind": "initiation_in_progress"})
        self.assertEqual(store.reserve.await_count, 4)
        self.assertEqual(store.close.await_count, 4)
        self.assertEqual(state.await_count, 4)
        create.assert_not_awaited()
        store.complete.assert_not_awaited()
