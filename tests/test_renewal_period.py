"""Tests for renewal period."""
import asyncio,unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.renewal_period import renewal_period_fingerprint as fingerprint,reserve_recurring_period as reserve
COMMIT={"accountScope":"merchant:one","subscriptionId":"subscription-1","periodStart":"2026-11-01","periodEnd":"2026-12-01","amountMinor":12100,"currency":"RON","consentVersion":"consent-1"}
def record(**patch): return {"reservationId":"r1","fingerprint":fingerprint(COMMIT),"status":"reserved",**patch}
def store(result): return SimpleNamespace(claim=AsyncMock(return_value=result),mark_unknown=AsyncMock())
class RenewalTests(unittest.IsolatedAsyncioTestCase):
    def test_fingerprint(self):
        v=fingerprint(COMMIT)
        self.assertEqual(len(v),64)
        self.assertEqual(v,fingerprint(dict(COMMIT)))
        for patch in [{"amountMinor":12101},{"consentVersion":"consent-2"}]:
            self.assertNotEqual(v,fingerprint({**COMMIT,**patch}))
    async def test_single_claim(self):
        current=None
        async def claim(i):
            nonlocal current
            if current is not None: return {"kind":"existing","reservation":current}
            current=record(fingerprint=i["fingerprint"])
            return {"kind":"claimed","reservation":current}
        s=SimpleNamespace(claim=claim,mark_unknown=AsyncMock())
        a,b=await asyncio.gather(reserve(s,COMMIT),reserve(s,COMMIT))
        self.assertEqual({a["kind"],b["kind"]},{"claimed","existing"})
    async def test_changed_price(self):
        s=store({"kind":"existing","reservation":record()})
        self.assertEqual(await reserve(s,{**COMMIT,"amountMinor":100}),{"kind":"manual_review"})
        s.mark_unknown.assert_awaited_once_with("r1","renewal_economic_commitment_mismatch")
    async def test_existing_and_unknown(self):
        for state in ("settled","manual_review"):
            s=store({"kind":"existing","reservation":record(status=state)})
            self.assertEqual(await reserve(s,COMMIT),{"kind":"existing","reservationId":"r1","status":state})
        self.assertEqual(await reserve(store({"kind":"unknown","reservation":record()}),COMMIT),{"kind":"manual_review"})
    async def test_invalid_before_claim(self):
        s=store(None)
        for patch in [{"accountScope":""},{"subscriptionId":"bad id"},{"consentVersion":""},{"amountMinor":0},{"amountMinor":.1},{"currency":"USD"},{"periodStart":"bad"},{"periodEnd":"bad"},{"periodStart":"2026-99-99"},{"periodEnd":"2026-99-99"},{"periodStart":"2026-02-30"},{"periodEnd":"2026-11-31"},{"periodEnd":"2026-11-01"}]:
            with self.subTest(patch=patch),self.assertRaises(ValueError): await reserve(s,{**COMMIT,**patch})
        s.claim.assert_not_awaited()
    async def test_bad_receipt(self):
        s=store({"kind":"ineligible","reason":"revoked"})
        self.assertEqual(await reserve(s,COMMIT),{"kind":"ineligible","reason":"revoked"})
        for rec in (None,record(reservationId=""),record(reservationId=123),record(status="unknown")):
            s.claim.return_value={"kind":"claimed","reservation":rec}
            self.assertEqual(await reserve(s,COMMIT),{"kind":"manual_review"})
        s.claim.return_value={"kind":"claimed","reservation":record(status="settled")}
        self.assertEqual(await reserve(s,COMMIT),{"kind":"manual_review"})
        s.mark_unknown.assert_awaited_once_with("r1","invalid_new_renewal_claim_state")


    async def test_nonliteral_commitment_and_claim_receipt(self):
        class Fake:
            def __eq__(self,other):return True
            def __ne__(self,other):return False
        s=store(None)
        with self.assertRaises(ValueError):await reserve(s,{**COMMIT,"currency":Fake()})
        s.claim.assert_not_awaited()
        s.claim.return_value={"kind":"claimed","reservation":record(fingerprint=Fake())}
        self.assertEqual(await reserve(s,COMMIT),{"kind":"manual_review"})
        s.mark_unknown.assert_awaited_once_with("r1","renewal_economic_commitment_mismatch")
