"""offline request field contract."""
import json,unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.ing_client import IngConfig,create_ing_webpay_client,IngExplicitError,IngAmbiguousError
CONFIG=IngConfig("u_test","p_test",merchant_supplies_order_number=True,reverse_enabled=True)
PARAMS={"order_number":"order-1755000000000-abcdef123456","amount_minor":2499,"currency":"RON","description":"Sample digital service","return_url":"https://merchant.example.test/payments/return","client_id":"42"}
REG={"errorCode":"0","orderId":"o1","formUrl":"https://securepay-uat.ing.ro/mpi_uat/merchants/sample/payment_ro.html?mdOrder=o1"}
RECURRENCE=(datetime(2026,8,24,tzinfo=timezone.utc),datetime(2029,8,24,tzinfo=timezone.utc))
def fixture(data=REG):
    t=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(200,json.dumps(data).encode())))
    return create_ing_webpay_client(CONFIG,t),t
def fields(t):return {k:v[0] for k,v in parse_qs(t.request.call_args.kwargs["body"].decode(),keep_blank_values=True).items()}
class BasicPaymentTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_time_no_card_storage(self):
        c,t=fixture();await c.initiate(**PARAMS);v=fields(t)
        self.assertTrue(t.request.call_args.kwargs["url"].endswith("/register.do"))
        self.assertEqual(v["orderBundle"],"{}");self.assertEqual(json.loads(v["jsonParams"]),{"FORCE_3DS2":"true"})
        for k in ("recurrenceType","recurrenceStartDate","recurrenceEndDate","clientId"):self.assertNotIn(k,v)
    async def test_recurring_checkout(self):
        c,t=fixture();await c.initiate(**PARAMS,recurrence=RECURRENCE);v=fields(t);jp=json.loads(v["jsonParams"])
        self.assertEqual(jp["OrderType"],"msfunding");self.assertEqual(jp["3DSecureUsage"],"YES");self.assertNotIn("FORCE_3DS2",jp)
        self.assertEqual(v["recurrenceType"],"MANUAL");self.assertEqual(v["clientId"],"42")
        self.assertEqual((v["recurrenceStartDate"],v["recurrenceEndDate"]),("20260824","20290824"))
        await c.initiate(**PARAMS,reconciliation_id=PARAMS["order_number"])
        self.assertEqual(fields(t)["reconciliationId"],PARAMS["order_number"][-20:])
    async def test_preauth_exact_route_and_no_recurrence(self):
        c,t=fixture()
        self.assertEqual(await c.preauthorize(**PARAMS),{k:REG[k] for k in ("orderId","formUrl")})
        self.assertTrue(t.request.call_args.kwargs["url"].endswith("/registerPreAuth.do"))
        self.assertEqual(fields(t)["orderBundle"],"{}");self.assertEqual(json.loads(fields(t)["jsonParams"]),{"FORCE_3DS2":"true"})
        t.request.reset_mock()
        with self.assertRaises(IngExplicitError):await c.preauthorize(**PARAMS,recurrence=RECURRENCE)
        t.request.assert_not_awaited()
    async def test_capture_fields_and_explicit_rejection(self):
        c,t=fixture({"errorCode":"0"})
        for amount,expected in ((2499,"2499"),(None,"0")):
            await c.capture("ord-1",amount)
            self.assertTrue(t.request.call_args.kwargs["url"].endswith("/deposit.do"))
            self.assertEqual(fields(t),{"userName":"u_test","password":"p_test","orderId":"ord-1","amount":expected,"language":"ro"})
        t.request.return_value=HttpResponse(200,b'{"errorCode":"5","errorMessage":"Incorrect value"}')
        with self.assertRaises(IngExplicitError):await c.capture("ord-1")
    async def test_reverse_fields_and_outcome_classification(self):
        c,t=fixture({"errorCode":"0"});await c.reverse("ord-2")
        self.assertTrue(t.request.call_args.kwargs["url"].endswith("/reverse.do"));self.assertEqual(fields(t),{"userName":"u_test","password":"p_test","orderId":"ord-2"})
        t.request.return_value=HttpResponse(200,b'{"errorCode":"6","errorMessage":"Unregistered OrderId"}')
        with self.assertRaises(IngExplicitError):await c.reverse("ord-2")
        t.request.side_effect=TimeoutError()
        with self.assertRaises(IngAmbiguousError):await c.reverse("ord-2")
        t.request.reset_mock()
        with self.assertRaises(IngExplicitError):await c.reverse("../../etc/passwd")
        t.request.assert_not_awaited()
