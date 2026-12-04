"""M07-A3: deterministic cancellation, OAuth, recovery and validator oracles."""
import asyncio
import hashlib
import unittest
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ing_anaf_sdk.stale_attempt_reconciler import (
    DEFAULT_CHECK_AFTER_MS, DEFAULT_MANUAL_REVIEW_AFTER_MS,
    DEFAULT_PROVIDER_TIMEOUT_MS, reconcile_stale_attempts as run, _limited, _Aborted,
)
from ing_anaf_sdk.oauth_authorization import (
    AnafAuthorizationFlowError,
    create_anaf_authorization_request as start, exchange_anaf_authorization_code as exchange,
)
from ing_anaf_sdk.bank_evidence_archive import (
    _bytes, admit_bank_evidence as admit, audit_bank_evidence_recovery as audit,
)
from ing_anaf_sdk.http_transport import _checked_response
from ing_anaf_sdk.validator import (
    AnafValidationUnavailable, detect_fiscal_validation_standard as detect,
    validate_anaf_xml as validate,
)
from test_stale_attempt_reconciler import NOW, attempt, fixture as stale_fixture
from test_oauth_authorization import APP, GOOD, store, transport
from test_bank_evidence_archive import C, DATA, fixture as bank_fixture, recovery
from test_validator import INVOICE, respond


class ResidualStaleTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_thresholds_and_configuration(self):
        f=stale_fixture()
        self.assertEqual((DEFAULT_CHECK_AFTER_MS,DEFAULT_MANUAL_REVIEW_AFTER_MS,
                          DEFAULT_PROVIDER_TIMEOUT_MS),(3600000,86400000,15000))
        self.assertEqual((f.check_after_ms,f.manual_review_after_ms,f.limit,f.provider_timeout_ms),
                         (3600000,86400000,100,15000))
        self.assertFalse(hasattr(f,"__dict__"))
        with self.assertRaises(AttributeError):
            f.limit=1
        await run(f)
        f.store.list_stale.assert_awaited_once_with({"olderThan":NOW-timedelta(hours=1),"limit":100})
        for timeout in (1,60000):
            g=stale_fixture([])
            self.assertEqual((await run(replace(g,provider_timeout_ms=timeout)))["examined"],0)

    async def test_abort_before_and_between_rows(self):
        sig=asyncio.Event()
        sig.set()
        f=stale_fixture()
        result=await run(replace(f,signal=sig))
        self.assertEqual((result["examined"],result["aborted"]),(0,True))
        f.store.release.assert_not_awaited()
        f.control["ing_webpay"]["readState"].assert_not_awaited()
        sig.clear()
        f=stale_fixture([attempt("a1"),attempt("a2")])
        async def release(*args):
            sig.set()
            return True
        f.store.release.side_effect=release
        result=await run(replace(f,signal=sig))
        self.assertEqual((result["examined"],result["released"],result["aborted"]),(1,1,True))
        f.store.release.assert_awaited_once_with("a1","awaiting_payment")

    async def test_provider_abort_and_exact_timeout_units(self):
        sig=asyncio.Event()
        async def blocked():
            sig.set()
            await asyncio.Event().wait()
        with self.assertRaises(_Aborted):
            await _limited(blocked,15000,sig)
        real_wait=asyncio.wait
        observed=[]
        async def capture_wait(tasks,**kwargs):
            observed.append(kwargs["timeout"])
            return await real_wait(tasks,**kwargs)
        async def immediate():
            return "closed"
        with patch("ing_anaf_sdk.stale_attempt_reconciler.asyncio.wait",side_effect=capture_wait):
            for timeout in (1,15000,60000):
                self.assertEqual(await _limited(immediate,timeout,None),"closed")
        self.assertEqual(observed,[0.001,15.0,60.0])


