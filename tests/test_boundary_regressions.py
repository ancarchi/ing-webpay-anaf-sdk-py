"""Regression coverage of concrete boundary gaps from the first local campaign."""
import asyncio
from datetime import datetime
import hashlib
import hmac
import unittest
from unittest.mock import AsyncMock,Mock
from types import SimpleNamespace

import test_anaf_client as anaf
import test_combined_evidence as combined
import test_fiscal_late_response as late
import test_issuer_credentials as issuer
import test_renewal_period as renewal
import test_secret_vault as vault
import test_fiscal_buyer as buyer
import test_vat_ubl as vat
import test_verify_provider_payment as payment
from ing_anaf_sdk.anaf_header import parse_anaf_header
from ing_anaf_sdk.fiscal_numbering import allocate_fiscal_number
from ing_anaf_sdk.http_transport import BoundedHttpTransport,_await_before
from ing_anaf_sdk.ing_client import format_ing_date,mandate_end_date
from ing_anaf_sdk.ing_webpay_status_transport import create_ing_webpay_status_transport
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
from ing_anaf_sdk.oauth_body import read_oauth_body
from ing_anaf_sdk.status_evidence import interpret_anaf_status,messages_for_upload
from ing_anaf_sdk.financial_audit_chain import create_financial_audit_chain,AUDIT_GENESIS_DIGEST

class BoundaryRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_anaf_exact_scalar_normalization_and_error_classification(self):
        t=anaf.Transport(anaf.reply({"mesaje":[{"id":55.0,"tip":"FACTURA","id_solicitare":42.0,"data_creare":True,"detalii":[False,{"x":1},None]}]}))
        c=anaf.create_anaf_client(anaf.AnafConfig("synthetic-token","12"),t)
        self.assertEqual(await c.list_messages(1),[{"id":"55","messageType":"FACTURA","requestId":"42","createdAt":"true","details":"false,[object Object],"}])
        t.response=anaf.HttpResponse(400,b"{}")
        with self.assertRaises(anaf.AnafExplicitError):await c.status("42")
        t.response=anaf.HttpResponse(200,b'<header errorMessage="rejected"/>')
        with self.assertRaises(anaf.AnafExplicitError):await c.status("42")
        for raw in (b"{",b"\xff"):
            t.response=anaf.HttpResponse(200,raw)
            with self.assertRaises(anaf.AnafAmbiguousError):await c.list_messages(1)
        count=len(t.calls)
        with self.assertRaises(anaf.AnafExplicitError):await c.upload("<Invoice>\ud800</Invoice>","UBL",False)
        self.assertEqual(len(t.calls),count)

    async def test_nonliteral_sequence_series_and_transport_bounds(self):
        store=SimpleNamespace(next=AsyncMock())
        with self.assertRaises(ValueError):await allocate_fiscal_number(store,123,2026)
        store.next.assert_not_awaited()
        start=Mock(side_effect=AssertionError("expired request dispatched"))
        with self.assertRaises(TimeoutError):await _await_before(asyncio.get_running_loop().time()-1,start)
        start.assert_not_called()
        with self.assertRaises(ValueError):
            await BoundedHttpTransport().request(method="GET",url="https://example.test",headers={},body=None,timeout_ms=1000,max_bytes=0)

    def test_strict_header_and_status_boundaries(self):
        self.assertIsNone(parse_anaf_header('<header a="\ud800"/>'))
        self.assertIsNone(parse_anaf_header('<header' + ''.join(f' a{i}="x"' for i in range(65)) + '/>'))
        for value in (None,[],{"status":1}):
            self.assertEqual(interpret_anaf_status(value),{"kind":"unknown"})
        for rows,index in (([],None),({}, "12"),([{}]*10001,"12")):
            with self.assertRaises(ValueError):messages_for_upload(rows,index)
        self.assertEqual(read_oauth_body(b"a"*65536),"a"*65536)
        with self.assertRaises(ValueError):read_oauth_body(b"a"*65537)

    def test_ing_numeric_and_configuration_boundaries(self):
        matcher=create_ing_webpay_status_matcher()
        expected={"externalOrderId":"order-1","amountMinor":100,"currency":"RON"}
        for code in ("10000000000000000","9007199254740992"):
            self.assertEqual(matcher.match({"expected":expected,"response":{"ErrorCode":code}}),{"status":"invalid_response"})
        with self.assertRaises(ValueError):create_ing_webpay_status_transport({})
        for fn in (format_ing_date,mandate_end_date):
            with self.assertRaises(ValueError):fn(datetime(2026,1,1))

    def test_combined_evidence_rejects_nonliteral_fields(self):
        for raw in (None,{1:"value"}, {"expected":{**combined.EXPECTED,1:1},"extended":combined.EXT}):
            self.assertEqual(combined.verify(raw),{"kind":"review_required","reason":"invalid_evidence"})
        self.assertEqual(combined.combined(expected={**combined.EXPECTED,"bindingId":123}),{"kind":"review_required","reason":"invalid_evidence"})

    async def test_capture_invalid_observation_never_authorizes_provider_write(self):
        f=combined.fixture()
        self.assertEqual(await combined.capture(None,f),combined.REVIEW)
        f.authorize.assert_not_awaited()
        f.transport.status.return_value=[]
        self.assertEqual(await combined.capture(combined.ORDER,f),combined.REVIEW)
        f.transport.capture.assert_not_awaited()
        f.store.record_verified.assert_not_awaited()
        f=combined.fixture()
        f.transport.status.side_effect=[combined.AUTHORIZED,[]]
        f.store.mark_unknown.side_effect=ConnectionError()
        self.assertEqual(await combined.capture(combined.ORDER,f),combined.REVIEW)
        f.transport.capture.assert_awaited_once()
        f.store.mark_unknown.assert_awaited_once()
        f.store.record_verified.assert_not_awaited()

    async def test_missing_late_receipt_or_ledger(self):
        f=late.fixture()
        f["store"].read_attempt.return_value=None
        self.assertEqual(await late.reconcile(**f),late.review("attempt_identity_unverified"))
        f["transport"].original_receipt.assert_not_awaited()
        f=late.fixture()
        f["transport"].original_receipt.return_value={"kind":"unavailable"}
        self.assertEqual(await late.reconcile(**f),late.review("authenticated_receipt_unavailable"))
        f["store"].reconcile.assert_not_awaited()

    async def test_issuer_malformed_prior_and_token_pair(self):
        s,c,_=issuer.fixture()
        self.assertEqual(c.readonly_active_key_id,"v1")
        with self.assertRaises(ValueError):issuer.create({})
        with self.assertRaises(ValueError):c.normalize_scope(None)
        with self.assertRaises(ValueError):await issuer.save(s,c,issuer.SCOPE,{"accessToken":"synthetic"})
        s.read.assert_not_awaited()
        s.read.side_effect=None
        s.read.return_value=[]
        with self.assertRaises(ValueError):await issuer.save(s,c,issuer.SCOPE,issuer.TOKENS)
        s.compare_and_swap.assert_not_awaited()

    async def test_unknown_renewal_claim_is_not_a_reservation(self):
        s=renewal.store(None)
        self.assertEqual(await renewal.reserve(s,renewal.COMMIT),{"kind":"manual_review"})
        s.mark_unknown.assert_not_awaited()

    def test_secret_envelope_and_utf16_limit(self):
        v=vault.make()
        with self.assertRaises(ValueError):v.encrypt("\U0001f600"*2049,"merchant")
        e=v.encrypt("binding","merchant")
        for value in (None,"x"*11001):
            with self.assertRaises(ValueError):v.decrypt({**e,"envelope":value},"merchant")

    def test_buyer_registration_roundtrip_and_invalid_display(self):
        c=buyer.create(buyer.KEY,"account","document")
        validated=buyer.validate({**buyer.COMPANY,"registrationNumber":"J-TEST"})
        stored=buyer.snapshot(validated["profile"],c)
        self.assertEqual(stored["registrationNumber"],"J-TEST")
        self.assertEqual(buyer.restore(stored,c),validated)
        self.assertIn("type",buyer.validate({**buyer.COMPANY,"type":None})["fields"])
        with self.assertRaises(ValueError):buyer.display({})

    def test_fiscal_document_rejects_nonrecord_and_xml_controls(self):
        for raw in (None,[],{**vat.DOC,"issuer":{**vat.PARTY,"address":None}},{**vat.DOC,"issuer":{**vat.PARTY,"partyType":None}},{**vat.DOC,"issuer":{**vat.PARTY,"name":"A\x00B"}}):
            with self.assertRaises(vat.FiscalValidationError):vat.invoice(raw)
        with self.assertRaises(vat.FiscalValidationError):vat.totals(None)

    async def test_payment_recovery_rejects_untrusted_adapter_data(self):
        d=payment.dependencies()
        matcher=SimpleNamespace(match=Mock(return_value=None))
        from dataclasses import replace
        d=replace(d,matcher=matcher)
        self.assertEqual(await payment.verify(d),payment.UNKNOWN)
        d.evidence.record.assert_not_awaited()
        f=payment.fixture()
        f.read_attempt.return_value={**payment.ROW,"binding":[]}
        self.assertEqual(await payment.recover(payment.SCOPE,f),payment.UNKNOWN)
        f.bind_recovered.assert_not_awaited()
        f=payment.fixture()
        f.verification.binding.read.return_value={"status":"missing"}
        self.assertEqual(await payment.recover(payment.SCOPE,f),payment.UNKNOWN)
        f.verification.transport.read.assert_not_awaited()

    def test_financial_audit_exponent_canonicalization(self):
        key=bytes([19])*32
        c=create_financial_audit_chain(key)
        event={"sequence":1,"operationId":"operation","actorId":"actor","kind":"payment","ledgerKinds":[],"details":{"large":1e21,"small":1e-7}}
        raw='["financial-audit-chain:v1","'+AUDIT_GENESIS_DIGEST+'",1,"operation","actor","payment",[],[["large",1e+21],["small",1e-7]]]'
        signed=c.sign(event,AUDIT_GENESIS_DIGEST)
        self.assertEqual(signed["digest"],hmac.new(key,raw.encode(),hashlib.sha256).hexdigest())
        self.assertTrue(c.verify(signed,AUDIT_GENESIS_DIGEST))
