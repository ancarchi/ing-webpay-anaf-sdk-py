"""M07-A6: remaining provider, fiscal, lifecycle and evidence boundaries."""
import asyncio
import hashlib
import unittest
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ing_anaf_sdk.payment_status import payment_verdict, order_status_label, classify_payment_outcome
from ing_anaf_sdk.company_details import lookup_company
from ing_anaf_sdk.anaf_client import AnafConfig, AnafAmbiguousError, AnafExplicitError, create_anaf_client
from ing_anaf_sdk.anaf_timeout import anaf_timeout_ms
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.ing_webpay_status_transport import _same, _credential, TransportOptions, create_ing_webpay_status_transport
from ing_anaf_sdk.ing_webpay_status_matcher import _number, create_ing_webpay_status_matcher
from ing_anaf_sdk.official_read_only_evidence import verify_official_fiscal_evidence
from ing_anaf_sdk.payment_initiation import create_ing_provider_session_control, PaymentInitiationDependencies
from ing_anaf_sdk.fiscal_retry_approval import _utc, _time, _rev, consume_fiscal_retry, FiscalReviewRequired
from ing_anaf_sdk.fiscal_submission import _snapshot, submit_fiscal_document
from ing_anaf_sdk.extended_status import _safe_positive, verify_extended_payment_status
from ing_anaf_sdk.registry_identity import parse_registry_identifiers
from ing_anaf_sdk.submission_worker import run_fiscal_submission_batch
from ing_anaf_sdk.renewal_period import _valid_date, renewal_period_fingerprint
from ing_anaf_sdk.status_evidence import interpret_anaf_status, messages_for_upload
from ing_anaf_sdk.refund_lifecycle import execute_authorized_refund
from ing_anaf_sdk.fiscal_attempt_reaper import reap_expired_fiscal_attempts
from ing_anaf_sdk.oauth_rotation import rotate_refresh_token
from ing_anaf_sdk.strict_json import parse_strict_provider_json
from test_company_details import fixture as company_fixture, result as company_result, RECORD, NOW
from test_official_read_only_evidence import fixture as official_fixture, TARGET
from test_fiscal_submission import fixture as submission_fixture, INPUT as SUBMISSION
from test_payment_initiation import fixture as initiation_fixture, set_session, run as initiate, URL
from test_fiscal_numbering_refund import fixture as refund_fixture, REQUEST
from test_oauth_rotation import fixture as rotation_fixture, GOOD, BLOCK
from test_ing_webpay_status_transport import fixture as status_fixture, INPUT as STATUS_INPUT
from test_ing_webpay_status_matcher import EXPECTED, PAID
from test_anaf_client import Transport

MAX = 9007199254740991