class ResidualOAuthTests(unittest.IsolatedAsyncioTestCase):
    async def exchange_fixture(self,t,app=APP):
        states=store()
        auth=await start(app,states)
        return auth,dict(code="code",state=auth.state,browser_nonce=auth.browser_nonce,
                         app=app,client_secret="secret",states=states,transport=t)

    async def test_callback_boundary_and_secret_repr(self):
        base="https://merchant.example.test/"
        exact=replace(APP,redirect_uri=base+"a"*(2048-len(base)))
        auth,args=await self.exchange_fixture(transport(),exact)
        result=await exchange(**args)
        for obj in (exact,auth,result):
            self.assertFalse(hasattr(obj,"__dict__"))
        for obj,attr in ((exact,"client_id"),(auth,"state"),(result,"access_token")):
            with self.assertRaises(AttributeError):
                setattr(obj,attr,"modified")
        for value in (auth.state,auth.browser_nonce,auth.authorization_url):
            self.assertNotIn(value,repr(auth))
        for value in (result.access_token,result.refresh_token):
            self.assertNotIn(value,repr(result))
        for uri in ("",exact.redirect_uri+"a"):
            s=store()
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"Registered callback URL"):
                await start(replace(APP,redirect_uri=uri),s)
            s.save.assert_not_awaited()

    async def test_exact_dispatch_deadline_and_status(self):
        deadlines=[]
        async def immediate(deadline,callback):
            deadlines.append(deadline)
            return await callback()
        loop=asyncio.get_running_loop()
        for status in (200,299):
            t=transport(status=status)
            _,args=await self.exchange_fixture(t)
            with patch.object(loop,"time",return_value=100.0),patch(
                    "ing_anaf_sdk.oauth_authorization._await_before",side_effect=immediate):
                result=await exchange(**args)
            self.assertEqual(result.access_token,GOOD["access_token"])
            self.assertEqual(deadlines[-1],120.0)
            req=t.request.call_args.kwargs
            self.assertEqual((req["timeout_ms"],req["max_bytes"]),(20000,65536))
        for status in (199,300):
            _,args=await self.exchange_fixture(transport(status=status))
            with self.assertRaisesRegex(AnafAuthorizationFlowError,"authorization code rejected"):
                await exchange(**args)
        t=transport()
        _,args=await self.exchange_fixture(t)
        with patch("ing_anaf_sdk.oauth_authorization._checked_response",
                   wraps=_checked_response) as check:
            await exchange(**args)
        self.assertEqual(check.call_args.args[1],65536)


class ResidualBankTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_nonempty_binary_contract(self):
        for raw in (b"",bytearray(),memoryview(b"")):
            self.assertFalse(_bytes(raw))
        for raw in (b"x",bytearray(b"x"),memoryview(b"x")):
            self.assertTrue(_bytes(raw))

    async def test_mismatched_store_identity_prevents_manifest(self):
        for oid in ("invalid","f"*64):
            f=bank_fixture()
            f.archive.archive=AsyncMock(return_value={"kind":"archived_unverified","objectId":oid})
            f.archive.inspect=AsyncMock(return_value={"kind":"intact_unverified",
                "objectId":f.archive.identify(C)["objectId"],"sha256":C["sha256"]})
            result=await admit(C,DATA,authorize=f.authorize,archive=f.archive,manifest=f.manifest)
            self.assertEqual(result,{"kind":"integrity_exception"})
            f.archive.inspect.assert_not_awaited()
            f.manifest.register.assert_not_awaited()

    async def test_sealed_record_requires_exact_shape(self):
        f=bank_fixture()
        result=await f.archive.archive(C,DATA)
        oid=result["objectId"]
        valid=f.values[oid].copy()
        f.values[oid]={**valid,"unexpected":"field"}
        self.assertEqual(await f.archive.inspect(C),{"kind":"integrity_exception"})
        f.values[oid]=valid
        self.assertEqual((await f.archive.inspect(C))["kind"],"intact_unverified")

    async def test_inventory_cardinality_and_mixed_recovery(self):
        f=bank_fixture()
        ids=[f"{i:064x}" for i in range(10000)]
        args=recovery(f,manifests=[])
        args["catalog"].list_opaque_objects.return_value={"kind":"complete","revision":"r",
            "objectIds":ids,"pendingCount":0}
        r=await audit(**args)
        self.assertEqual((r["kind"],r["unlinkedEncrypted"]),("review_required",10000))
        args["catalog"].list_opaque_objects.return_value["objectIds"]=ids+["f"*64]
        self.assertEqual(await audit(**args),{"kind":"outcome_unknown"})
        # Distinct known missing, corrupt and unlinked objects must not cancel
        # each other in the aggregate review predicate.
        for counts in ((1,1,0,0),(1,0,1,0),(1,0,0,1),(0,1,1,0)):
            missing,corrupt,unlinked,pending=counts
            manifests=[]
            catalog=[]
            def ident(c):
                return {"kind":"identified_unverified","objectId":hashlib.sha256(c["commandId"].encode()).hexdigest()}
            async def inspect(c):
                return {"kind":"not_found" if c["commandId"].startswith("missing") else "integrity_exception"}
            for kind,n in (("missing",missing),("corrupt",corrupt)):
                for i in range(n):
                    c={**C,"commandId":f"{kind}-{i}"}
                    manifests.append(c)
                    if kind=="corrupt":
                        catalog.append(ident(c)["objectId"])
            catalog.extend(f"{i:064x}" for i in range(unlinked))
            args=recovery(f,manifests=manifests,pending=pending)
            args["archive"]=SimpleNamespace(identify=ident,inspect=inspect)
            args["catalog"].list_opaque_objects.return_value["objectIds"]=catalog
            r=await audit(**args)
            self.assertEqual(r["kind"],"review_required")
            self.assertEqual(tuple(r[k] for k in ("missingOriginal","corruptOriginal","unlinkedEncrypted","pendingTemporary")),counts)

    async def test_manifest_inventory_exact_limit(self):
        f=bank_fixture()
        manifests=[{**C,"commandId":f"c{i}"} for i in range(10000)]
        def identify(c):
            return {"kind":"identified_unverified","objectId":hashlib.sha256(c["commandId"].encode()).hexdigest()}
        async def inspect(c):
            return {"kind":"not_found"}
        args=recovery(f,manifests=manifests)
        args["archive"]=SimpleNamespace(identify=identify,inspect=inspect)
        result=await audit(**args)
        self.assertEqual((result["kind"],result["manifestCount"],result["missingOriginal"]),
                         ("review_required",10000,10000))
        args["ledger"].list_unverified.return_value["manifests"]=manifests+[{**C,"commandId":"extra"}]
        self.assertEqual(await audit(**args),{"kind":"outcome_unknown"})


