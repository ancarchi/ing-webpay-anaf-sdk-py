"""Regression: missing evidence is not equivalent to explicitly invalid evidence."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.combined_evidence import CapturePorts,ensure_authorized_capture,verify_combined_ing_payment

ORDER={"accountScope":"account","externalOrderId":"bank-order","orderNumber":"ORDER-1","amountMinor":1500,"currency":"RON"}
EXTENDED={"orderNumber":"ORDER-1","orderStatus":2,"amountMinor":1500,"currency":"RON"}
BASIC={"ErrorCode":"0","OrderStatus":2,"OrderNumber":"ORDER-1","Amount":1500,"depositAmount":1500,"currency":"946"}

class DepositBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_missing_and_explicit_invalid(self):
        self.assertEqual(verify_combined_ing_payment({"expected":ORDER,"extended":EXTENDED,"basic":BASIC}),{"kind":"verified","captureEvidence":"basic"})
        for value in (None,False,"1500",0,1499):
            self.assertEqual(verify_combined_ing_payment({"expected":ORDER,"extended":{**EXTENDED,"depositAmountMinor":value},"basic":BASIC}),{"kind":"review_required","reason":"deposit_unverified"})
    async def test_explicit_null_cannot_authorize_capture(self):
        store=SimpleNamespace(begin=AsyncMock(return_value="started"),record_verified=AsyncMock(return_value=True),mark_unknown=AsyncMock())
        transport=SimpleNamespace(status=AsyncMock(return_value={**EXTENDED,"orderStatus":1,"depositAmountMinor":None}),capture=AsyncMock())
        self.assertEqual(await ensure_authorized_capture(ORDER,CapturePorts(AsyncMock(return_value=True),store,transport)),{"kind":"manual_review"})
        store.begin.assert_not_awaited();transport.capture.assert_not_awaited()