class RemainingStatusTests(unittest.TestCase):
    def test_exact_status_table_and_types(self):
        labels=("Registered but unpaid","Preauthorized","Authorized","Cancelled",
                "Reversed","Authentication in progress","Rejected")
        for code,label in enumerate(labels):
            for value in (code,float(code),str(code)):
                self.assertEqual(order_status_label(value),label)
                self.assertEqual(payment_verdict(value),"paid" if code==2 else "unpaid")
                self.assertEqual(classify_payment_outcome(value),(
                    "paid" if code==2 else "failed" if code in (3,4,6) else "pending"))
        for value in (7,-1,True,False,"07"," 2",None,2.5):
            self.assertEqual(order_status_label(value),"Unknown")
            self.assertEqual(payment_verdict(value),"unpaid")
            self.assertEqual(classify_payment_outcome(value),"pending")

    def test_exact_numeric_domain_and_evidence_keys(self):
        for value in (1,MAX):
            self.assertTrue(_safe_positive(value))
            expected={"orderNumber":"order","amountMinor":value,"currency":"RON"}
            response={**expected,"orderStatus":2,"depositAmountMinor":value}
            self.assertEqual(verify_extended_payment_status(response,expected),{"kind":"verified"})
            for left,right in (({**response,1:"unexpected"},expected),(response,{**expected,1:"unexpected"})):
                self.assertEqual(verify_extended_payment_status(left,right),
                                 {"kind":"review_required","reason":"invalid_evidence"})
        for value in (0,-1,MAX+1,True):
            self.assertFalse(_safe_positive(value))
        self.assertEqual(_number(str(MAX)),MAX)
        self.assertIsNone(_number(str(MAX+1)))
        self.assertIsNone(_number("1"*17))
        matcher=create_ing_webpay_status_matcher()
        self.assertEqual(matcher.match({"expected":EXPECTED,"response":{**PAID,"OrderStatus":7}}),
                         {"status":"invalid_response"})

    def test_registry_and_calendar_rejections(self):
        empty={"tradeRegisterNumber":None,"tradeRegisterFormat":None,"euid":None}
        for raw in (""," ","J"*64,"J"*65,"J"*257):
            self.assertEqual(parse_registry_identifiers(raw),empty)
        for value in (None,1,"2026-1-01","2026-02-30","20261128"):
            self.assertFalse(_valid_date(value))
        self.assertTrue(_valid_date("2024-02-29"))
        with self.assertRaisesRegex(ValueError,"Invalid renewal-period commitment"):
            renewal_period_fingerprint(None)

    def test_anaf_message_inventory_and_status(self):
        rows=[{"id":str(i+1),"requestId":"1"} for i in range(10000)]
        self.assertEqual(messages_for_upload(rows,"1"),rows)
        with self.assertRaisesRegex(ValueError,"Invalid ANAF message inventory"):
            messages_for_upload(rows+[{"id":"10001","requestId":"1"}],"1")
        for value in (None,""):
            self.assertEqual(interpret_anaf_status({"status":"in prelucrare","downloadId":value}),
                             {"kind":"processing"})
        for value in ("123","other",0,False,[]):
            self.assertEqual(interpret_anaf_status({"status":"in prelucrare","downloadId":value}),
                             {"kind":"unknown"})

    def test_timeout_and_nested_json_contract(self):
        with patch.dict("os.environ",{"ANAF_TIMEOUT_MS":"0"}):
            self.assertEqual(anaf_timeout_ms(),30000)
        with patch.dict("os.environ",{"ANAF_TIMEOUT_MS":"0.5"}):
            self.assertEqual(anaf_timeout_ms(),0.5)
        for opening,closing in (("[","]"),('{"x":',"}")):
            raw=opening*64+"0"+closing*64
            self.assertIsNotNone(parse_strict_provider_json(raw))
            with self.assertRaises(ValueError):
                parse_strict_provider_json(opening*65+"0"+closing*65)


class RemainingTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_company_clock_timeout_status_and_county_fallback(self):
        t=company_fixture()
        for bad in (None,datetime(2026,1,1)):
            with self.assertRaisesRegex(AnafExplicitError,"aware lookup date"):
                await lookup_company("12345674",t,lambda:bad)
        t.request.assert_not_awaited()
        observed=[]
        async def immediate(deadline,callback):
            observed.append(deadline)
            return await callback()
        loop=asyncio.get_running_loop()
        with patch.object(loop,"time",return_value=100.0),patch(
                "ing_anaf_sdk.company_details.anaf_timeout_ms",return_value=1234),patch(
                "ing_anaf_sdk.company_details._await_before",side_effect=immediate):
            await lookup_company("12345674",t,lambda:NOW)
        self.assertEqual(observed,[101.234])
        for status in (200,299):
            self.assertIsNotNone(await lookup_company("12345674",company_fixture(status=status),lambda:NOW))
        for status in (199,300):
            with self.assertRaises(AnafAmbiguousError):
                await lookup_company("12345674",company_fixture(status=status),lambda:NOW)
        address={**RECORD["adresa_sediu_social"],"scod_JudetAuto":"invalid"}
        t=company_fixture(company_result(adresa_sediu_social=address))
        self.assertEqual((await lookup_company("12345674",t,lambda:NOW))["county"],"RO-B")

    async def test_basic_transport_exact_default_and_malformed_payload(self):
        opts,creds,http=status_fixture()
        default=TransportOptions(opts.environment,opts.account_scope,creds,http)
        self.assertEqual(default.timeout_ms,5000)
        self.assertFalse(hasattr(default,"__dict__"))
        self.assertNotIn(repr(creds),repr(default))
        for a,b,expected in ((1,True,False),(0,False,False),(1,1.0,True),("1",1,False)):
            self.assertIs(_same(a,b),expected)
        for v in (" ","~","a"*30):
            self.assertTrue(_credential(v))
        for v in ("\x1f","\x7f","","a"*31):
            self.assertFalse(_credential(v))
        for body in (b"[]",b"null",b"1"):
            http.request.return_value=HttpResponse(200,body)
            self.assertEqual(await create_ing_webpay_status_transport(default).read(STATUS_INPUT),
                             {"status":"outcome_unknown"})

    async def test_anaf_http_rejects_redirect_without_acknowledgement(self):
        transport=Transport(HttpResponse(299,b"ok"))
        client=create_anaf_client(AnafConfig("synthetic-token","12"),transport)
        self.assertEqual((await client._request("fixture")).status,299)
        for status in (300,399):
            transport.response=HttpResponse(status,b"ok")
            with self.assertRaises(AnafAmbiguousError):
                await client._request("fixture")


class RemainingFiscalTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_lookup_windows_and_exact_archive_scope(self):
        for days in (None,1,60):
            f=official_fixture()
            args={} if days is None else {"days":days}
            r=await verify_official_fiscal_evidence(**f,**args)
            self.assertEqual(r["kind"],"verified")
            f["client"].list_messages.assert_awaited_once_with(30 if days is None else days)
            prefix=hashlib.sha256(TARGET["issuerCui"].encode()).hexdigest()[:24]
            f["storage"].put.assert_awaited_once_with(
                f'official/{prefix}/{TARGET["uploadIndex"]}/{r["sha256"]}.zip',
                f["client"].download.return_value)
        for days in (0,61):
            f=official_fixture()
            self.assertEqual(await verify_official_fiscal_evidence(**f,days=days),
                             {"kind":"hold","reason":"invalid_message_lookup_window"})
            f["client"].status.assert_not_awaited()

    async def test_retry_utc_and_archive_key_exact_limits(self):
        for value in (None,1,datetime(2026,1,1)):
            self.assertIsNone(_utc(value))
            self.assertFalse(_time(value))
        self.assertTrue(_time(NOW))
        self.assertEqual(_utc(NOW.astimezone(timezone(timedelta(hours=2)))),NOW)
        self.assertTrue(_rev(MAX))
        self.assertFalse(_rev(MAX+1))
        data=b"<Invoice/>"
        for key in ("x","x"*1024):
            row={"newAttemptId":"attempt","issuerCui":"12","archiveKey":key,
                 "xmlSha256":hashlib.sha256(data).hexdigest()}
            store=SimpleNamespace(consume=AsyncMock(return_value=row))
            read=AsyncMock(return_value=data)
            self.assertEqual(await consume_fiscal_retry(store,decision_id="decision",
                operator_id="operator",read_archive=read),row)
            read.assert_awaited_once_with(key)
        for key in ("","x"*1025):
            store=SimpleNamespace(consume=AsyncMock(return_value={**row,"archiveKey":key}))
            read=AsyncMock(return_value=data)
            with self.assertRaises(FiscalReviewRequired):
                await consume_fiscal_retry(store,decision_id="decision",operator_id="operator",read_archive=read)
            read.assert_not_awaited()

    async def test_submission_snapshot_limits_and_rejection_receipt(self):
        for raw in (None,[],{**SUBMISSION,1:"unexpected"}):
            with self.assertRaisesRegex(ValueError,"Invalid fiscal submission request"):
                _snapshot(raw)
        self.assertEqual(len(_snapshot({**SUBMISSION,"xml":"x"*5000000})["xml"]),5000000)
        with self.assertRaises(ValueError):
            _snapshot({**SUBMISSION,"xml":"x"*5000001})
        f=submission_fixture()
        self.assertFalse(hasattr(f.ports,"__dict__"))
        with self.assertRaises(AttributeError):
            f.ports.store=None
        f.ports.transport.upload.side_effect=None
        f.ports.transport.upload.return_value={"kind":"verified_rejection","reason":"x"}
        self.assertEqual(await submit_fiscal_document(f.input,f.ports),{"kind":"verified_rejection"})
        f.ports.store.mark_verified_rejection.assert_awaited_once_with(f.input["submissionId"],"x")

    async def test_worker_defaults_and_reaper_shape(self):
        store=SimpleNamespace(claim_prepared=AsyncMock(return_value=[]))
        handler=SimpleNamespace(process=AsyncMock())
        args=dict(store=store,handler=handler,now=NOW,worker_id="worker")
        self.assertEqual(await run_fiscal_submission_batch(**args),{"claimed":0,"processed":0,"reviewRequired":0})
        store.claim_prepared.assert_not_awaited()
        self.assertEqual(await run_fiscal_submission_batch(**args,enabled=True),{"claimed":0,"processed":0,"reviewRequired":0})
        request=store.claim_prepared.call_args.args[0]
        self.assertEqual(request["maxCount"],20)
        self.assertEqual(request["leaseUntil"],NOW+timedelta(seconds=60))
        valid={"attemptId":"a","state":"prepared","riskAuthorized":False}
        for rows in ({},[valid,{**valid,"attemptId":"b"}]):
            reaper=SimpleNamespace(list_expired=AsyncMock(return_value=rows),transition=AsyncMock())
            with self.assertRaisesRegex(ValueError,"Invalid bounded fiscal reaper batch"):
                await reap_expired_fiscal_attempts(reaper,now=NOW,limit=1)
            reaper.transition.assert_not_awaited()


class RemainingLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_payment_control_and_default_entropy(self):
        for code in (False,True,"0",None,0,2):
            c=create_ing_provider_session_control(AsyncMock(return_value={"orderStatus":code}))
            expected="payable" if type(code) is int and code==0 else "in_progress" if type(code) is int and code==2 else "unknown"
            self.assertEqual(await c["readState"]({"providerOrderId":"order"}),expected)
        f=initiation_fixture()
        deps=PaymentInitiationDependencies(f.store,{},lambda _:True)
        self.assertFalse(hasattr(deps,"__dict__"))
        with self.assertRaises(AttributeError):
            deps.store=None
        with patch("ing_anaf_sdk.payment_initiation.secrets.token_hex",return_value="test") as entropy:
            self.assertEqual(deps.new_attempt_ref(),"test")
            entropy.assert_called_once_with(16)
        set_session(f,providerOrderId="order",checkoutUrl=URL)
        self.assertEqual(await initiate(f,control={}),{"kind":"manual_review"})
        f.input["createSession"].assert_not_awaited()

    async def test_refund_exact_positive_and_safe_amounts(self):
        for amount in (1,MAX):
            f=refund_fixture()
            self.assertEqual(await execute_authorized_refund({**REQUEST,"amountMinor":amount},**f),
                             {"kind":"succeeded"})
            self.assertEqual(f["transport"].refund.call_args.args[0]["amountMinor"],amount)
        for amount in (0,MAX+1):
            f=refund_fixture()
            with self.assertRaises(ValueError):
                await execute_authorized_refund({**REQUEST,"amountMinor":amount},**f)
            f["authorize"].assert_not_awaited()

    async def test_rotation_expired_token_is_not_accepted(self):
        f=rotation_fixture()
        f["exchange"].return_value={**GOOD,"expiresAt":datetime(2000,1,1,tzinfo=timezone.utc)}
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].persist.assert_not_awaited()
