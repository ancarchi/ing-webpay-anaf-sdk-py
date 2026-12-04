"""M07-A2: residual archive, ING wire, and commercial source boundaries."""
import asyncio
import copy
import hashlib
import json
import random
import struct
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs

from ing_anaf_sdk.archive_evidence import (
    MAX_ARCHIVE_BYTES, MAX_UNCOMPRESSED_BYTES, bounded_archive_bytes,
    inspect_fiscal_zip, archive_official_fiscal_response,
)
from ing_anaf_sdk.fiscal_source_preflight import _copy, prepare_fiscal_source_candidate
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.ing_client import (
    IngConfig, IngExplicitError, IngAmbiguousError, create_ing_webpay_client,
    config_from_environment, _validate_hosted_checkout, _secure_return_url,
    _integer, mandate_end_date,
)
from test_archive_evidence import BASE as ZIP, C, E, member, mutate, zip_of, fixture
from test_fiscal_source_preflight import BASE, LINE, PRICE, TAX
from test_ing_client import Transport, reply

MAX_SAFE = 9007199254740991
INVALID = {"status":"blocked","reason":"INVALID_SOURCE"}
MISMATCH = {"status":"blocked","reason":"COMMERCIAL_EVIDENCE_MISMATCH"}


class ResidualArchiveTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_empty_eocd_and_admission_messages(self):
        for size in (0, 21, 10*1024*1024+1):
            with self.assertRaisesRegex(ValueError, "Invalid fiscal ZIP size"):
                bounded_archive_bytes(bytes(size))
        self.assertEqual(MAX_ARCHIVE_BYTES, 10485760)
        self.assertEqual(MAX_UNCOMPRESSED_BYTES, 33554432)
        empty=struct.pack("<IHHHHIIH",0x06054b50,0,0,0,0,0,0,0)
        with self.assertRaisesRegex(ValueError,"Unsupported ZIP layout"):
            inspect_fiscal_zip(empty)
        for size in (0,1,65534,65535):
            raw=zip_of(member("a",b"data"),comment=b"x"*size)
            self.assertEqual(inspect_fiscal_zip(raw)["sha256"],hashlib.sha256(raw).hexdigest())

    def test_exact_extra_and_sentinel_diagnostics(self):
        for trailing in (b"x",b"xx",b"xxx"):
            with self.assertRaisesRegex(ValueError,"Truncated ZIP extra field"):
                inspect_fiscal_zip(zip_of(member("a",extra=trailing)))
        exact=struct.pack("<HH",0x1234,0)
        raw=zip_of(member("a",extra=exact),member("b",extra=exact))
        self.assertEqual(inspect_fiscal_zip(raw)["memberNames"],["a","b"])
        for offset in (E+12,E+16):
            with self.assertRaisesRegex(ValueError,"Invalid ZIP directory range"):
                inspect_fiscal_zip(mutate((offset,"I",0xffffffff)))
        for offset in (C+20,C+24,C+42):
            with self.assertRaisesRegex(ValueError,"Unsupported or unsafe ZIP member"):
                inspect_fiscal_zip(mutate((offset,"I",0xffffffff)))
        # A local header reference exactly at the central directory is unsafe.
        with self.assertRaisesRegex(ValueError,"Unsupported or unsafe ZIP member"):
            inspect_fiscal_zip(mutate((C+42,"I",C)))

    def test_deflate_and_adjacent_empty_entries(self):
        for payload in (b"",b"x",b"data"*16):
            raw=zip_of(member("first",payload,method=8),member("second",b""))
            self.assertEqual(inspect_fiscal_zip(raw)["declaredExpandedBytes"],len(payload))
            self.assertEqual(inspect_fiscal_zip(raw)["memberNames"],["first","second"])

    def test_expanded_bytes_limit(self):
        # Independent literal contract. Pseudorandom prefix keeps the compression
        # ratio below 200:1; bounded synthetic data, no filesystem extraction.
        prefix=random.Random(27).randbytes(256*1024)
        limit=32*1024*1024
        raw=zip_of(member("a",prefix+bytes(limit-len(prefix)),method=8))
        self.assertEqual(inspect_fiscal_zip(raw)["declaredExpandedBytes"],limit)
        raw=zip_of(member("a",prefix+bytes(limit+1-len(prefix)),method=8))
        with self.assertRaisesRegex(ValueError,"ZIP expanded content exceeds limit"):
            inspect_fiscal_zip(raw)

    async def test_default_lookup_and_unverified_result(self):
        f=fixture()
        result=await archive_official_fiscal_response(**f)
        f["client"].list_messages.assert_awaited_once_with(30)
        self.assertEqual(result["signature"],"unverified")
        self.assertEqual(result["documentStatus"],"ok")
        self.assertEqual(result["sha256"],hashlib.sha256(ZIP).hexdigest())


class ResidualIngTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config=IngConfig("synthetic-user","synthetic-password",merchant_supplies_order_number=True)
        self.url="https://securepay-uat.ing.ro/mpi_uat/merchants/test/payment_en.html?mdOrder=order"
        self.params={"order_number":"test","amount_minor":1,"currency":"RON",
                     "description":"test","return_url":"https://merchant.example.test/return"}

    def test_config_contract_and_integer_domain(self):
        c=IngConfig("u","p")
        self.assertFalse(c.production)
        self.assertFalse(c.merchant_supplies_order_number)
        self.assertFalse(c.reverse_enabled)
        self.assertFalse(hasattr(c,"__dict__"))
        with self.assertRaises(AttributeError):
            c.production=True
        env={"ING_API_USER":"u","ING_API_PASSWORD":"p","ING_TIMEOUT_MS":"1"}
        self.assertEqual(config_from_environment(env).timeout_ms,1)
        self.assertEqual(config_from_environment({**env,"ING_TIMEOUT_MS":"0"}).timeout_ms,20000)
        for x in (-MAX_SAFE,MAX_SAFE,0):
            self.assertTrue(_integer(x))
        for x in (-MAX_SAFE-1,MAX_SAFE+1,True):
            self.assertFalse(_integer(x))
        start=datetime(2024,2,29,tzinfo=timezone.utc)
        self.assertEqual(mandate_end_date(start),datetime(2027,3,1,tzinfo=timezone.utc))

    def test_checkout_admission_and_return_url(self):
        base="https://securepay-uat.ing.ro:443/mpi_uat/merchants/"
        suffix="/payment_en.html?mdOrder=order"
        exact=base+"a"*(2048-len(base)-len(suffix))+suffix
        _validate_hosted_checkout(exact,self.config,"order")
        with self.assertRaisesRegex(IngAmbiguousError,"Invalid hosted checkout reference"):
            _validate_hosted_checkout(exact.replace(suffix,"a"+suffix),self.config,"order")
        for value,order in (("", "order"),(" "+self.url,"order"),(self.url,"bad order")):
            with self.assertRaisesRegex(IngAmbiguousError,"Invalid hosted checkout reference"):
                _validate_hosted_checkout(value,self.config,order)
        for segment in (".","..","%2e","%2E%2e"):
            with self.assertRaisesRegex(IngAmbiguousError,"Untrusted or mismatched"):
                _validate_hosted_checkout(base+segment+suffix,self.config,"order")
        for port in (442,444):
            with self.assertRaisesRegex(IngAmbiguousError,"Untrusted or mismatched"):
                _validate_hosted_checkout(exact.replace(":443",f":{port}"),self.config,"order")
        for url in ("https://merchant.example.test/a b","https://merchant.example.test/a\\b",
                    "https://merchant.example.test/a\tb","https://merchant.example.test/a\x7fb"):
            with self.assertRaisesRegex(IngExplicitError,"Invalid payment return URL"):
                _secure_return_url(url)

    async def test_provider_status_and_exact_dispatch_budget(self):
        transport=Transport(reply({"errorCode":0}))
        loop=asyncio.get_running_loop()
        deadlines=[]
        async def immediate(deadline,start):
            deadlines.append(deadline)
            return await start()
        for timeout in (1,60000):
            c=create_ing_webpay_client(replace(self.config,timeout_ms=timeout),transport)
            with patch.object(loop,"time",return_value=100.0),patch(
                    "ing_anaf_sdk.ing_client._await_before",side_effect=immediate):
                await c.capture("order")
            self.assertEqual(deadlines[-1],100.0+timeout/1000)
            req=transport.calls[-1]
            self.assertEqual(req["timeout_ms"],timeout)
            self.assertEqual(req["max_bytes"],262144)
        c=create_ing_webpay_client(self.config,transport)
        for status in (300,399):
            transport.response=reply({"errorCode":0},status)
            with self.assertRaisesRegex(IngAmbiguousError,"request or response could not be verified"):
                await c.capture("order")
        for status in (199,400):
            transport.response=reply({"errorCode":0},status)
            with self.assertRaisesRegex(IngAmbiguousError,f"HTTP {status}"):
                await c.capture("order")
        transport.response=HttpResponse(200,b'{"errorCode":0}',True)
        with self.assertRaisesRegex(IngAmbiguousError,"request or response could not be verified"):
            await c.capture("order")
        body=b'{"errorCode":0}'.ljust(262144,b" ")
        transport.response=HttpResponse(200,body)
        await c.capture("order")
        transport.response=HttpResponse(200,body+b" ")
        with self.assertRaises(IngAmbiguousError):
            await c.capture("order")

    async def test_registration_and_charge_correlation(self):
        transport=Transport(reply({"errorCode":0,"orderId":"order","formUrl":self.url}))
        c=create_ing_webpay_client(self.config,transport)
        for missing in ("orderId","formUrl"):
            payload={"errorCode":0,"orderId":"order","formUrl":self.url}
            del payload[missing]
            transport.response=reply(payload)
            with self.assertRaisesRegex(IngAmbiguousError,"incomplete registration response"):
                await c.initiate(**self.params)
        transport.response=reply({"errorCode":0,"orderId":"order","formUrl":self.url})
        start=datetime(2026,1,1,tzinfo=timezone.utc)
        end=datetime(2027,1,1,tzinfo=timezone.utc)
        for correlation in (None,"correlation"):
            await c.initiate(**self.params,recurrence=(start,end),reconciliation_id=correlation)
            fields=parse_qs(transport.calls[-1]["body"].decode())
            self.assertEqual(json.loads(fields["jsonParams"][0])["InternalTransactionID"],correlation or "test")
            self.assertEqual(fields["clientId"],["0"])
        before=len(transport.calls)
        with self.assertRaisesRegex(IngExplicitError,"Invalid recurring mandate dates"):
            await c.initiate(**self.params,recurrence=(start,start))
        self.assertEqual(len(transport.calls),before)
        charge={"order_number":"test","amount_minor":1,"currency":"RON","binding_id":"b","recurrence_id":"r"}
        for correlation in (None,"correlation"):
            await c.charge_with_binding(**charge,reconciliation_id=correlation)
            fields=parse_qs(transport.calls[-1]["body"].decode(),keep_blank_values=True)
            self.assertEqual(json.loads(fields["jsonParams"][0])["InternalTransactionID"],correlation or "test")
            if correlation is None:
                self.assertNotIn("reconciliationId",fields)
            else:
                self.assertEqual(fields["reconciliationId"],[correlation])
        before=len(transport.calls)
        for invalid in ("","bad id","x"*129):
            with self.assertRaisesRegex(IngExplicitError,"Invalid reconciliation identifier"):
                await c.charge_with_binding(**charge,reconciliation_id=invalid)
        self.assertEqual(len(transport.calls),before)


