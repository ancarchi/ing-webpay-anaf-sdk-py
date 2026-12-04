"""Tests for extended status."""
import unittest
from ing_anaf_sdk.extended_status import verify_extended_payment_status as verify
EXPECTED={"orderNumber":"ORDER-123","amountMinor":1500,"currency":"RON"}
RESPONSE={**EXPECTED,"orderStatus":2,"depositAmountMinor":1500}
class ExtendedStatusTests(unittest.TestCase):
    def test_verified(self):
        self.assertEqual(verify(RESPONSE,EXPECTED),{"kind":"verified"})
        self.assertEqual(verify({**RESPONSE,"currency":"EUR"},{**EXPECTED,"currency":"EUR"}),{"kind":"verified"})
    def test_mismatches(self):
        for patch,reason in [
            ({"depositAmountMinor":None},"deposit_unverified"),({"depositAmountMinor":1499},"deposit_unverified"),({"orderStatus":1},"not_authorized"),({"orderNumber":"other"},"order_mismatch"),({"amountMinor":500},"amount_mismatch"),({"currency":"EUR"},"currency_mismatch")
        ]:
            with self.subTest(patch=patch): self.assertEqual(verify({**RESPONSE,**patch},EXPECTED),{"kind":"review_required","reason":reason})
        self.assertEqual(verify({k:v for k,v in RESPONSE.items() if k!="depositAmountMinor"},EXPECTED)["kind"],"review_required")
    def test_invalid_identity_and_amount(self):
        for v in (123,"bad id",""):
            self.assertEqual(verify({**RESPONSE,"orderNumber":v},{**EXPECTED,"orderNumber":v}),{"kind":"review_required","reason":"order_mismatch"})
        for v in (0,-1,1.5,9007199254740992):
            self.assertEqual(verify({**RESPONSE,"amountMinor":v,"depositAmountMinor":v},{**EXPECTED,"amountMinor":v}),{"kind":"review_required","reason":"amount_mismatch"})
        self.assertEqual(verify(None,EXPECTED),{"kind":"review_required","reason":"invalid_evidence"})
        self.assertEqual(verify(RESPONSE,None),{"kind":"review_required","reason":"invalid_evidence"})
        self.assertEqual(verify({**RESPONSE,"currency":"USD"},{**EXPECTED,"currency":"USD"})["kind"],"review_required")
    def test_optional_recurring_bindings(self):
        self.assertEqual(verify(RESPONSE,{**EXPECTED,"bindingId":"required"})["kind"],"review_required")
        self.assertEqual(verify(RESPONSE,{**EXPECTED,"bindingId":""})["kind"],"review_required")
        for field in ("bindingId","recurrenceId","clientId"):
            self.assertEqual(verify(RESPONSE,{**EXPECTED,field:123}),{"kind":"review_required","reason":"invalid_evidence"})
            self.assertEqual(verify({**RESPONSE,field:"valid-id"},{**EXPECTED,field:"valid-id"}),{"kind":"verified"})


    def test_runtime_equality_cannot_forge_payment_evidence(self):
        from types import MappingProxyType
        class EqualAnything:
            def __eq__(self,other):
                raise AssertionError("Untrusted comparison invoked")
            def __ne__(self,other):
                raise AssertionError("Untrusted comparison invoked")
        class FakeString(str):
            def __eq__(self,other):
                raise AssertionError("Untrusted comparison invoked")
            def __ne__(self,other):
                raise AssertionError("Untrusted comparison invoked")
        expected={**EXPECTED,"bindingId":"binding"}
        received={**RESPONSE,"bindingId":"binding"}
        self.assertEqual(verify(MappingProxyType(received),MappingProxyType(expected)),{"kind":"verified"})
        for field in ("orderNumber","currency","bindingId"):
            for value in (EqualAnything(),FakeString(received[field])):
                self.assertEqual(verify({**received,field:value},expected)["kind"],"review_required")
                self.assertEqual(verify(received,{**expected,field:value})["kind"],"review_required")

    def test_combined_and_basic_runtime_comparison(self):
        from ing_anaf_sdk.combined_evidence import verify_combined_ing_payment
        from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
        class Fake:
            def __eq__(self,other):raise AssertionError("Untrusted comparison")
            def __ne__(self,other):raise AssertionError("Untrusted comparison")
        expected={**EXPECTED,"externalOrderId":"bank-123"}
        for field in ("orderNumber","currency"):
            self.assertEqual(verify_combined_ing_payment({"expected":expected,"extended":{**RESPONSE,field:Fake()}})["kind"],"review_required")
        matcher=create_ing_webpay_status_matcher()
        self.assertEqual(matcher.match({"expected":{**expected,"currency":Fake()},"response":{}}),{"status":"invalid_expected_payment"})
