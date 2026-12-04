"""Tests for fiscal attempt reaper."""
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_attempt_reaper import reap_expired_fiscal_attempts

NOW=datetime(2026,11,23,12,tzinfo=timezone.utc)
def row(id,state,risk=False): return {"attemptId":id,"state":state,"riskAuthorized":risk}
class ReaperTests(unittest.IsolatedAsyncioTestCase):
    async def test_expiry_never_implies_post_not_sent(self):
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[row("a1","prepared"),row("a2","prepared",True),row("a3","call_started"),row("a4","call_started",True)]),transition=AsyncMock(return_value=True))
        self.assertEqual(await reap_expired_fiscal_attempts(s,now=NOW),{"inspected":4,"transitioned":4,"unchanged":0})
        self.assertEqual([c.args[0]["next"] for c in s.transition.call_args_list],["not_sent","needs_operator","uncertain","uncertain"])
    async def test_cas_race(self):
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[row("a","call_started")]),transition=AsyncMock(return_value=False))
        self.assertEqual(await reap_expired_fiscal_attempts(s,now=NOW),{"inspected":1,"transitioned":0,"unchanged":1})
    async def test_bounded_batch(self):
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[row("a","prepared")]*2),transition=AsyncMock())
        with self.assertRaises(ValueError): await reap_expired_fiscal_attempts(s,now=NOW,limit=1)
        s.transition.assert_not_awaited()

    async def test_invalid_or_duplicate_batch_rejected_before_writes(self):
        class Pretend:
            def __eq__(self,other):return True
        for batch in ([row("a","prepared"),row("a","call_started")],[row("a","prepared"),row("b",Pretend())],[row("a","prepared"),None]):
            s=SimpleNamespace(list_expired=AsyncMock(return_value=batch),transition=AsyncMock())
            with self.assertRaises(ValueError):await reap_expired_fiscal_attempts(s,now=NOW)
            s.transition.assert_not_awaited()

    async def test_later_row_cannot_change_during_transition(self):
        first,second=row("a","prepared"),row("b","call_started")
        batch=[first,second]
        async def change(request):
            second.update(attemptId="foreign",state="prepared")
            batch.clear()
            return True
        s=SimpleNamespace(list_expired=AsyncMock(return_value=batch),transition=AsyncMock(side_effect=change))
        self.assertEqual(await reap_expired_fiscal_attempts(s,now=NOW),{"inspected":2,"transitioned":2,"unchanged":0})
        self.assertEqual(s.transition.call_args_list[1].args[0]["attemptId"],"b")
        self.assertEqual(s.transition.call_args_list[1].args[0]["next"],"uncertain")

    async def test_truthy_acknowledgement_is_not_commit(self):
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[row("a","prepared")]),transition=AsyncMock(return_value=1))
        self.assertEqual(await reap_expired_fiscal_attempts(s,now=NOW),{"inspected":1,"transitioned":0,"unchanged":1})

    async def test_reaper_normalizes_clock_before_read_and_rejects_invalid_zone(self):
        from datetime import timedelta,tzinfo
        class InvalidZone(tzinfo):
            def utcoffset(self,dt):
                raise RuntimeError("invalid synthetic offset")
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[]),transition=AsyncMock())
        with self.assertRaises(ValueError):
            await reap_expired_fiscal_attempts(s,now=NOW.replace(tzinfo=InvalidZone()))
        s.list_expired.assert_not_awaited()
        s.transition.assert_not_awaited()
        local=NOW.astimezone(timezone(timedelta(hours=2)))
        self.assertEqual(await reap_expired_fiscal_attempts(s,now=local),{"inspected":0,"transitioned":0,"unchanged":0})
        s.list_expired.assert_awaited_once_with(100,NOW)
        self.assertIs(s.list_expired.call_args.args[1].tzinfo,timezone.utc)
