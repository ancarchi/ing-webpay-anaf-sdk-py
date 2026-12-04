"""bounded byte transport, no provider calls."""
import json,unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.validator import ANAF_VALIDATOR_BASE_URL,AnafValidationUnavailable,detect_fiscal_validation_standard as detect,validate_anaf_xml as validate
INVOICE='<?xml version="1.0" encoding="UTF-8"?><Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>'
CREDIT='<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"/>'
def respond(body,status=200,*,raw=False,redirected=False):
    return SimpleNamespace(request=AsyncMock(return_value=HttpResponse(status,body if raw else json.dumps(body).encode(),redirected)))
class ValidatorTests(unittest.IsolatedAsyncioTestCase):
    def test_detect(self):
        self.assertEqual(detect(INVOICE),"FACT1");self.assertEqual(detect(CREDIT),"FCN")
        for xml in ("<Order/>","<!DOCTYPE xml><Invoice/>","<!ENTITY test 'x'><Invoice/>",""):
            with self.assertRaises(AnafValidationUnavailable): detect(xml)
    async def test_authoritative_status_and_route(self):
        msg="codEroare=BR-RO-101; report successful"
        t=respond({"stare":"nok","Messages":[{"message":msg}]})
        self.assertEqual(await validate(INVOICE,t),{"valid":False,"standard":"FACT1","messages":[msg],"ruleCodes":["BR-RO-101"]})
        self.assertEqual(t.request.call_args.kwargs["url"],ANAF_VALIDATOR_BASE_URL+"/FACT1")
        self.assertEqual(t.request.call_args.kwargs["body"],INVOICE.encode())
        self.assertEqual(t.request.call_args.kwargs["method"],"POST")
        t=respond({"stare":"ok","Messages":[]})
        self.assertEqual(await validate(CREDIT,t),{"valid":True,"standard":"FCN","messages":[],"ruleCodes":[]})
        self.assertEqual(t.request.call_args.kwargs["url"],ANAF_VALIDATOR_BASE_URL+"/FCN")
    async def test_invalid_envelopes(self):
        for body in ({"stare":"pending"},{},[],None,False,123,"text",{"stare":"ok","Messages":"invalid"}):
            with self.assertRaises(AnafValidationUnavailable): await validate(INVOICE,respond(body))
        for raw in (b"<html>error</html>",b'{"stare":"nok","stare":"ok"}',b"\xff",b"x"*1100000):
            with self.assertRaises(AnafValidationUnavailable): await validate(INVOICE,respond(raw,raw=True))
        for t in (respond({},503),respond({"stare":"ok"},redirected=True),SimpleNamespace(request=AsyncMock(side_effect=ConnectionError()))):
            with self.assertRaises(AnafValidationUnavailable): await validate(INVOICE,t)
    async def test_message_limits_and_codes(self):
        for messages in ([{}]*257,[None],[[]],[{"message":42}],[{"message":"x"*5000}]):
            with self.assertRaises(AnafValidationUnavailable): await validate(INVOICE,respond({"stare":"ok","Messages":messages}))
        t=respond({"stare":"nok","Messages":[{},{"message":""},{"message":"warning"},{"message":"codEroare=RULE-1"},{"message":"codEroare=RULE-1"}]})
        self.assertEqual(await validate(INVOICE,t),{"valid":False,"standard":"FACT1","messages":["warning","codEroare=RULE-1","codEroare=RULE-1"],"ruleCodes":["RULE-1"]})
    async def test_request_and_response_size(self):
        t=respond({})
        for xml in ("","<Invoice>"+"x"*(5*1024*1024)+"</Invoice>"):
            with self.assertRaises(AnafValidationUnavailable): await validate(xml,t)
        t.request.assert_not_awaited()
        body=b'{"stare":"ok"}'.ljust(1048576,b" ")
        self.assertTrue((await validate(INVOICE,respond(body,raw=True)))["valid"])
        with self.assertRaises(AnafValidationUnavailable): await validate(INVOICE,respond(body+b" ",raw=True))


    async def test_invalid_xml_encoding_and_nonliteral_envelope(self):
        t=respond({"stare":"ok"})
        with self.assertRaises(AnafValidationUnavailable):await validate("<Invoice>\ud800</Invoice>",t)
        t.request.assert_not_awaited()
        payload=b'{"stare":"ok"}'
        for raw in (SimpleNamespace(status=200,body=payload,redirected=False),HttpResponse(200.0,payload),HttpResponse(200,bytearray(payload)),HttpResponse(200,payload,0)):
            with self.assertRaises(AnafValidationUnavailable):
                await validate(INVOICE,SimpleNamespace(request=AsyncMock(return_value=raw)))
