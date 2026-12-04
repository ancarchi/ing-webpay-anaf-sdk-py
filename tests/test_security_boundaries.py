"""cross-module adversarial trust boundaries."""
import unittest,os,json
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from ing_anaf_sdk.anaf_header import parse_anaf_header
from ing_anaf_sdk.anaf_timeout import anaf_timeout_ms
from ing_anaf_sdk.financial_audit_chain import create_financial_audit_chain,AUDIT_GENESIS_DIGEST
from ing_anaf_sdk.fiscal_attempt_reaper import reap_expired_fiscal_attempts
from ing_anaf_sdk.fiscal_buyer import validate_fiscal_buyer
from ing_anaf_sdk.fiscal_late_response import reconcile_fiscal_late_response
from ing_anaf_sdk.fiscal_deadline import calculate_fiscal_due_date
from ing_anaf_sdk.ing_client import IngConfig,create_ing_webpay_client,IngAmbiguousError
from ing_anaf_sdk.anaf_client import AnafConfig,create_anaf_client,AnafAmbiguousError
from ing_anaf_sdk.http_transport import HttpResponse
class SecurityBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_header_and_timeout(self):
        for raw in (None,123,'<header x="'+"a"*65536+'"/>'):self.assertIsNone(parse_anaf_header(raw))
        for raw in ("-1","0","Infinity","NaN","invalid"):
            with patch.dict(os.environ,{"ANAF_TIMEOUT_MS":raw}):self.assertEqual(anaf_timeout_ms(),30000)
        with patch.dict(os.environ,{"ANAF_TIMEOUT_MS":"125"}):self.assertEqual(anaf_timeout_ms(),125)
    def test_audit_detail_shapes(self):
        chain=create_financial_audit_chain(bytes([7])*32)
        base={"sequence":1,"operationId":"op","actorId":"actor","kind":"payment","ledgerKinds":["payment"]}
        for raw in ("abc",42,["amount"],None):
            with self.assertRaises((ValueError,TypeError)):chain.sign({**base,"details":raw},AUDIT_GENESIS_DIGEST)
    async def test_invalid_reaper_options(self):
        s=SimpleNamespace(list_expired=AsyncMock(return_value=[]),transition=AsyncMock(return_value=True))
        for limit in (-1,0,1001,1.5,float("nan")):
            with self.assertRaises(ValueError):await reap_expired_fiscal_attempts(s,now=datetime.now(timezone.utc),limit=limit)
        s.list_expired.assert_not_awaited();s.transition.assert_not_awaited()
    def test_buyer_fields_and_calendar(self):
        raw={"type":"company","name":"Synthetic Company","companyCui":"12345674","street":"Example","city":"Cluj","county":"CJ"}
        for field in ("name","street","city","county"):
            self.assertEqual(validate_fiscal_buyer({**raw,field:123}),{"kind":"invalid","fields":["profile"]})
        for date in ("2026-2-01","2026-02-30","2026-01-01T00:00:00Z","invalid"):
            with self.assertRaises(ValueError):calculate_fiscal_due_date(issue_date=date,days=1,basis="calendar")
    async def test_invalid_late_receipt_ids(self):
        s=SimpleNamespace(read_attempt=AsyncMock(return_value=None),reconcile=AsyncMock(return_value=False),record_incident=AsyncMock(return_value=False))
        t=SimpleNamespace(original_receipt=AsyncMock(return_value={"kind":"unavailable"}))
        for id in ("","../attempt","a b","a"*129):
            self.assertEqual(await reconcile_fiscal_late_response(attempt_id=id,store=s,transport=t),{"kind":"manual_review","reason":"invalid_attempt_id"})
        s.read_attempt.assert_not_awaited();t.original_receipt.assert_not_awaited()
    async def test_hostile_checkout(self):
        data={"errorCode":"0","orderId":"synthetic","formUrl":"https://attacker.example.test/pay?mdOrder=synthetic"}
        t=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(200,json.dumps(data).encode())))
        c=create_ing_webpay_client(IngConfig("synthetic","synthetic",merchant_supplies_order_number=True),t)
        with self.assertRaises(IngAmbiguousError):await c.initiate(order_number="synthetic",amount_minor=100,currency="RON",description="Example",return_url="https://merchant.example.test/return")
        t.request.assert_awaited_once()
    async def test_nested_fake_upload_receipt(self):
        t=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(200,b'<wrapper><header ExecutionStatus="0" index_incarcare="123"/></wrapper>')))
        c=create_anaf_client(AnafConfig("synthetic","12345674"),t)
        with self.assertRaises(AnafAmbiguousError):await c.upload('<Invoice xmlns="urn:synthetic"/>',"UBL",False)
        t.request.assert_awaited_once()
