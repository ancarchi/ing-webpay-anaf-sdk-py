"""Synthetic cross-provider regressions: late results cannot authorize subsequent work."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from ing_anaf_sdk import oauth,oauth_authorization,validator,company_details
from ing_anaf_sdk.anaf_client import AnafAmbiguousError
from ing_anaf_sdk.http_transport import HttpResponse,_await_before

class ResistantTransport:
    def __init__(self,payload):
        self.cancelled=asyncio.Event()
        self.release=asyncio.Event()
        self.finished=asyncio.Event()
        self.response=HttpResponse(200,json.dumps(payload).encode())
        self.request=AsyncMock(side_effect=self._request)
    async def _request(self,**kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.release.wait()
            return self.response
        finally:
            self.finished.set()

async def short_deadline(deadline,start):
    # Exercise the real deadline helper, without waiting 20–60 seconds.
    return await _await_before(min(deadline,asyncio.get_running_loop().time()+0.03),start)

class ProviderDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def verify_timeout(self,module,transport,call,error):
        try:
            with patch.object(module,"_await_before",side_effect=short_deadline):
                with self.assertRaises(error):
                    await asyncio.wait_for(call(),2)
            await asyncio.wait_for(transport.cancelled.wait(),1)
            transport.request.assert_awaited_once()
        finally:
            transport.release.set()
            await asyncio.wait_for(transport.finished.wait(),1)

    async def test_refresh_late_token_discarded(self):
        t=ResistantTransport({"access_token":"synthetic-access","refresh_token":"synthetic-next","expires_in":3600})
        await self.verify_timeout(oauth,t,lambda:oauth.refresh_access_token(oauth.OAuthConfig("client","secret"),"synthetic-refresh",t),AnafAmbiguousError)

    async def test_authorization_state_remains_consumed(self):
        t=ResistantTransport({"access_token":"synthetic-access","refresh_token":"synthetic-next","expires_in":3600})
        states=SimpleNamespace(save=AsyncMock(),consume=AsyncMock(side_effect=[True,False]))
        app=oauth_authorization.AnafOAuthApplication("synthetic-client","https://merchant.example.test/callback")
        auth=await oauth_authorization.create_anaf_authorization_request(app,states)
        async def exchange():
            return await oauth_authorization.exchange_anaf_authorization_code(code="synthetic-code",state=auth.state,browser_nonce=auth.browser_nonce,app=app,client_secret="synthetic-secret",states=states,transport=t)
        await self.verify_timeout(oauth_authorization,t,exchange,oauth_authorization.AnafAuthorizationFlowError)
        with self.assertRaisesRegex(oauth_authorization.AnafAuthorizationFlowError,"state"):
            await exchange()
        t.request.assert_awaited_once()
        self.assertEqual(states.consume.await_count,2)

    async def test_validator_late_ok_not_accepted(self):
        t=ResistantTransport({"stare":"ok","Messages":[]})
        await self.verify_timeout(validator,t,lambda:validator.validate_anaf_xml("<Invoice/>",t),validator.AnafValidationUnavailable)

    async def test_registry_timeout_not_verified_absence(self):
        t=ResistantTransport({"found":[],"notFound":[12345674]})
        await self.verify_timeout(company_details,t,lambda:company_details.lookup_company("12345674",t),AnafAmbiguousError)
