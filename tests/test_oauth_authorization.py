"""synthetic browser state and transport."""
import json,unittest,hashlib
from dataclasses import replace
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit,parse_qs
from unittest.mock import AsyncMock
from ing_anaf_sdk.oauth_authorization import (
    AnafOAuthApplication,AnafAuthorizationFlowError,create_anaf_authorization_request as start,
    exchange_anaf_authorization_code as exchange,ANAF_AUTHORIZATION_URL,ANAF_AUTHORIZATION_TOKEN_URL,
)
from ing_anaf_sdk.http_transport import HttpResponse
APP=AnafOAuthApplication("public-client-example","https://merchant.example.test/oauth/callback")
GOOD={"access_token":"synthetic-access","refresh_token":"synthetic-refresh","expires_in":3600}
def transport(payload=GOOD,status=200,raw=False,redirected=False):
    return SimpleNamespace(request=AsyncMock(return_value=HttpResponse(status,payload.encode() if raw else json.dumps(payload).encode(),redirected)))
def store():
    data={}
    async def save(item): data[item["stateHash"]]=dict(item)
    async def consume(item):
        row=data.get(item["stateHash"])
        if not row or row["browserHash"]!=item["browserHash"] or row["expiresAt"]<=datetime.now(timezone.utc): return False
        del data[item["stateHash"]];return True
    return SimpleNamespace(save=AsyncMock(side_effect=save),consume=AsyncMock(side_effect=consume),data=data)