class ResidualPreflightTests(unittest.TestCase):
    def test_copy_depth_and_exact_node_budget(self):
        exact={str(i):[0]*128 for i in range(31)}
        exact["31"]=[0]*95
        self.assertEqual(_copy(exact),exact)
        over={**exact,"31":[0]*96}
        self.assertIsNone(_copy(over))
        node=0
        for _ in range(6):
            node={"k":node}
        self.assertEqual(_copy(node),node)
        self.assertIsNone(_copy({"k":node}))
        for value in (-MAX_SAFE,MAX_SAFE,float(MAX_SAFE),-float(MAX_SAFE),0):
            self.assertEqual(_copy({"value":value}),{"value":value})
        for value in (-MAX_SAFE-1,MAX_SAFE+1,float(MAX_SAFE+1)):
            self.assertIsNone(_copy({"value":value}))
        self.assertIsNone(_copy([]))

    def test_exact_128_lines_and_profiles(self):
        source=copy.deepcopy(BASE)
        source["order"]["lines"]=[{**LINE,"lineId":f"line-{i:03d}","skuId":f"sku-{i:03d}"} for i in range(128)]
        source["pricing"]["lines"]=[{**l,"unitPriceMinor":1,"lineGrossMinor":1} for l in source["order"]["lines"]]
        source["pricing"]["grossTotalMinor"]=128
        source["taxProfiles"]=[{**TAX,"skuId":l["skuId"],"vatRateBasisPoints":0} for l in source["order"]["lines"]]
        r=prepare_fiscal_source_candidate(source)
        self.assertEqual(r["status"],"candidate_only")
        self.assertEqual(len(r["candidate"]["lines"]),128)
        self.assertEqual(r["candidate"]["grossAmountMinor"],128)
        source["taxProfiles"].append({**TAX,"skuId":"extra"})
        self.assertEqual(prepare_fiscal_source_candidate(source),INVALID)

    def test_quantity_free_and_zero_total_contract(self):
        source=copy.deepcopy(BASE)
        source["order"]["lines"]=[{**LINE,"quantity":3}]
        source["pricing"]["lines"]=[{**PRICE,"quantity":3,"unitPriceMinor":7,"lineGrossMinor":21}]
        source["pricing"]["grossTotalMinor"]=21
        source["taxProfiles"]=[{**TAX,"vatRateBasisPoints":0}]
        r=prepare_fiscal_source_candidate(source)
        self.assertEqual(r["status"],"candidate_only")
        self.assertEqual(r["candidate"]["netAmountMinor"],21)
        source["order"]["lines"]=[{**LINE,"kind":"promotional_free"}]
        source["pricing"]["lines"]=[{**source["order"]["lines"][0],"unitPriceMinor":0,"lineGrossMinor":0}]
        source["pricing"]["grossTotalMinor"]=0
        self.assertEqual(prepare_fiscal_source_candidate(source),MISMATCH)
        source["order"]["lines"].append({**LINE,"lineId":"paid"})
        source["pricing"]["lines"].append({**LINE,"lineId":"paid","unitPriceMinor":1,"lineGrossMinor":1})
        source["pricing"]["grossTotalMinor"]=1
        self.assertEqual(prepare_fiscal_source_candidate(source)["status"],"candidate_only")
        source["pricing"]["lines"][1]["unitPriceMinor"]=0
        source["pricing"]["lines"][1]["lineGrossMinor"]=0
        source["pricing"]["lines"].append({**LINE,"lineId":"paid2","unitPriceMinor":1,"lineGrossMinor":1})
        source["order"]["lines"].append({**LINE,"lineId":"paid2"})
        self.assertEqual(prepare_fiscal_source_candidate(source),MISMATCH)

    def test_independent_unicode_fingerprint(self):
        source=copy.deepcopy(BASE)
        source["buyer"]["name"]="Client Știință"
        r=prepare_fiscal_source_candidate(source)
        self.assertEqual(r["status"],"candidate_only")
        candidate=dict(r["candidate"])
        candidate["buyer"]=dict(candidate["buyer"])
        candidate["lines"]=[dict(l) for l in candidate["lines"]]
        canonical=json.dumps(["fiscal-preflight:v2",candidate],ensure_ascii=False,separators=(",",":"))
        self.assertIn("Ș",canonical)
        self.assertEqual(r["fingerprint"],hashlib.sha256(canonical.encode()).hexdigest())
