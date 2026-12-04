"""Offline generative invariants. Run explicitly, never on import or via normal CI."""
import hashlib
import io
import json
import unittest
import zipfile
from hypothesis import given, settings, strategies as st
from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse
from ing_anaf_sdk.anaf_header import parse_anaf_header
from ing_anaf_sdk.archive_evidence import inspect_fiscal_zip
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
from ing_anaf_sdk.extended_status import verify_extended_payment_status
from ing_anaf_sdk.vat_ubl import calculate_fiscal_totals
from ing_anaf_sdk.renewal_period import renewal_period_fingerprint
from ing_anaf_sdk.secret_vault import create_secret_vault,SecretVaultConfig
from ing_anaf_sdk.financial_audit_chain import create_financial_audit_chain,AUDIT_GENESIS_DIGEST
MAX=9007199254740991
TEXT=st.text(alphabet=st.characters(exclude_categories=("Cs",)),max_size=64)
SCALAR=st.none() | st.booleans() | st.integers(-MAX,MAX) | TEXT
JSON=st.recursive(SCALAR,lambda c:st.lists(c,max_size=5)|st.dictionaries(TEXT,c,max_size=5),max_leaves=30)
ID=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",min_size=1,max_size=32)
AMOUNT=st.integers(1,MAX)
CURRENCY=st.sampled_from(["RON","EUR"])

