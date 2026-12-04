"""M07-A4: residual capture, credit, HTTP, local custody and refresh contracts."""
import asyncio
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from ing_anaf_sdk.combined_evidence import verify_combined_ing_payment as verify, ensure_authorized_capture as capture
from ing_anaf_sdk.fiscal_reversal import build_fiscal_credit_note, validate_fiscal_reversal, reserve_fiscal_credit_note
from ing_anaf_sdk.vat_ubl import calculate_fiscal_totals, FiscalValidationError
from ing_anaf_sdk.http_transport import BoundedHttpTransport, HttpResponse, _await_before
from ing_anaf_sdk.local_fiscal_archive import LocalFiscalArchiveConfig, create_local_fiscal_archive
from ing_anaf_sdk.oauth import _jwt_exp, refresh_access_token, RefreshedToken
from ing_anaf_sdk.anaf_client import AnafAmbiguousError, AnafAuthorizationError
from test_combined_evidence import EXPECTED, EXT, BASIC, ORDER, AUTHORIZED, PAID, fixture as capture_fixture
from test_vat_ubl import DOC, LINE
from test_http_transport import Stream
from test_oauth_refresh import CONFIG, NOW, fake, jwt


class ResidualCaptureTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_review_reasons(self):
        for expected,extended,reason in (
            ({**EXPECTED,1:"unexpected"},EXT,"invalid_evidence"),
            (EXPECTED,{**EXT,1:"unexpected"},"invalid_evidence"),
            (EXPECTED,{**EXT,"orderStatus":1},"not_authorized"),
            (EXPECTED,{**EXT,"orderNumber":"other"},"order_mismatch"),
            (EXPECTED,{**EXT,"amountMinor":1},"amount_mismatch"),
            (EXPECTED,{**EXT,"currency":"RON"},"currency_mismatch"),
            ({**EXPECTED,"amountMinor":0},{**EXT,"amountMinor":0},"amount_mismatch"),
            ({**EXPECTED,"orderNumber":""},{**EXT,"orderNumber":""},"order_mismatch"),
        ):
            self.assertEqual(verify({"expected":expected,"extended":extended,"basic":BASIC}),
                             {"kind":"review_required","reason":reason})

    async def test_pre_dispatch_failures_do_not_mark_started(self):
        for raw in (None,[],{**AUTHORIZED,1:"unexpected"}):
            f=capture_fixture()
            f.transport.status.return_value=raw
            self.assertEqual(await capture(ORDER,f),{"kind":"manual_review"})
            f.store.begin.assert_not_awaited()
            f.store.mark_unknown.assert_not_awaited()
            f.transport.capture.assert_not_awaited()
        f=capture_fixture()
        f.authorize.return_value=False
        self.assertEqual(await capture(ORDER,f),{"kind":"not_authorized"})
        f.store.mark_unknown.assert_not_awaited()
        f=capture_fixture()
        f.transport.status.return_value=PAID
        self.assertEqual(await capture(ORDER,f),{"kind":"verified"})
        f.store.mark_unknown.assert_not_awaited()
        self.assertFalse(hasattr(f,"__dict__"))
        with self.assertRaises(AttributeError):
            f.store=None

    async def test_positive_one_minor_capture(self):
        order={**ORDER,"amountMinor":1}
        f=capture_fixture()
        f.transport.status.side_effect=[{**AUTHORIZED,"amountMinor":1},
                                        {**PAID,"amountMinor":1,"depositAmountMinor":1}]
        self.assertEqual(await capture(order,f),{"kind":"verified"})
        f.transport.capture.assert_awaited_once_with({"orderId":ORDER["externalOrderId"],"amountMinor":1})
        f=capture_fixture()
        self.assertEqual(await capture({**order,"amountMinor":0},f),{"kind":"manual_review"})
        f.authorize.assert_not_awaited()


