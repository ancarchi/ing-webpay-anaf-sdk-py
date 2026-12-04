"""transport injection, no provider requests."""
import base64,json,unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import AsyncMock
from types import SimpleNamespace
from ing_anaf_sdk.oauth import OAuthConfig,refresh_access_token,RefreshedToken,ENDPOINT_TOKEN
from ing_anaf_sdk.anaf_client import AnafAmbiguousError,AnafAuthorizationError
from ing_anaf_sdk.http_transport import HttpResponse
NOW=datetime(2026,8,25,10,tzinfo=timezone.utc)
CONFIG=OAuthConfig("client-test","secret-test")
def fake(payload,status=200,*,raw=False,redirected=False):
    return SimpleNamespace(request=AsyncMock(return_value=HttpResponse(status,payload.encode() if raw else json.dumps(payload).encode(),redirected)))
def jwt(payload):
    return "header."+base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")+".synthetic"
class OAuthRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def call(self,t,token="old-refresh",config=CONFIG): return await refresh_access_token(config,token,t,lambda:NOW)
    async def test_retain_and_rotate(self):
        r=await self.call(fake({"access_token":"new-access","expires_in":3600}))
        self.assertEqual(r,RefreshedToken("new-access","old-refresh",NOW+timedelta(hours=1)))
        r=await self.call(fake({"access_token":"new","refresh_token":"rotated","expires_in":"60"}))
        self.assertEqual(r,RefreshedToken("new","rotated",NOW+timedelta(seconds=60)))
    async def test_http_classification(self):
        for status in (400,401,403):
            with self.assertRaises(AnafAuthorizationError): await self.call(fake({"error":"invalid_grant"},status))
        with self.assertRaises(AnafAmbiguousError): await self.call(fake({"error":"unavailable"},503))
    async def test_transport_error_redaction(self):
        t=SimpleNamespace(request=AsyncMock(side_effect=RuntimeError("synthetic-sensitive-marker")))
        with self.assertRaisesRegex(AnafAmbiguousError,"ANAF OAuth refresh did not complete") as raised: await self.call(t)
        self.assertNotIn("synthetic-sensitive-marker",str(raised.exception))
    async def test_ambiguous_payload(self):
        for raw in ('{"access_token":"a","access_token":"b","expires_in":3600}','{"access_token":"a","refresh_token":null,"expires_in":3600}','{"access_token":"a","expires_in":true}','{"access_token":"a","expires_in":3600,"error":"invalid_grant"}','null',"x"*70000):
            with self.assertRaises(AnafAmbiguousError): await self.call(fake(raw,raw=True))
        for payload in (None,False,123,"text",[]):
            with self.assertRaisesRegex(AnafAmbiguousError,"Invalid ANAF OAuth response"): await self.call(fake(payload))
    async def test_request_scope(self):
        t=fake({"access_token":"a","expires_in":3600})
        await self.call(t)
        request=t.request.call_args.kwargs
        self.assertEqual(request["url"],ENDPOINT_TOKEN)
        self.assertEqual(request["method"],"POST")
        self.assertEqual(request["max_bytes"],65536)
        self.assertEqual(request["headers"]["authorization"],"Basic "+base64.b64encode(b"client-test:secret-test").decode())
        self.assertEqual(request["body"],b"grant_type=refresh_token&refresh_token=old-refresh")
        with self.assertRaises(AnafAmbiguousError): await self.call(fake({},redirected=True))
    async def test_missing_credentials_before_transport(self):
        t=fake({})
        for config,token in ((OAuthConfig("","s"),"refresh"),(OAuthConfig("c"," "),"refresh"),(CONFIG," ")):
            with self.assertRaises(AnafAuthorizationError): await self.call(t,token,config)
        t.request.assert_not_awaited()
    async def test_jwt_fallback(self):
        token=jwt({"exp":NOW.timestamp()+60})
        self.assertEqual((await self.call(fake({"access_token":token}))).expires_at,NOW+timedelta(seconds=60))
        for payload in ({"exp":"123"},{"exp":0},{"exp":NOW.timestamp()+367*86400},None):
            with self.assertRaises(AnafAmbiguousError): await self.call(fake({"access_token":jwt(payload)}))
        with self.assertRaises(AnafAmbiguousError): await self.call(fake({"access_token":"not-a-jwt"}))
    async def test_explicit_expiry_precedence(self):
        token=jwt({"exp":NOW.timestamp()+60})
        for seconds in (0,-1,1.5,366*86400+1,"invalid","",None," 60","6e1","+60","60.0","12345678901"):
            with self.assertRaisesRegex(AnafAmbiguousError,"Invalid ANAF OAuth expiration"): await self.call(fake({"access_token":token,"expires_in":seconds}))
        self.assertEqual((await self.call(fake({"access_token":token,"expires_in":366*86400}))).expires_at,NOW+timedelta(days=366))


    async def test_untrusted_envelope_does_not_classify_refresh_rejection(self):
        for raw in (SimpleNamespace(status=400,body=b"{}",redirected=False),HttpResponse(400.0,b"{}"),HttpResponse(400,b"{}",0),HttpResponse(400,b"x"*65537),HttpResponse(200,bytearray(b"{}"))):
            t=SimpleNamespace(request=AsyncMock(return_value=raw))
            with self.assertRaises(AnafAmbiguousError):await self.call(t)

    async def test_malformed_refresh_and_config_before_io(self):
        t=fake({})
        for config,token in ((None,"refresh"),(OAuthConfig("bad:client","secret"),"refresh"),(OAuthConfig("client","\ud800"),"refresh"),(CONFIG,"bad token"),(CONFIG,"x"*32769)):
            with self.assertRaises(AnafAuthorizationError):await self.call(t,token,config)
        t.request.assert_not_awaited()
