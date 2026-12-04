"""injected transport only."""
import asyncio,json,unittest
from dataclasses import replace,FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.ing_webpay_status_transport import TransportOptions,create_ing_webpay_status_transport as create
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
from ing_anaf_sdk.verify_provider_payment import PaymentVerificationDependencies,create_provider_payment_verifier
INPUT={"externalOrderId":"ing-order-123","environment":"uat","accountScope":"merchant-main"}
CREDENTIALS={"userName":"api-user","password":"synthetic-pass"}
RESPONSE={"ErrorCode":"0","OrderStatus":2,"OrderNumber":"IIQ123","Amount":12500,"depositAmount":12500,"currency":"946","Pan":"****1234","cardholderName":"discard me"}
NORMAL={k:RESPONSE[k] for k in ("ErrorCode","OrderStatus","OrderNumber","Amount","depositAmount","currency")}
UNKNOWN={"status":"outcome_unknown"}
def fixture():
    creds=AsyncMock(return_value=dict(CREDENTIALS))
    http=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(200,json.dumps(RESPONSE).encode())))
    opts=TransportOptions("uat","merchant-main",creds,http)
    return opts,creds,http
class StatusTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_endpoints_and_redaction(self):
        for env,url in (("uat","https://securepay-uat.ing.ro/mpi_uat/rest/getOrderStatus.do"),("live","https://securepay.ing.ro/mpi/rest/getOrderStatus.do")):
            opts,creds,http=fixture()
            self.assertEqual(await create(replace(opts,environment=env)).read({**INPUT,"environment":env}),{"status":"received","requestedExternalOrderId":INPUT["externalOrderId"],"response":NORMAL})
            req=http.request.call_args.kwargs
            self.assertEqual(req["url"],url);self.assertEqual(req["method"],"POST");self.assertEqual(req["max_bytes"],16384)
            self.assertEqual(parse_qs(req["body"].decode()),{"orderId":[INPUT["externalOrderId"]],"userName":["api-user"],"password":["synthetic-pass"]})
            self.assertNotIn("synthetic-pass",req["url"]);creds.assert_awaited_once()
    async def test_scope_and_timeouts_before_credentials(self):
        opts,creds,http=fixture()
        for p in ({"environment":"unknown"},{"account_scope":"bad scope"},{"timeout_ms":0},{"timeout_ms":1.5},{"timeout_ms":20001}):
            self.assertEqual(await create(replace(opts,**p)).read(INPUT),UNKNOWN)
        transport=create(opts)
        for p in ({"environment":"live"},{"accountScope":"foreign"},{"externalOrderId":"../other"},{"externalOrderId":""}):
            self.assertEqual(await transport.read({**INPUT,**p}),UNKNOWN)
        class Hostile(dict):
            def keys(self):raise AssertionError("Hostile accessor evaluated")
            def __getitem__(self,k):raise AssertionError("Hostile accessor evaluated")
        self.assertEqual(await transport.read(Hostile(INPUT)),UNKNOWN)
        creds.assert_not_awaited();http.request.assert_not_awaited()
    async def test_malformed_credentials(self):
        opts,creds,http=fixture();transport=create(opts)
        for raw in (None,{"userName":123,"password":"valid"},{"userName":"valid","password":123},{"userName":"","password":"valid"},{"userName":"valid","password":""},{"userName":"valid","password":"x"*31},{"userName":"x"*31,"password":"valid"},{"userName":"valid","password":"a\nb"},{"userName":"valid","password":"é"}):
            creds.return_value=raw;self.assertEqual(await transport.read(INPUT),UNKNOWN)
        http.request.assert_not_awaited()
        creds.return_value={"userName":"x"*30,"password":"y"*30}
        self.assertEqual((await transport.read(INPUT))["status"],"received")
    async def test_response_integrity(self):
        opts,_,http=fixture();transport=create(opts)
        cases=[HttpResponse(302,b""),HttpResponse(503,b"{}"),HttpResponse(200,b"not json"),HttpResponse(200,b"x"*20000),HttpResponse(200,b"\xff"),HttpResponse(200,b"{}" ,True)]
        cases.extend(HttpResponse(200,json.dumps(v).encode()) for v in (None,123,True,"response",[]))
        cases.extend(HttpResponse(200,v) for v in (b'{"ErrorCode":"0","OrderStatus":1,"OrderStatus":2}',b'{"ErrorCode":"0","Amount":1,"Am\\u006funt":12500}',b'{"ErrorCode":"0","errorCode":"3","OrderStatus":2}',b'{"ErrorCode":"0","OrderStatus":2,"orderStatus":1}',b'{"ErrorCode":"0","Amount":12500,"amount":1}',b'{"ErrorCode":"0","currency":"946","Currency":"978"}'))
        for response in cases:
            http.request.return_value=response;self.assertEqual(await transport.read(INPUT),UNKNOWN)
        http.request.return_value=HttpResponse(200,json.dumps({**RESPONSE,"orderStatus":2}).encode())
        self.assertEqual((await transport.read(INPUT))["response"],NORMAL)
    async def test_timeout_before_and_during_http(self):
        async def stalled(*a,**k):await asyncio.Event().wait()
        opts,creds,http=fixture();creds.side_effect=stalled
        transport=create(replace(opts,timeout_ms=10))
        self.assertEqual(await asyncio.wait_for(transport.read(INPUT),1),UNKNOWN);http.request.assert_not_awaited()
        creds.side_effect=None;http.request.side_effect=stalled
        self.assertEqual(await asyncio.wait_for(transport.read(INPUT),1),UNKNOWN)
    async def test_immutable_route_and_request(self):
        opts,creds,http=fixture();transport=create(opts)
        with self.assertRaises(FrozenInstanceError):opts.environment="live"
        self.assertEqual(await transport.read({**INPUT,"environment":"live","accountScope":"foreign"}),UNKNOWN)
        entered=asyncio.Event();release=asyncio.Event()
        async def pending():entered.set();await release.wait();return CREDENTIALS
        creds.side_effect=pending
        raw=dict(INPUT);task=asyncio.create_task(transport.read(raw))
        await asyncio.wait_for(entered.wait(),1);raw.update(externalOrderId="foreign-order",accountScope="foreign");release.set()
        self.assertEqual((await task)["requestedExternalOrderId"],INPUT["externalOrderId"])
        self.assertEqual(parse_qs(http.request.call_args.kwargs["body"].decode())["orderId"],[INPUT["externalOrderId"]])
    async def test_composition_with_verifier(self):
        opts,_,_=fixture()
        binding={"bindingId":"binding-1","intentId":"intent-1","provider":"ing_webpay",**INPUT,"providerOrderNumber":"IIQ123","amountMinor":12500,"currency":"RON"}
        evidence=AsyncMock(return_value={"status":"recorded"})
        verifier=create_provider_payment_verifier(PaymentVerificationDependencies(SimpleNamespace(read=AsyncMock(return_value={"status":"found","binding":binding})),create(opts),create_ing_webpay_status_matcher(),SimpleNamespace(record=evidence)))
        self.assertEqual(await verifier.verify("binding-1"),{"status":"verified"})
        evidence.assert_awaited_once()
        raw=json.dumps(evidence.call_args.args[0])
        self.assertNotIn("****1234",raw);self.assertNotIn("discard me",raw)


    async def test_cancel_resistant_credentials_cannot_start_late_http(self):
        opts,creds,http=fixture()
        cancelled=asyncio.Event();release=asyncio.Event();finished=asyncio.Event()
        async def resistant():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return dict(CREDENTIALS)
            finally:
                finished.set()
        creds.side_effect=resistant
        try:
            result=await asyncio.wait_for(create(replace(opts,timeout_ms=20)).read(INPUT),1)
            self.assertEqual(result,UNKNOWN)
            await asyncio.wait_for(cancelled.wait(),1)
            http.request.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(finished.wait(),1)
        await asyncio.sleep(0)
        http.request.assert_not_awaited()

    async def test_cancel_resistant_http_result_is_discarded(self):
        opts,creds,http=fixture()
        cancelled=asyncio.Event();release=asyncio.Event();finished=asyncio.Event()
        async def resistant(**kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return HttpResponse(200,json.dumps(RESPONSE).encode())
            finally:
                finished.set()
        http.request.side_effect=resistant
        try:
            self.assertEqual(await asyncio.wait_for(create(replace(opts,timeout_ms=20)).read(INPUT),1),UNKNOWN)
            await asyncio.wait_for(cancelled.wait(),1)
        finally:
            release.set()
            await asyncio.wait_for(finished.wait(),1)
        http.request.assert_awaited_once()


    async def test_configuration_mutation_during_credentials_cannot_switch_scope(self):
        opts,creds,http=fixture()
        reader=create(opts)
        async def credentials():
            object.__setattr__(opts,"environment","live")
            object.__setattr__(opts,"account_scope","foreign")
            return dict(CREDENTIALS)
        creds.side_effect=credentials
        self.assertEqual((await reader.read(INPUT))["status"],"received")
        self.assertEqual(http.request.call_args.kwargs["url"],"https://securepay-uat.ing.ro/mpi_uat/rest/getOrderStatus.do")
        self.assertEqual(await reader.read({**INPUT,"environment":"live","accountScope":"foreign"}),UNKNOWN)
        http.request.assert_awaited_once()

    async def test_nonliteral_scope_and_response_rejected(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe equality")
            def __ne__(self,other):raise AssertionError("unsafe equality")
        opts,creds,http=fixture()
        reader=create(opts)
        for field in ("environment","accountScope"):
            self.assertEqual(await reader.read({**INPUT,field:Fake()}),UNKNOWN)
        creds.assert_not_awaited()
        for raw in (HttpResponse(200.0,b"{}"),HttpResponse(200,bytearray(b"{}")),HttpResponse(200,b"{}",0)):
            http.request.return_value=raw
            self.assertEqual(await reader.read(INPUT),UNKNOWN)
