"""Offline transport contracts. No bank network calls."""
import asyncio
from datetime import datetime, timezone
import json
import unittest
from urllib.parse import parse_qs
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.ing_client import IngConfig, IngExplicitError, IngAmbiguousError, create_ing_webpay_client, mandate_end_date, format_ing_date


class Transport:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def reply(data, status=200):
    return HttpResponse(status,json.dumps(data).encode())


class IngClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = IngConfig("synthetic-user","synthetic-password",merchant_supplies_order_number=True,reverse_enabled=True)
        self.params = dict(order_number="synthetic-order",amount_minor=1234,currency="RON",
                           description="Synthetic test",return_url="https://example.com/result")
        self.registration = {"errorCode":"0","orderId":"synthetic-id","formUrl":"https://securepay-uat.ing.ro/mpi_uat/merchants/test/payment_ro.html?mdOrder=synthetic-id"}

    async def test_basic_and_preauth(self):
        t=Transport(reply(self.registration))
        c=create_ing_webpay_client(self.config,t)
        for call, endpoint in ((c.initiate,"register.do"),(c.preauthorize,"registerPreAuth.do")):
            self.assertEqual((await call(**self.params))["orderId"],"synthetic-id")
            request=t.calls[-1]
            self.assertTrue(request["url"].endswith("/"+endpoint))
            self.assertEqual(request["method"],"POST")
            fields=parse_qs(request["body"].decode())
            self.assertEqual(fields["amount"],["1234"])
            self.assertEqual(fields["currency"],["946"])
            self.assertEqual(json.loads(fields["jsonParams"][0]),{"FORCE_3DS2":"true"})
            self.assertNotIn("recurrenceType",fields)

    async def test_recurrence(self):
        t=Transport(reply(self.registration))
        c=create_ing_webpay_client(self.config,t)
        await c.initiate(**self.params,client_id="client",recurrence=(datetime(2026,1,1,tzinfo=timezone.utc),datetime(2029,1,1,tzinfo=timezone.utc)),reconciliation_id="a"*30)
        fields=parse_qs(t.calls[-1]["body"].decode())
        self.assertEqual(fields["recurrenceType"],["MANUAL"])
        self.assertEqual(fields["recurrenceStartDate"],["20260101"])
        self.assertEqual(fields["reconciliationId"],["a"*20])
        await c.charge_with_binding(order_number="synthetic-order",amount_minor=1234,currency="RON",binding_id="binding",recurrence_id="recurrence")
        self.assertTrue(t.calls[-1]["url"].endswith("/oneStepPaymentWithBinding.do"))
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["bindId"],["binding"])

    async def test_mutating_operations(self):
        t=Transport(reply({"errorCode":0}))
        c=create_ing_webpay_client(self.config,t)
        await c.capture("synthetic-id")
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["amount"],["0"])
        await c.reverse("synthetic-id")
        self.assertTrue(t.calls[-1]["url"].endswith("/reverse.do"))
        await c.unbind_card("binding")
        self.assertTrue(t.calls[-1]["url"].endswith("/unBindCard.do"))

    async def test_status_evidence(self):
        t=Transport(reply({"orderStatus":2,"orderNumber":"synthetic-order","amount":1234,"depositAmount":1234,"currency":"946","bindingInfo":{"bindingId":"binding","clientId":"client"}}))
        c=create_ing_webpay_client(self.config,t)
        result=await c.status("synthetic-id")
        self.assertEqual(result["depositAmountMinor"],1234)
        self.assertEqual(result["currency"],"RON")
        self.assertEqual(result["bindingId"],"binding")
        t.response=reply({"orderStatus":2,"OrderStatus":3})
        with self.assertRaises(IngAmbiguousError):
            await c.status("synthetic-id")
        t.response=reply({"bindingInfo":{"bindingId":"a"},"BindingId":"b"})
        with self.assertRaises(IngAmbiguousError):
            await c.status("synthetic-id")

    async def test_rejections_and_ambiguity(self):
        t=Transport(reply({"errorCode":"7"}))
        c=create_ing_webpay_client(self.config,t)
        with self.assertRaises(IngExplicitError) as raised:
            await c.initiate(**self.params)
        self.assertTrue(raised.exception.retryable)
        for response in (reply({}),reply({"errorCode":0},500),reply({"errorCode":0,"ErrorCode":7}),
                         HttpResponse(200,b'{"errorCode":0,"errorCode":7}'),HttpResponse(200,b"\xff"),
                         HttpResponse(302,b"{}",True),HttpResponse(200,b" "*262145),
                         reply(self.registration|{"formUrl":"https://example.com/payment_ro.html?mdOrder=synthetic-id"}),
                         reply(self.registration|{"formUrl":self.registration["formUrl"]+"&mdOrder=synthetic-id"})):
            t.response=response
            with self.assertRaises(IngAmbiguousError):
                await c.initiate(**self.params)

    async def test_local_fail_closed(self):
        t=Transport(reply(self.registration))
        c=create_ing_webpay_client(self.config,t)
        for patch in ({"amount_minor":True},{"amount_minor":0},{"currency":"USD"},{"order_number":"../invalid"},{"return_url":"http://example.com"},{"description":"bad\n"}):
            with self.assertRaises(IngExplicitError):
                await c.initiate(**(self.params|patch))
        with self.assertRaises(IngExplicitError):
            await create_ing_webpay_client(IngConfig("user","password"),t).initiate(**self.params)
        with self.assertRaises(IngExplicitError):
            await create_ing_webpay_client(IngConfig("user","password"),t).reverse("synthetic-id")
        self.assertEqual(t.calls,[])

    async def test_deadline(self):
        class Slow:
            async def request(self,**kwargs):
                await asyncio.sleep(1)
        c=create_ing_webpay_client(IngConfig("user","password",timeout_ms=1,merchant_supplies_order_number=True),Slow())
        with self.assertRaises(IngAmbiguousError):
            await c.initiate(**self.params)

    def test_utc_mandate(self):
        d=datetime(2024,2,29,12,tzinfo=timezone.utc)
        self.assertEqual(format_ing_date(d),"20240229")
        self.assertEqual(format_ing_date(mandate_end_date(d)),"20270301")