class PropertyTests(unittest.TestCase):
    @settings(max_examples=300,deadline=None,derandomize=True)
    @given(JSON)
    def test_json_roundtrip(self,value):
        self.assertEqual(parse(json.dumps(value,ensure_ascii=True,allow_nan=False)),value)

    @settings(max_examples=200,deadline=None,derandomize=True)
    @given(st.integers(32,126),SCALAR,SCALAR)
    def test_duplicate_decoded_key_never_accepted(self,code,a,b):
        key=json.dumps(chr(code))
        escaped='"\\u%04x"'%code
        with self.assertRaises(ValueError):
            parse("{"+key+":"+json.dumps(a)+","+escaped+":"+json.dumps(b)+"}")

    @settings(max_examples=200,deadline=None,derandomize=True)
    @given(st.integers(1,10**20))
    def test_anaf_exact_receipt_header(self,n):
        index=str(n)
        value='<header ExecutionStatus="0" index_incarcare="'+index+'"/>'
        self.assertEqual(parse_anaf_header(value),{"ExecutionStatus":"0","index_incarcare":index})
        for raw in ("<wrapper>"+value+"</wrapper>",value+"junk",value[:-2]+' index_incarcare="999"/>'):
            self.assertIsNone(parse_anaf_header(raw))

    @settings(max_examples=300,deadline=None,derandomize=True)
    @given(AMOUNT,CURRENCY,ID,st.integers(0,6),st.integers(0,MAX))
    def test_basic_payment_economic_oracle(self,amount,currency,order,status,deposit):
        expected={"externalOrderId":"synthetic","amountMinor":amount,"currency":currency}
        response={"ErrorCode":0,"OrderStatus":status,"OrderNumber":order,"Amount":amount,"depositAmount":deposit,"currency":946 if currency=="RON" else 978}
        matcher=create_ing_webpay_status_matcher()
        result=matcher.match({"expected":expected,"response":response})
        should_verify=status==2 and amount==deposit
        self.assertEqual(result["status"]=="matched_success",should_verify)
        response["OrderStatus"]=2;response["depositAmount"]=amount
        self.assertEqual(matcher.match({"expected":expected,"response":response})["status"],"matched_success")
        for patch in ({"Amount":0},{"currency":978 if currency=="RON" else 946},{"depositAmount":amount-1},{"ErrorCode":7},{"OrderStatus":True}):
            self.assertNotEqual(matcher.match({"expected":expected,"response":{**response,**patch}})["status"],"matched_success")

    @settings(max_examples=250,deadline=None,derandomize=True)
    @given(AMOUNT,CURRENCY,ID)
    def test_extended_optional_identity_is_binding(self,amount,currency,identity):
        expected={"orderNumber":identity,"amountMinor":amount,"currency":currency,"bindingId":"binding-a","clientId":"client-a","recurrenceId":"recurrence-a"}
        received={**expected,"orderStatus":2,"depositAmountMinor":amount}
        self.assertEqual(verify_extended_payment_status(received,expected),{"kind":"verified"})
        for field in ("orderNumber","amountMinor","currency","bindingId","clientId","recurrenceId","depositAmountMinor","orderStatus"):
            mutated=dict(received);mutated.pop(field)
            self.assertEqual(verify_extended_payment_status(mutated,expected)["kind"],"review_required")

    @settings(max_examples=300,deadline=None,derandomize=True)
    @given(st.lists(st.tuples(st.integers(1,100),st.integers(0,1_000_000),st.integers(0,10000)),min_size=1,max_size=20))
    def test_vat_integer_oracle(self,rows):
        lines=[{"quantity":q,"unitNetAmountMinor":u,"vatRateBasisPoints":r} for q,u,r in rows]
        net=sum(q*u for q,u,r in rows)
        vat=sum((q*u*r+5000)//10000 for q,u,r in rows)
        self.assertEqual(calculate_fiscal_totals({"lines":lines}),{"netAmountMinor":net,"vatAmountMinor":vat,"grossAmountMinor":net+vat})
        self.assertEqual(calculate_fiscal_totals({"lines":lines[::-1]}),calculate_fiscal_totals({"lines":lines}))

    @settings(max_examples=200,deadline=None,derandomize=True)
    @given(AMOUNT,CURRENCY,ID)
    def test_renewal_commitment_changes_with_economics(self,amount,currency,scope):
        original={"accountScope":scope,"subscriptionId":"synthetic-sub","periodStart":"2026-01-01","periodEnd":"2026-02-01","amountMinor":amount,"currency":currency,"consentVersion":"v1"}
        digest=renewal_period_fingerprint(original)
        self.assertEqual(digest,renewal_period_fingerprint(dict(reversed(list(original.items())))))
        for patch in ({"amountMinor":amount-1 if amount>1 else 2},{"currency":"EUR" if currency=="RON" else "RON"},{"consentVersion":"v2"},{"periodEnd":"2026-03-01"},{"accountScope":scope+"x"}):
            self.assertNotEqual(digest,renewal_period_fingerprint({**original,**patch}))

    @settings(max_examples=150,deadline=None,derandomize=True)
    @given(st.text(alphabet=st.characters(exclude_categories=("Cs",)),min_size=1,max_size=256),ID)
    def test_vault_roundtrip_and_cross_scope_rejection(self,value,scope):
        vault=create_secret_vault(SecretVaultConfig("v1",{"v1":bytes([11])*32},bytes([22])*32,"synthetic"))
        record=vault.encrypt(value,scope)
        self.assertEqual(vault.decrypt(record,scope),value)
        with self.assertRaises(ValueError):vault.decrypt(record,scope+"x")
        self.assertNotEqual(vault.fingerprint(value,scope),vault.fingerprint(value,scope+"x"))

    @settings(max_examples=200,deadline=None,derandomize=True)
    @given(st.integers(-MAX,MAX),TEXT)
    def test_audit_independent_mutation_and_checkpoint(self,amount,note):
        chain=create_financial_audit_chain(bytes([23])*32)
        event={"sequence":1,"operationId":"op","actorId":"actor","kind":"payment","ledgerKinds":["operation"],"details":{"amount":amount,"note":note}}
        signed=chain.sign(event,AUDIT_GENESIS_DIGEST)
        cp={"sequence":1,"digest":signed["digest"]}
        self.assertTrue(chain.verify_complete_chain([signed],cp))
        self.assertFalse(chain.verify_complete_chain([],cp))
        event["details"]["amount"]=amount-1 if amount>-MAX else amount+1
        self.assertFalse(chain.verify({**signed,"event":event},AUDIT_GENESIS_DIGEST))
        self.assertTrue(chain.verify_complete_chain([signed],cp))

    @settings(max_examples=150,deadline=None,derandomize=True)
    @given(st.binary(min_size=1,max_size=1024))
    def test_zip_exact_custody_and_corruption(self,payload):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z:
            z.writestr("invoice.xml",payload)
        raw=stream.getvalue()
        result=inspect_fiscal_zip(raw)
        self.assertEqual(result["sha256"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["memberNames"],["invoice.xml"])
        self.assertEqual(result["declaredExpandedBytes"],len(payload))
        offset=30+len("invoice.xml")
        mutated=bytearray(raw);mutated[offset]^=1
        with self.assertRaises(ValueError):inspect_fiscal_zip(mutated)