class ResidualValidatorTests(unittest.IsolatedAsyncioTestCase):
    def test_document_gate_and_root_window(self):
        self.assertEqual(detect(" "*1015+"<Invoice/>"),"FACT1")
        with self.assertRaisesRegex(AnafValidationUnavailable,"Unsupported UBL document root"):
            detect(" "*1016+"<Invoice/>")
        for xml in (None,1,"","<Invoice>"+"é"*(3*1024*1024)+"</Invoice>",
                    "<Invoice>"+"x"*(5*1024*1024)+"</Invoice>","<!DOCTYPE xml><Invoice/>"):
            with self.assertRaisesRegex(AnafValidationUnavailable,"Invalid or unsupported XML document"):
                detect(xml)

    async def test_message_cardinality_and_utf16_limits(self):
        for text in ("x"*4096,"\U0001f600"*2048):
            body={"stare":"ok","Messages":[{"message":text}]+[{}]*255}
            r=await validate(INVOICE,respond(body))
            self.assertEqual(r["messages"],[text])
            with self.assertRaisesRegex(AnafValidationUnavailable,"Invalid ANAF validation message text"):
                await validate(INVOICE,respond({"stare":"ok","Messages":[{"message":text+"x"}]}))
        with self.assertRaisesRegex(AnafValidationUnavailable,"Invalid ANAF validation messages"):
            await validate(INVOICE,respond({"stare":"ok","Messages":[{}]*257}))

    async def test_dispatch_deadline_and_http_boundaries(self):
        loop=asyncio.get_running_loop()
        deadlines=[]
        async def immediate(deadline,callback):
            deadlines.append(deadline)
            return await callback()
        for status in (200,299):
            t=respond({"stare":"ok"},status)
            with patch.object(loop,"time",return_value=100.0),patch(
                    "ing_anaf_sdk.validator._await_before",side_effect=immediate):
                self.assertTrue((await validate(INVOICE,t))["valid"])
            self.assertEqual(deadlines[-1],160.0)
            req=t.request.call_args.kwargs
            self.assertEqual((req["timeout_ms"],req["max_bytes"]),(60000,1048576))
        for status in (199,300):
            with self.assertRaisesRegex(AnafValidationUnavailable,"transport or response"):
                await validate(INVOICE,respond({"stare":"ok"},status))