class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def fixture(self,t=None):
        states=store();auth=await start(APP,states)
        return auth,{"code":"code","state":auth.state,"browser_nonce":auth.browser_nonce,"app":APP,"client_secret":"secret","states":states,"transport":t or transport()}
    async def test_registered_url_hash_and_tokens(self):
        a,f=await self.fixture()
        u=urlsplit(a.authorization_url);q=parse_qs(u.query)
        self.assertEqual(u.scheme+"://"+u.netloc+u.path,ANAF_AUTHORIZATION_URL)
        self.assertEqual(q,{"response_type":["code"],"client_id":[APP.client_id],"redirect_uri":[APP.redirect_uri],"state":[a.state]})
        self.assertNotEqual(a.state,a.browser_nonce)
        saved=f["states"].save.call_args.args[0]
        self.assertEqual(saved["browserHash"],hashlib.sha256(a.browser_nonce.encode()).hexdigest())
        self.assertNotIn(a.state,str(saved));self.assertNotIn(a.browser_nonce,str(saved))
        result=await exchange(**f)
        self.assertEqual((result.access_token,result.refresh_token),("synthetic-access","synthetic-refresh"))
        req=f["transport"].request.call_args.kwargs
        self.assertEqual(req["url"],ANAF_AUTHORIZATION_TOKEN_URL);self.assertEqual(req["method"],"POST")
        self.assertEqual(parse_qs(req["body"].decode()),{"grant_type":["authorization_code"],"code":["code"],"redirect_uri":[APP.redirect_uri]})
    async def test_nonce_application_and_replay(self):
        a,f=await self.fixture()
        for patch in ({"browser_nonce":a.state},{"app":replace(APP,client_id="another-client")},{"app":replace(APP,redirect_uri="https://merchant.example.test/other")}):
            with self.assertRaises(AnafAuthorizationFlowError): await exchange(**{**f,**patch})
        f["transport"].request.assert_not_awaited()
        await exchange(**f)
        with self.assertRaises(AnafAuthorizationFlowError): await exchange(**f)
        f["transport"].request.assert_awaited_once()
    async def test_expired_and_nonliteral_consume(self):
        a,f=await self.fixture()
        next(iter(f["states"].data.values()))["expiresAt"]=datetime.now(timezone.utc)-timedelta(seconds=1)
        with self.assertRaises(AnafAuthorizationFlowError): await exchange(**f)
        f["states"].consume.side_effect=None;f["states"].consume.return_value="true"
        with self.assertRaises(AnafAuthorizationFlowError): await exchange(**f)
        f["transport"].request.assert_not_awaited()
    async def test_invalid_app_before_save(self):
        s=store()
        apps=[None,replace(APP,client_id=123),replace(APP,redirect_uri=123)]
        apps.extend(replace(APP,client_id=v) for v in ("","bad client"))
        apps.extend(replace(APP,redirect_uri=v) for v in ("invalid","http://invalid.example.test/callback","https://user:pass@merchant.example.test/callback","https://user@merchant.example.test/callback","https://:secret@merchant.example.test/callback","https://merchant.example.test/callback?x=1","https://merchant.example.test/callback#x"))
        for app in apps:
            with self.assertRaises(AnafAuthorizationFlowError): await start(app,s)
        s.save.assert_not_awaited()
    async def test_malformed_callback_before_consume(self):
        _,f=await self.fixture()
        for patch in ({"state":"bad"},{"browser_nonce":"bad"},{"code":""},{"client_secret":""},{"state":1},{"browser_nonce":1},{"code":1},{"client_secret":1},{"state":"x"*31},{"browser_nonce":"x"*129},{"code":"x"*4097},{"client_secret":"x"*4097}):
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"Invalid OAuth callback or client credentials"): await exchange(**{**f,**patch})
        f["states"].consume.assert_not_awaited();f["transport"].request.assert_not_awaited()
        await exchange(**f)
    async def test_response_matrix(self):
        malformed=['{"access_token":"a","access_token":"b","refresh_token":"r","expires_in":3600}','{"access_token":"a","refresh_token":"r","expires_in":3600,"error":"invalid_grant"}','{"access_token":"a b","refresh_token":"r","expires_in":3600}',"x"*65537]
        for raw in malformed:
            _,f=await self.fixture(transport(raw,raw=True))
            with self.assertRaises(AnafAuthorizationFlowError): await exchange(**f)
        for payload in (None,[],123,True,"token"):
            _,f=await self.fixture(transport(payload))
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"Invalid ANAF OAuth token object"): await exchange(**f)
        for patch in ({"access_token":""},{"refresh_token":""},{"refresh_token":"bad token"},{"expires_in":0},{"expires_in":1.5},{"expires_in":366*86400},{"expires_in":"bad"},{"expires_in":"1e2"},{"expires_in":True},{"expires_in":"0"},{"expires_in":31536001}):
            _,f=await self.fixture(transport({**GOOD,**patch}))
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"Incomplete ANAF OAuth token response"): await exchange(**f)
        _,f=await self.fixture(transport({"access_token":"x","expires_in":3600}))
        with self.assertRaises(AnafAuthorizationFlowError): await exchange(**f)
        for seconds in ("60","31536000"):
            _,f=await self.fixture(transport({**GOOD,"expires_in":seconds}))
            self.assertEqual((await exchange(**f)).refresh_token,GOOD["refresh_token"])
    async def test_transport_failure_and_http(self):
        for t in (transport(status=401),transport(redirected=True)):
            _,f=await self.fixture(t)
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"ANAF authorization code rejected"): await exchange(**f)
        t=SimpleNamespace(request=AsyncMock(side_effect=RuntimeError("synthetic-sensitive-marker")))
        _,f=await self.fixture(t)
        with self.assertRaisesRegex(AnafAuthorizationFlowError,"ANAF OAuth code exchange unavailable") as caught: await exchange(**f)
        self.assertNotIn("synthetic-sensitive-marker",str(caught.exception))
        self.assertNotIn("secret",str(caught.exception))


    async def test_application_mutation_during_state_callbacks(self):
        app=AnafOAuthApplication(APP.client_id,APP.redirect_uri)
        states=store();save=states.save.side_effect
        async def mutate_save(item):
            await save(item)
            object.__setattr__(app,"client_id","foreign-client")
            object.__setattr__(app,"redirect_uri","https://foreign.example.test/callback")
        states.save.side_effect=mutate_save
        auth=await start(app,states)
        self.assertEqual(parse_qs(urlsplit(auth.authorization_url).query)["client_id"],[APP.client_id])
        self.assertEqual(parse_qs(urlsplit(auth.authorization_url).query)["redirect_uri"],[APP.redirect_uri])
        app=AnafOAuthApplication(APP.client_id,APP.redirect_uri)
        consume=states.consume.side_effect
        async def mutate_consume(item):
            result=await consume(item)
            object.__setattr__(app,"client_id","foreign-client")
            object.__setattr__(app,"redirect_uri","https://foreign.example.test/callback")
            return result
        states.consume.side_effect=mutate_consume
        t=transport()
        await exchange(code="code",state=auth.state,browser_nonce=auth.browser_nonce,app=app,client_secret="secret",states=states,transport=t)
        req=t.request.call_args.kwargs
        self.assertEqual(parse_qs(req["body"].decode())["redirect_uri"],[APP.redirect_uri])
        import base64
        self.assertEqual(req["headers"]["authorization"],"Basic "+base64.b64encode((APP.client_id+":secret").encode()).decode())

    async def test_malformed_envelope_consumes_state_without_returning_token(self):
        payload=json.dumps(GOOD).encode()
        for raw in (SimpleNamespace(status=200,body=payload,redirected=False),HttpResponse(200.0,payload),HttpResponse(200,bytearray(payload)),HttpResponse(200,payload,0)):
            t=SimpleNamespace(request=AsyncMock(return_value=raw))
            _,f=await self.fixture(t)
            with self.assertRaises(AnafAuthorizationFlowError):await exchange(**f)
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"state"):await exchange(**f)
            t.request.assert_awaited_once()
