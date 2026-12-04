"""no payment authority from raw data."""
import json,unittest
from types import MappingProxyType
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
EXPECTED={"externalOrderId":"ing-order-123","amountMinor":22000,"currency":"RON"}
PAID={"ErrorCode":"0","ErrorMessage":"Success","OrderNumber":"merchant-order-123","OrderStatus":2,"Amount":22000,"depositAmount":22000,"currency":"946","expiration":"203012","cardholderName":"MUST NOT ESCAPE","approvalCode":"synthetic-approval","Pan":"****0080"}
def match(expected=EXPECTED,response=PAID):return create_ing_webpay_status_matcher().match({"expected":expected,"response":response})
class MatcherTests(unittest.TestCase):
    def test_exact_economics_and_redaction(self):
        result=match()
        self.assertEqual(result,{"status":"matched_success","observation":{"provider":"ing_webpay","requestedExternalOrderId":"ing-order-123","providerOrderNumber":"merchant-order-123","providerStatus":2,"amountMinor":22000,"depositedAmountMinor":22000,"currency":"RON"}})
        raw=json.dumps(result)
        for text in ("MUST NOT ESCAPE","****0080","203012","synthetic-approval",'"verified"','"evidence"'):self.assertNotIn(text,raw)
    def test_status_matrix(self):
        for code in (0,1,5,3,4,6):
            self.assertEqual(match(response={**PAID,"OrderStatus":code,"depositAmount":0}),{"status":"pending" if code in (0,1,5) else "not_paid","providerStatus":code})
        for code in ("5","2"):
            self.assertEqual(match(response={**PAID,"ErrorCode":code,"OrderStatus":6 if code=="2" else 2}),{"status":"provider_error","errorCode":int(code)})
    def test_economic_mismatch(self):
        for patch,reason in (({"Amount":21999,"depositAmount":21999},"amount"),({"depositAmount":21999},"deposit_amount"),({"currency":"978"},"currency")):
            self.assertEqual(match(response={**PAID,**patch}),{"status":"mismatch","reason":reason})
        self.assertEqual(match({**EXPECTED,"currency":"EUR"},{**PAID,"currency":978})["observation"]["currency"],"EUR")
        self.assertEqual(match({**EXPECTED,"currency":"EUR"})["reason"],"currency")
    def test_invalid_response(self):
        invalid=[None,{},123,True,"response",[],{"errorCode":"0","orderStatus":2,"amount":22000,"currency":"946","orderNumber":"merchant-order-123"}]
        invalid.extend({**PAID,**p} for p in ({"ErrorCode":None},{"OrderStatus":None},{"OrderStatus":7},{"OrderStatus":"bad"},{"Amount":9007199254740992},{"Amount":-1},{"Amount":1.5},{"Amount":0},{"Amount":"bad"},{"Amount":"22000.0"},{"depositAmount":None},{"depositAmount":"bad"},{"currency":None},{"currency":"bad"},{"ErrorCode":True},{"ErrorCode":"-1"},{"OrderNumber":None},{"OrderNumber":123},{"OrderNumber":""},{"OrderNumber":"x"*33},{"OrderNumber":"a\nb"},{"OrderNumber":"a\x7fb"}))
        for raw in invalid:self.assertEqual(match(response=raw),{"status":"invalid_response"})
        self.assertEqual(match(response={**PAID,"OrderNumber":"x"*32})["status"],"matched_success")
        self.assertEqual(match(response={**PAID,"OrderStatus":"2","Amount":"22000","depositAmount":"22000","currency":946})["status"],"matched_success")
    def test_invalid_expected(self):
        for p in ({"externalOrderId":""},{"externalOrderId":"bad order"},{"amountMinor":0},{"amountMinor":9007199254740992},{"amountMinor":True},{"currency":"USD"}):
            self.assertEqual(match({**EXPECTED,**p}),{"status":"invalid_expected_payment"})
    def test_nonplain_objects(self):
        class Hostile(dict):
            def get(self,*args):raise AssertionError("Hostile accessor evaluated")
            def __getitem__(self,k):raise AssertionError("Hostile accessor evaluated")
        for data in (Hostile(PAID),MappingProxyType(PAID),{**PAID,1:"extra"}):
            self.assertEqual(match(response=data),{"status":"invalid_response"})
        self.assertEqual(match(expected=Hostile(EXPECTED)),{"status":"invalid_expected_payment"})
        self.assertEqual(create_ing_webpay_status_matcher().match(Hostile(expected=EXPECTED,response=PAID)),{"status":"invalid_response"})