class ResidualReversalTests(unittest.IsolatedAsyncioTestCase):
    def input(self,**changes):
        return {"creditNoteNumber":"CN-TEST","reversalIssueDate":DOC["issueDate"],
                "originalInvoice":{**DOC,"issuer":{**DOC["issuer"],"taxId":"12345674"}},
                "reason":"customer_refund","accountScope":"tenant","originalDocumentId":"doc",
                **changes}

    def test_validation_messages_and_same_day_full_credit(self):
        for changes,reason in (
            ({"creditNoteNumber":""},"Credit note number is required"),
            ({"creditNoteNumber":1},"Credit note number is required"),
            ({"reversalIssueDate":"2026-1-01"},"must follow YYYY-MM-DD format"),
            ({"partialAmountMinor":0},"positive integer"),
            ({"partialAmountMinor":4136},"exceeds original invoice gross total"),
        ):
            with self.assertRaisesRegex(FiscalValidationError,reason):
                validate_fiscal_reversal(self.input(**changes))
        note=build_fiscal_credit_note(self.input())
        self.assertEqual(note["issueDate"],DOC["issueDate"])
        self.assertEqual([x["id"] for x in note["lines"]],["1","2"])
        self.assertEqual(calculate_fiscal_totals(note),calculate_fiscal_totals(DOC))

    def test_partial_rounding_exact_and_one_minor(self):
        original={**DOC,"lines":[{**LINE,"quantity":1,"unitNetAmountMinor":100,"vatRateBasisPoints":10000}]}
        note=build_fiscal_credit_note(self.input(originalInvoice=original,partialAmountMinor=2))
        self.assertEqual(calculate_fiscal_totals(note)["grossAmountMinor"],2)
        original={**DOC,"lines":[{**LINE,"quantity":1,"unitNetAmountMinor":100,"vatRateBasisPoints":5000}]}
        note=build_fiscal_credit_note(self.input(originalInvoice=original,partialAmountMinor=2))
        self.assertEqual(calculate_fiscal_totals(note)["grossAmountMinor"],2)
        original={**DOC,"lines":[{**LINE,"quantity":1,"unitNetAmountMinor":1,"vatRateBasisPoints":0}]}
        note=build_fiscal_credit_note(self.input(originalInvoice=original,partialAmountMinor=1))
        self.assertEqual(calculate_fiscal_totals(note)["grossAmountMinor"],1)

    async def test_full_amount_reservation_and_bad_ack(self):
        authorize=AsyncMock(return_value=True)
        async def reserve(identity):
            return {"kind":"reserved","identity":dict(identity)}
        store=SimpleNamespace(reserve=AsyncMock(side_effect=reserve))
        result=await reserve_fiscal_credit_note(self.input(),authorize=authorize,store=store)
        self.assertEqual(result["kind"],"reserved")
        self.assertEqual(result["identity"]["creditGrossMinor"],4135)
        self.assertEqual(result["identity"]["originalGrossMinor"],4135)
        for ack in (None,{},{"kind":1}):
            store=SimpleNamespace(reserve=AsyncMock(return_value=ack))
            self.assertEqual(await reserve_fiscal_credit_note(self.input(),authorize=authorize,store=store),
                             {"kind":"manual_review"})


class ResidualHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_redirect_boundaries_and_timeout_units(self):
        actual=httpx.AsyncClient
        for status in (299,300,399,400):
            stream=Stream([b"body"])
            options=[]
            async def handler(request):
                return httpx.Response(status,stream=stream)
            def client(**kwargs):
                options.append(kwargs)
                return actual(transport=httpx.MockTransport(handler),**kwargs)
            with patch("ing_anaf_sdk.http_transport.httpx.AsyncClient",side_effect=client):
                response=await BoundedHttpTransport().request(method="GET",
                    url="https://provider.example.test/status",headers={},body=None,
                    timeout_ms=1234,max_bytes=4)
            self.assertEqual(options,[{"follow_redirects":False,"trust_env":False,"timeout":1.234}])
            redirect=300<=status<400
            self.assertEqual(response,HttpResponse(status,b"" if redirect else b"body",redirect))
            self.assertEqual(stream.reads,0 if redirect else 1)
        with self.assertRaisesRegex(ValueError,"Invalid provider response limit"):
            await BoundedHttpTransport().request(method="GET",url="https://provider.example.test",
                headers={},body=None,timeout_ms=1,max_bytes=0)

    async def test_response_record_and_deadline_at_completion(self):
        response=HttpResponse(200,b"x")
        self.assertFalse(hasattr(response,"__dict__"))
        self.assertFalse(response.redirected)
        with self.assertRaises(AttributeError):
            response.status=201
        loop=asyncio.get_running_loop()
        clock=[100.0]
        async def immediate():
            return "finished"
        async def wait(tasks,**kwargs):
            task=next(iter(tasks))
            await task
            clock[0]=101.0
            return {task},set()
        with patch.object(loop,"time",side_effect=lambda:clock[0]),patch(
                "ing_anaf_sdk.http_transport.asyncio.wait",side_effect=wait):
            with self.assertRaisesRegex(TimeoutError,"Provider deadline exceeded"):
                await _await_before(101.0,immediate)
        await asyncio.sleep(0)


class ResidualLocalArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_config_immutability_and_private_mode_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            key=bytes(range(32))
            config=LocalFiscalArchiveConfig(str(root),"tenant","v1",key)
            self.assertFalse(hasattr(config,"__dict__"))
            self.assertNotIn(repr(key),repr(config))
            with self.assertRaises(AttributeError):
                config.tenant_id="other"
            archive=await create_local_fiscal_archive(replace(config,key=bytearray(key)))
            await archive.put("doc",b"x")
            path=next(root.glob("*.bin"))
            self.assertEqual(path.stat().st_size,29)
            path.chmod(0o601)
            with self.assertRaisesRegex(ValueError,"Invalid fiscal archive object"):
                await archive.get("doc")
            path.chmod(0o700)
            self.assertEqual(await archive.get("doc"),b"x")
            root.chmod(0o701)
            with self.assertRaisesRegex(ValueError,"directory identity changed"):
                await archive.get("doc")
            with self.assertRaisesRegex(ValueError,"private canonical directory"):
                await create_local_fiscal_archive(config)
            root.chmod(0o700)

    async def test_exact_read_chunks_and_temporary_entropy(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            archive=await create_local_fiscal_archive(LocalFiscalArchiveConfig(
                str(root),"tenant","v1",bytes(range(32))))
            raw=b"x"*(65536+10)
            real_random=os.urandom
            with patch("ing_anaf_sdk.local_fiscal_archive.os.urandom",wraps=real_random) as rng:
                archive._put("doc",raw)
            self.assertEqual([c.args[0] for c in rng.call_args_list],[24,12])
            real_read=os.read
            with patch("ing_anaf_sdk.local_fiscal_archive.os.read",wraps=real_read) as read:
                self.assertEqual(archive._get("doc"),raw)
            self.assertEqual([c.args[1] for c in read.call_args_list],[65536,38])
            self.assertEqual(list(root.glob(".tmp-*")),[])
            for payload in (b"",):
                with self.assertRaisesRegex(ValueError,"Invalid fiscal archive payload"):
                    await archive.put("empty",payload)


class ResidualRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_record_privacy_and_exact_deadline(self):
        self.assertFalse(hasattr(CONFIG,"__dict__"))
        self.assertNotIn(CONFIG.client_secret,repr(CONFIG))
        with self.assertRaises(AttributeError):
            CONFIG.client_id="other"
        loop=asyncio.get_running_loop()
        seen=[]
        async def immediate(deadline,callback):
            seen.append(deadline)
            return await callback()
        for timeout in (1,20000):
            t=fake({"access_token":"new-access","expires_in":1})
            with patch.object(loop,"time",return_value=100.0),patch(
                    "ing_anaf_sdk.oauth.anaf_timeout_ms",return_value=timeout),patch(
                    "ing_anaf_sdk.oauth._await_before",side_effect=immediate):
                result=await refresh_access_token(CONFIG,"old-refresh",t,lambda:NOW)
            self.assertEqual(result,RefreshedToken("new-access","old-refresh",NOW+timedelta(seconds=1)))
            self.assertEqual(seen[-1],100.0+timeout/1000)
            self.assertFalse(hasattr(result,"__dict__"))
            for token in ("new-access","old-refresh"):
                self.assertNotIn(token,repr(result))
            with self.assertRaises(AttributeError):
                result.refresh="changed"

    async def test_refresh_status_and_invalid_clock(self):
        for status in (300,399):
            with self.assertRaisesRegex(AnafAmbiguousError,"Unexpected ANAF OAuth redirect"):
                await refresh_access_token(CONFIG,"old-refresh",fake({},status),lambda:NOW)
        with self.assertRaisesRegex(AnafAuthorizationError,"HTTP 400"):
            await refresh_access_token(CONFIG,"old-refresh",fake({},400),lambda:NOW)
        for now in (lambda:NOW.replace(tzinfo=None),lambda:1):
            with self.assertRaisesRegex(AnafAmbiguousError,"no valid expiration"):
                await refresh_access_token(CONFIG,"old-refresh",fake({"access_token":"access","expires_in":1}),now)
        for value in (True,False,None,"123"):
            with self.assertRaises(ValueError):
                _jwt_exp(jwt({"exp":value}))