# Additional provider contract cases (no real provider I/O).
from dataclasses import replace,FrozenInstanceError
from ing_anaf_sdk.ing_client import config_from_environment,currency_from_code,DEFAULT_ING_TIMEOUT_MS
from ing_anaf_sdk.payment_status import payment_verdict,order_status_label,classify_payment_outcome
from ing_anaf_sdk.strict_json import parse_strict_provider_json

class IngCanonicalBoundaryTests(unittest.IsolatedAsyncioTestCase):
    setUp = IngClientTests.setUp
    def test_environment_permissions_and_status_matrix(self):
        base={"ING_API_USER":" user ","ING_API_PASSWORD":" password "}
        defaults=config_from_environment(base)
        self.assertEqual((defaults.user_name,defaults.password),("user","password"))
        for raw in ({},{"ING_API_USER":"u"}):
            with self.assertRaisesRegex(ValueError,"merchant credentials are missing"):config_from_environment(raw)
        for env in ("prod","production","LIVE",""):
            self.assertFalse(config_from_environment({**base,"ING_ENV":env}).production)
        for timeout in ("0","-1","Infinity","invalid"):
            self.assertEqual(config_from_environment({**base,"ING_TIMEOUT_MS":timeout}).timeout_ms,DEFAULT_ING_TIMEOUT_MS)
        c=config_from_environment({**base,"ING_ENV":"live","ING_TIMEOUT_MS":"42","ING_REVERSE_ENABLED":"true","ING_MERCHANT_ORDER_NUMBER_ENABLED":"true"})
        self.assertEqual((c.production,c.timeout_ms,c.reverse_enabled,c.merchant_supplies_order_number),(True,42,True,True))
        c=config_from_environment({**base,"ING_REVERSE_ENABLED":"false","ING_MERCHANT_ORDER_NUMBER_ENABLED":"1"})
        self.assertFalse(c.reverse_enabled);self.assertFalse(c.merchant_supplies_order_number)
        for raw,result in ((None,None),("946","RON"),("978","EUR"),("999","999")):self.assertEqual(currency_from_code(raw),result)
        for value in (2,"2"):self.assertEqual(payment_verdict(value),"paid");self.assertEqual(classify_payment_outcome(value),"paid")
        for value in (0,1,3,4,5,6,99,None,"","2a",float("nan"),[2],{"valueOf":2},True):
            self.assertEqual(payment_verdict(value),"unpaid")
        for code in (3,4,6,"6"):self.assertEqual(classify_payment_outcome(code),"failed")
        for code in (0,1,5,7,42,None,"unknown",float("nan")):self.assertEqual(classify_payment_outcome(code),"pending")
        self.assertEqual(order_status_label("2"),"Authorized");self.assertEqual(order_status_label(1),"Preauthorized");self.assertEqual(order_status_label(42),"Unknown")
        for code in ("1","3","4","5","7","99"):self.assertEqual(IngExplicitError(code,"synthetic").retryable,code=="7")
    async def test_configuration_boundaries_and_pinned_route(self):
        t=Transport(reply({"errorCode":"0","OrderStatus":0}))
        with self.assertRaises(IngExplicitError):create_ing_webpay_client(replace(self.config,production=None),t)
        for patch in ({"user_name":""},{"password":""},{"timeout_ms":0},{"timeout_ms":60001},{"timeout_ms":1.5}):
            with self.assertRaises(IngExplicitError):await create_ing_webpay_client(replace(self.config,**patch),t).status("order")
        self.assertEqual(t.calls,[])
        c=create_ing_webpay_client(self.config,t)
        with self.assertRaises(FrozenInstanceError):self.config.production=True
        self.assertFalse(c.production);self.assertEqual(c.allowed_hosts,["securepay-uat.ing.ro"])
        await c.status("order");self.assertTrue(t.calls[-1]["url"].startswith("https://securepay-uat.ing.ro/"))
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["userName"],[self.config.user_name])
        live=create_ing_webpay_client(replace(self.config,production=True),t);await live.status("order")
        self.assertEqual(live.allowed_hosts,["securepay.ing.ro"]);self.assertTrue(t.calls[-1]["url"].startswith("https://securepay.ing.ro/"))
    async def test_normalization_and_ambiguous_economics(self):
        t=Transport(reply({"errorCode":0,"OrderStatus":"2","OrderNumber":"ORDER-9","amount":"100","recurrenceId":23,"bindingInfo":{"bindingId":"binding-1","clientId":"client-1"},"cardAuthInfo":{"pan":"****0437"}}))
        c=create_ing_webpay_client(self.config,t);v=await c.status("order")
        for k,val in {"orderStatus":2,"orderNumber":"ORDER-9","amountMinor":100,"recurrenceId":"23","bindingId":"binding-1","clientId":"client-1","maskedCard":"****0437"}.items():self.assertEqual(v[k],val)
        self.assertNotIn("depositAmountMinor",v)
        t.response=reply({"pan":"****1111","orderStatus":2,"amount":"9007199254740992"});v=await c.status("order")
        self.assertEqual(v["maskedCard"],"****1111");self.assertIsNone(v["amountMinor"])
        for raw in ({"amount":1200,"Amount":1300},{"bindingInfo":{"bindingId":"a"},"bindingId":"b"},{"bindingInfo":{"clientId":"a"},"BindingInfo":{"clientId":"b"}},{"cardAuthInfo":None},{"cardAuthInfo":[]},{"cardAuthInfo":123},{"depositAmount":None},{"depositAmount":"bad"}):
            t.response=reply({"errorCode":0,**raw})
            with self.assertRaises(IngAmbiguousError):await c.status("order")
    async def test_provider_errors_and_body_boundaries(self):
        t=Transport(reply({"errorCode":"3","errorMessage":"synthetic-sensitive-marker"}));c=create_ing_webpay_client(self.config,t)
        with self.assertRaises(IngExplicitError) as e:await c.status("order")
        self.assertEqual(e.exception.code,"3");self.assertNotIn("synthetic-sensitive-marker",str(e.exception))
        for raw in ({"errorCode":0,"ErrorCode":"1"},{"errorCode":True},{"errorCode":None},{"errorCode":{}},{"errorCode":"-1"},{"ErrorCode":-1},{"errorCode":0.5},{"errorCode":100000000},42,None,[]):
            t.response=reply(raw)
            with self.assertRaises(IngAmbiguousError):await c.status("order")
        for raw in (b"",b"\xff",b"x"*262145,b'{"errorCode":"3","error\\u0043ode":"0"}',b'{"bindingInfo":{"clientId":"a","clientId":"b"}}',b'{"extra":[{"x":1,"x":2}]}'):
            t.response=HttpResponse(200,raw)
            with self.assertRaises(IngAmbiguousError):await c.status("order")
        t.response=reply({"errorCode":"3"},500)
        with self.assertRaises(IngAmbiguousError):await c.status("order")
        t.response=HttpResponse(200,b'{"errorCode":0,"orderStatus":2}'.ljust(262144,b" "))
        self.assertEqual((await c.status("order"))["orderStatus"],2)
    async def test_hosted_and_callback_url_boundaries(self):
        t=Transport(reply(self.registration));c=create_ing_webpay_client(self.config,t)
        for url in ("invalid","http://merchant.example.test/return","https://user@merchant.example.test/return","https://:password@merchant.example.test/return","https://merchant.example.test/return#x"):
            with self.assertRaises(IngExplicitError):await c.initiate(**{**self.params,"return_url":url})
        for p in ({"description":""},{"description":"x"*256},{"description":"x\n"},{"order_number":"bad id"},{"amount_minor":1.5},{"recurrence":(None,datetime.now(timezone.utc))},{"recurrence":(datetime(2026,2,1,tzinfo=timezone.utc),datetime(2026,1,1,tzinfo=timezone.utc))}):
            with self.assertRaises(IngExplicitError):await c.initiate(**{**self.params,**p})
        self.assertEqual(t.calls,[])
        root=self.registration["formUrl"]
        for url in ("invalid",root.replace("securepay-uat.ing.ro","user@securepay-uat.ing.ro"),root.replace("securepay-uat.ing.ro",":password@securepay-uat.ing.ro"),root.replace("mpi_uat","mpi"),root.replace("payment_ro.html","other.html"),root.replace("mdOrder=synthetic-id","mdOrder=wrong"),root+"#x",root+"&extra=x",root+"x"*2049):
            t.response=reply({**self.registration,"formUrl":url})
            with self.assertRaises(IngAmbiguousError):await c.initiate(**self.params)
        t.response=reply({**self.registration,"formUrl":" "+root+" "});self.assertEqual((await c.initiate(**self.params))["formUrl"],root)
        for raw in ({"errorCode":0,"orderId":"synthetic-id"},{"errorCode":0,"formUrl":root},{"orderId":"synthetic-id","formUrl":root}):
            t.response=reply(raw)
            with self.assertRaises(IngAmbiguousError):await c.initiate(**self.params)
    async def test_binding_and_mutation_acknowledgement(self):
        t=Transport(reply({}));c=create_ing_webpay_client(self.config,t)
        for action in (lambda:c.capture("order"),lambda:c.reverse("order"),lambda:c.unbind_card("binding")):
            with self.assertRaises(IngAmbiguousError):await action()
        t.calls.clear();p={"order_number":"order","amount_minor":100,"currency":"RON","binding_id":"bind","recurrence_id":"rec"}
        for patch in ({"binding_id":""},{"binding_id":123},{"recurrence_id":"bad id"},{"recurrence_id":123},{"currency":"GBP"}):
            with self.assertRaises(IngExplicitError):await c.charge_with_binding(**{**p,**patch})
        for amount in (-1,1.5,True):
            with self.assertRaises(IngExplicitError):await c.capture("order",amount)
        with self.assertRaises(IngExplicitError):await c.unbind_card("bad id")
        self.assertEqual(t.calls,[])
        t.response=reply({"errorCode":0,"orderId":"../invalid"})
        with self.assertRaises(IngAmbiguousError):await c.charge_with_binding(**p)
        t.response=reply({"errorCode":0,"orderId":"order-2"});await c.charge_with_binding(**p)
        fields=parse_qs(t.calls[-1]["body"].decode())
        self.assertEqual(fields["bindId"],["bind"]);self.assertEqual(fields["createSubsequentRecurrentPayment"],["true"]);self.assertNotIn("bindingId",fields)
    def test_strict_json_grammar(self):
        for raw in ('"unterminated','{"a":1,}','{"a" 1}','[1 2]','[1,]','{"a":}',"["*66+"0"+"]"*66,"true false"):
            with self.assertRaises(ValueError):parse_strict_provider_json(raw)
        self.assertEqual(parse_strict_provider_json(' { "a" : [ {}, [], "escaped\\"quote", -1.25e2, true, null ] } '),{"a":[{},[],'escaped"quote',-125,True,None]})


    async def test_cancel_resistant_registration_remains_unknown(self):
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        cancelled=asyncio.Event();release=asyncio.Event();finished=asyncio.Event()
        async def resistant(**kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return reply(self.registration)
            finally:
                finished.set()
        transport=SimpleNamespace(request=AsyncMock(side_effect=resistant))
        client=create_ing_webpay_client(replace(self.config,timeout_ms=20),transport)
        try:
            with self.assertRaises(IngAmbiguousError):
                await asyncio.wait_for(client.initiate(**self.params),1)
            await asyncio.wait_for(cancelled.wait(),1)
        finally:
            release.set()
            await asyncio.wait_for(finished.wait(),1)
        transport.request.assert_awaited_once()


    async def test_config_snapshot_and_registration_runtime_types(self):
        cfg=IngConfig("original-user","original-pass",merchant_supplies_order_number=True)
        t=Transport(reply(self.registration))
        c=create_ing_webpay_client(cfg,t)
        object.__setattr__(cfg,"production",True)
        object.__setattr__(cfg,"user_name","foreign-user")
        object.__setattr__(cfg,"merchant_supplies_order_number",False)
        await c.initiate(**self.params)
        self.assertIn("securepay-uat.ing.ro",t.calls[-1]["url"])
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["userName"],["original-user"])
        t.calls.clear()
        for patch in ({"return_url":b"https://example.com"},{"client_id":"bad id"},{"reconciliation_id":123},{"reconciliation_id":"a\nb"},{"description":"\ud800"}):
            with self.assertRaises(IngExplicitError):
                await c.initiate(**{**self.params,**patch})
        self.assertEqual(t.calls,[])

    async def test_transport_response_types_are_checked_before_acknowledgement(self):
        from types import SimpleNamespace
        c=create_ing_webpay_client(self.config,Transport(reply({})))
        for raw in (SimpleNamespace(status=200,body=b'{"errorCode":0}',redirected=False),HttpResponse(200.0,b'{"errorCode":0}'),HttpResponse(200,bytearray(b'{"errorCode":0}')),HttpResponse(200,b'{"errorCode":0}',0)):
            c._transport.response=raw
            with self.assertRaises(IngAmbiguousError):await c.capture("order")

    async def test_currency_registry_cannot_be_mutated_by_consumer(self):
        from ing_anaf_sdk.ing_client import CURRENCY_CODES,currency_from_code
        with self.assertRaises(TypeError):
            CURRENCY_CODES["RON"]="978"
        self.assertEqual(currency_from_code("946"),"RON")
        self.assertEqual(currency_from_code("978"),"EUR")
        t=Transport(reply(self.registration))
        await create_ing_webpay_client(self.config,t).initiate(**self.params)
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["currency"],["946"])

    async def test_direct_and_basic_credential_admission_are_consistent(self):
        for invalid in ("","x"*31,"synthetic\nuser","synthetic\x7fuser","synthetic-é",True):
            for user,password in ((invalid,"synthetic-password"),("synthetic-user",invalid)):
                with self.subTest(field="user" if user==invalid else "password",value_type=type(invalid).__name__):
                    t=Transport(reply(self.registration))
                    c=create_ing_webpay_client(IngConfig(user,password,merchant_supplies_order_number=True,reverse_enabled=True),t)
                    for operation in (lambda:c.initiate(**self.params),lambda:c.status("synthetic-id"),lambda:c.reverse("synthetic-id")):
                        with self.assertRaises(IngExplicitError) as err:
                            await operation()
                        self.assertEqual(err.exception.code,"local")
                    self.assertEqual(t.calls,[])
        t=Transport(reply(self.registration))
        c=create_ing_webpay_client(IngConfig("u"*30,"p"*30,merchant_supplies_order_number=True),t)
        await c.initiate(**self.params)
        fields=parse_qs(t.calls[0]["body"].decode())
        self.assertEqual(fields["userName"],["u"*30])
        self.assertEqual(fields["password"],["p"*30])
