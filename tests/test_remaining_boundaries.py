"""Boundary regressions for the remaining measured coverage gaps."""
import asyncio
import os
import struct
import tempfile
import unittest
from dataclasses import replace
from datetime import date,timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch

import test_archive_evidence as z
import test_bank_evidence_archive as bank
import test_cius as cius
import test_local_fiscal_archive as local
import test_oauth_authorization as oauth
import test_payment_initiation as pay
import test_stale_attempt_reconciler as stale
import test_vat_ubl as vat
from ing_anaf_sdk import archive_evidence,local_fiscal_archive
from ing_anaf_sdk.fiscal_deadline import calculate_fiscal_due_date
from ing_anaf_sdk.fiscal_reversal import validate_fiscal_reversal
from ing_anaf_sdk.financial_audit_chain import _encode_canonical_json,create_financial_audit_chain,AUDIT_GENESIS_DIGEST
from ing_anaf_sdk.stale_attempt_reconciler import _limited,_Aborted

class RemainingBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_calendar_exhaustion_and_exact_last_day(self):
        start=date(2026,1,5)
        dates=[start+timedelta(days=i) for i in range(1,5001)]
        weekdays=[d for d in dates if d.weekday()<5]
        self.assertEqual(weekdays[-1],dates[-1])
        holidays=[d.isoformat() for d in weekdays[:-366]]
        self.assertEqual(calculate_fiscal_due_date(issue_date=start.isoformat(),days=366,basis="business",holidays=holidays),dates[-1].isoformat())
        with self.assertRaisesRegex(ValueError,"outside supported range"):
            calculate_fiscal_due_date(issue_date=start.isoformat(),days=366,basis="business",holidays=holidays+[dates[-1].isoformat()])

    def test_cius_source_and_money_bounds(self):
        for doc in (cius.invoice(issueDate="2026-1-01"),cius.invoice(supplier=None),cius.invoice(client={**cius.BUYER,"country":"1"}),cius.invoice(kind="unknown"),cius.invoice(lines=[None]),cius.credit(reverse={"number":"INV-000003","issueDate":"2026-08-25"}),cius.credit(reverse={"number":"INV-000001","issueDate":"2026-08-26"})):
            with self.assertRaises(cius.IncompleteFiscalDataError):cius.build(doc)
        row={"name":"Synthetic","quantity":1,"unitPrice":0}
        self.assertIn('<cbc:PriceAmount currencyID="RON">0.00</cbc:PriceAmount>',cius.build(cius.invoice(lines=[row]))["xml"])
        with self.assertRaises(cius.IncompleteFiscalDataError):
            cius.build(cius.invoice(lines=[{**row,"quantity":1e11,"unitPrice":1e11}]))
        with self.assertRaises(cius.IncompleteFiscalDataError):
            cius.build(cius.invoice(lines=[{**row,"unitPrice":6e20}]*2))

    def test_fiscal_reversal_and_audit_validation(self):
        with self.assertRaises(vat.FiscalValidationError):validate_fiscal_reversal(None)
        validate_fiscal_reversal({"creditNoteNumber":"CN-TEST","reversalIssueDate":"2026-11-24","originalInvoice":vat.DOC,"reason":"customer_refund"})
        for value in (9007199254740992,float("inf"),{}):
            with self.assertRaises(ValueError):_encode_canonical_json(value)
        c=create_financial_audit_chain(bytes([17])*32)
        event={"sequence":1,"operationId":"operation","actorId":"actor","kind":"payment","ledgerKinds":[],"details":{}}
        signed=c.sign(event,AUDIT_GENESIS_DIGEST)
        self.assertEqual(c._calculate(event,AUDIT_GENESIS_DIGEST),signed["digest"])
        malformed={**signed,"event":None}
        self.assertFalse(c.verify_chain([malformed]))
        self.assertFalse(c.verify_complete_chain([malformed],{"sequence":1,"digest":signed["digest"]}))

    def test_zip_corrupt_stream_and_directory_ranges(self):
        local_bytes,central=z.member(data=b"<Invoice/>",method=8)
        bad=bytearray(local_bytes)
        start=30+len("invoice.xml")
        bad[start]=0xff
        with self.assertRaises(ValueError):z.inspect(z.zip_of((bytes(bad),central)))
        with self.assertRaisesRegex(ValueError,"Invalid stored ZIP entry"):
            raw=bytearray(z.zip_of(z.member(data=b"1234")))
            struct.pack_into("<I",raw,z.C+4+24,5)
            z.inspect(bytes(raw))
        with patch.object(archive_evidence,"MAX_UNCOMPRESSED_BYTES",5):
            with self.assertRaisesRegex(ValueError,"expanded content exceeds limit"):
                z.inspect(z.zip_of(z.member(data=b"123456")))
        end=bytearray(z.BASE[z.E:])
        struct.pack_into("<I",end,12,z.E-z.C+1)
        with self.assertRaisesRegex(ValueError,"directory suffix"):
            z.inspect(z.BASE[:z.E]+b"x"+end)
        end=bytearray(z.BASE[z.E:])
        struct.pack_into("<I",end,16,z.C+1)
        with self.assertRaisesRegex(ValueError,"before ZIP directory"):
            z.inspect(z.BASE[:z.C]+b"x"+z.BASE[z.C:z.E]+end)
        inner,inner_dir=z.member("inner.xml",b"data")
        outer,outer_dir=z.member("outer.xml",inner)
        d=bytearray(inner_dir)
        struct.pack_into("<I",d,42,30+len("outer.xml"))
        entries=outer_dir+bytes(d)
        eocd=struct.pack("<IHHHHIIH",0x06054b50,0,0,2,2,len(entries),len(outer),0)
        with self.assertRaisesRegex(ValueError,"Overlapping ZIP member ranges"):
            z.inspect(outer+entries+eocd)

    async def test_bank_receipt_shapes(self):
        f=bank.fixture()
        for port in ("identify","archive","inspect"):
            for raw in (None,{"kind":123}):
                with self.subTest(port=port,raw=raw):
                    mock=Mock(return_value=raw) if port=="identify" else AsyncMock(return_value=raw)
                    with patch.object(f.archive,port,mock):
                        self.assertEqual(await bank.admission(f),bank.INTEGRITY)
                    f.manifest.register.assert_not_awaited()
        f=bank.fixture()
        await f.archive.archive(bank.C,bank.DATA)
        for port in ("identify","inspect"):
            mock=Mock(return_value=None) if port=="identify" else AsyncMock(return_value=None)
            with patch.object(f.archive,port,mock):
                self.assertEqual(await bank.audit(**bank.recovery(f)),bank.UNKNOWN)

    async def test_oauth_redirect_length(self):
        for uri in ("","https://example.test/"+"x"*2048):
            states=oauth.store()
            with self.assertRaises(oauth.AnafAuthorizationFlowError):
                await oauth.start(replace(oauth.APP,redirect_uri=uri),states)
            states.save.assert_not_awaited()

    async def test_payment_control_shapes_and_nonliteral_cancel(self):
        f=pay.fixture()
        for controls in (None,{"ing":None}):
            with self.assertRaises(ValueError):await pay.run(f,control=controls)
        f.store.reserve.assert_not_awaited()
        f=pay.fixture()
        pay.set_session(f,provider="old-provider",orderId="other",providerOrderId="old-bank",checkoutUrl=pay.URL)
        controls=pay.control(cancel=AsyncMock(return_value=True),provider="old-provider")
        self.assertEqual(await pay.run(f,control=controls),{"kind":"provider_switch_blocked","currentProvider":"old-provider"})
        f.store.close.assert_not_awaited()
        f.input["createSession"].assert_not_awaited()
        c=pay.ing_control(AsyncMock(return_value=None))
        self.assertEqual(await c["readState"]({**pay.ROW,"providerOrderId":"bank"}),"unknown")

    async def test_stale_abort_boundaries_and_control_shapes(self):
        for controls in (None,{"ing_webpay":None}):
            f=stale.fixture(controls=controls if controls is not None else {})
            with self.assertRaises(ValueError):await stale.run(replace(f,control=controls))
            f.store.list_stale.assert_not_awaited()
        signal=asyncio.Event()
        signal.set()
        call=Mock(side_effect=AssertionError("aborted provider called"))
        with self.assertRaises(_Aborted):await _limited(call,100,signal)
        call.assert_not_called()
        signal.clear()
        f=replace(stale.fixture([stale.attempt("a1"),stale.attempt("a2")]),signal=signal)
        async def release(*args):
            signal.set()
            return True
        f.store.release.side_effect=release
        result=await stale.run(f)
        self.assertTrue(result["aborted"])
        self.assertEqual(result["released"],1)
        f.store.release.assert_awaited_once()
        signal.clear()
        f=replace(stale.fixture(),signal=signal)
        async def decision(*args):
            signal.set()
            return "release"
        with patch("ing_anaf_sdk.stale_attempt_reconciler._decide",side_effect=decision):
            result=await stale.run(f)
        self.assertTrue(result["aborted"])
        f.store.release.assert_not_awaited()

    async def test_archive_os_failures_and_exact_replay(self):
        with tempfile.TemporaryDirectory() as root:
            config=local.LocalFiscalArchiveConfig(root,"tenant","key-1",bytes([42])*32)
            with self.assertRaises(ValueError):await local.create_local_fiscal_archive({})
            with patch.object(local_fiscal_archive.os,"name","nt"):
                with self.assertRaisesRegex(ValueError,"Safe file open unavailable"):
                    local_fiscal_archive.LocalFiscalArchive(config)
            a=await local.create_local_fiscal_archive(config)
            await a.put(local.KEY,local.VALUE)
            await a.put(local.KEY,local.VALUE)
            with self.assertRaisesRegex(ValueError,"write-once conflict"):await a.put(local.KEY,b"other")
            with patch.object(local_fiscal_archive.os,"read",side_effect=[b"",OSError("unexpected second read after EOF")]):
                with self.assertRaisesRegex(ValueError,"Truncated"):a._get(local.KEY)
            original=os.fstat
            calls=0
            def changing(fd):
                nonlocal calls
                info=original(fd)
                calls+=1
                if calls==3:return SimpleNamespace(st_size=info.st_size+1)
                return info
            with patch.object(local_fiscal_archive.os,"fstat",side_effect=changing):
                with self.assertRaisesRegex(ValueError,"object changed"):a._get(local.KEY)
            with a._directory() as fd:
                with self.assertRaisesRegex(ValueError,"payload"):a._put_at(fd,"new",b"")
                with patch.object(local_fiscal_archive.os,"write",side_effect=[0,OSError("unexpected second write after zero progress")]):
                    with self.assertRaisesRegex(OSError,"Incomplete archive write"):a._put_at(fd,"new",b"x")
                self.assertFalse(any(p.name.startswith(".tmp-") for p in Path(root).iterdir()))
                with patch.object(a,"_get_at",side_effect=FileNotFoundError),patch.object(local_fiscal_archive.os,"open",side_effect=FileExistsError):
                    with self.assertRaises(FileExistsError):a._put_at(fd,"new",b"x")
            self.assertEqual(await a.get(local.KEY),local.VALUE)
