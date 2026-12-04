"""Exact ING payment and transport boundary regressions, synthetic I/O only."""
import asyncio
import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs

from ing_anaf_sdk.http_transport import HttpResponse, _checked_response, _await_before
from ing_anaf_sdk.ing_client import (
    IngConfig, IngExplicitError, IngAmbiguousError, create_ing_webpay_client,
    config_from_environment, format_ing_date, mandate_end_date,
)
from ing_anaf_sdk.ing_webpay_status_matcher import safe_integer, bounded_id
from ing_anaf_sdk.ing_webpay_status_transport import create_ing_webpay_status_transport
from test_ing_client import Transport, reply
from test_ing_webpay_status_matcher import EXPECTED, PAID, match
from test_ing_webpay_status_transport import INPUT, RESPONSE, NORMAL, UNKNOWN, fixture

MAX_SAFE = 9007199254740991


class ResponseMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    def test_exact_status_and_body_range(self):
        for status in (100, 599):
            for body in (b"", b"x"):
                response = HttpResponse(status, body, False)
                snapshot = _checked_response(response, 1)
                self.assertEqual(snapshot, response)
                self.assertIsNot(snapshot, response)
        for response in (
            HttpResponse(99, b""), HttpResponse(600, b""),
            HttpResponse(True, b""), HttpResponse(200, b"xx"),
            HttpResponse(200, bytearray(b"x")), HttpResponse(200, b"x", 1),
        ):
            with self.assertRaises(ValueError):
                _checked_response(response, 1)

    async def test_exact_elapsed_deadline_prevents_dispatch(self):
        called = []
        async def start():
            called.append(True)
            return "synthetic"
        loop = asyncio.get_running_loop()
        with patch.object(loop, "time", return_value=100.0):
            with self.assertRaises(TimeoutError):
                await _await_before(100.0, start)
        self.assertEqual(called, [])
        self.assertEqual(await _await_before(loop.time() + 10, start), "synthetic")
        self.assertEqual(called, [True])


class MatcherMutationBoundaries(unittest.TestCase):
    def test_safe_integer_and_identifier_exact_bounds(self):
        for value in (-MAX_SAFE, 0, MAX_SAFE, float(MAX_SAFE), 1.0):
            self.assertTrue(safe_integer(value))
        for value in (-MAX_SAFE - 1, MAX_SAFE + 1, 0.5, True, float("inf"), float("nan")):
            self.assertFalse(safe_integer(value))
        for value in ("a", "a" * 128, "_-"):
            self.assertTrue(bounded_id(value))
        for value in ("", "a" * 129, "a.b"):
            self.assertFalse(bounded_id(value))

    def test_exact_amount_and_deposit_at_safe_ceiling(self):
        for amount in (1, MAX_SAFE):
            expected = {**EXPECTED, "amountMinor": amount, "externalOrderId": "a" * 128}
            for encoded in (amount, str(amount), "000" + str(amount)):
                response = {**PAID, "Amount": encoded, "depositAmount": encoded, "OrderNumber": "a"}
                self.assertEqual(match(expected, response), {
                    "status": "matched_success",
                    "observation": {
                        "provider": "ing_webpay", "requestedExternalOrderId": "a" * 128,
                        "providerOrderNumber": "a", "providerStatus": 2,
                        "amountMinor": amount, "depositedAmountMinor": amount, "currency": "RON",
                    },
                })
            for field in ("Amount", "depositAmount"):
                self.assertEqual(match(expected, {**PAID, "Amount": amount, "depositAmount": amount,
                                                  field: str(MAX_SAFE + 1)}),
                                 {"status": "invalid_response"})
        self.assertEqual(match(response={**PAID, "ErrorCode": str(MAX_SAFE)}),
                         {"status": "provider_error", "errorCode": MAX_SAFE})

    def test_utf16_provider_order_boundary(self):
        for value in ("a", "a" * 32, "\U0001f600" * 16):
            self.assertEqual(match(response={**PAID, "OrderNumber": value})["observation"]["providerOrderNumber"], value)
        for value in ("", "a" * 33, "\U0001f600" * 16 + "a", "x\x1fy", "x\x7fy"):
            self.assertEqual(match(response={**PAID, "OrderNumber": value}), {"status": "invalid_response"})


class IngWireMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = IngConfig("u", "p", merchant_supplies_order_number=True)
        self.registration = {"errorCode": 0, "orderId": "order",
            "formUrl": "https://securepay-uat.ing.ro/mpi_uat/merchants/test/payment_en.html?mdOrder=order"}
        self.params = dict(order_number="a", amount_minor=1, currency="EUR",
                           description="x", return_url="https://merchant.example.test/return")

    async def test_exact_registration_limits_and_wire_values(self):
        t = Transport(reply(self.registration))
        c = create_ing_webpay_client(self.config, t)
        base = "https://merchant.example.test/"
        url = base + "x" * (2048 - len(base))
        params = {**self.params, "order_number": "a" * 128, "amount_minor": MAX_SAFE,
                  "description": "\U0001f600" * 127 + "x", "return_url": url,
                  "client_id": "c" * 128, "reconciliation_id": "1234567890abcdefghijklmnopqrst"}
        self.assertEqual(await c.initiate(**params), {
            "orderId": "order", "formUrl": self.registration["formUrl"],
        })
        req = t.calls[-1]
        self.assertEqual(req["timeout_ms"], 20000)
        self.assertEqual(req["max_bytes"], 262144)
        fields = parse_qs(req["body"].decode())
        self.assertEqual(fields["amount"], [str(MAX_SAFE)])
        self.assertEqual(fields["currency"], ["978"])
        self.assertEqual(fields["orderNumber"], [params["order_number"]])
        self.assertEqual(fields["returnUrl"], [url])
        self.assertEqual(fields["description"], [params["description"]])
        self.assertEqual(fields["reconciliationId"], ["abcdefghijklmnopqrst"])
        self.assertEqual(fields["orderBundle"], ["{}"])
        self.assertEqual(json.loads(fields["jsonParams"][0]), {"FORCE_3DS2": "true"})
        for changes in ({"order_number": "a" * 129}, {"amount_minor": MAX_SAFE + 1},
                        {"description": "\U0001f600" * 128}, {"return_url": url + "x"},
                        {"client_id": "a" * 129}, {"reconciliation_id": "a" * 129}):
            with self.assertRaises(IngExplicitError):
                await c.initiate(**{**params, **changes})
        self.assertEqual(len(t.calls), 1)

    async def test_exact_capture_and_http_ack_boundaries(self):
        t = Transport(reply({"errorCode": 0}, 200))
        c = create_ing_webpay_client(self.config, t)
        for status, amount in ((200, 0), (299, MAX_SAFE)):
            t.response = reply({"errorCode": 0}, status)
            await c.capture("a" * 64, amount)
            self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["amount"], [str(amount)])
        for status in (199, 300, 399, 400):
            t.response = reply({"errorCode": 0}, status)
            with self.assertRaises(IngAmbiguousError):
                await c.capture("order", 0)
        t.calls.clear()
        for order, amount in (("a" * 65, 0), ("order", -1), ("order", MAX_SAFE + 1)):
            with self.assertRaises(IngExplicitError):
                await c.capture(order, amount)
        self.assertEqual(t.calls, [])

    async def test_error_code_exact_numeric_bounds(self):
        t = Transport(reply({"errorCode": 99999999}))
        c = create_ing_webpay_client(self.config, t)
        for value in (99999999, "99999999", "7"):
            t.response = reply({"errorCode": value})
            with self.assertRaises(IngExplicitError) as caught:
                await c.status("order")
            self.assertEqual(caught.exception.code, str(value))
            self.assertIs(caught.exception.retryable, value == "7")
        for value in (100000000, "100000000", -1, True):
            t.response = reply({"errorCode": value})
            with self.assertRaises(IngAmbiguousError):
                await c.status("order")

    def test_default_timeout_and_utc_rollover(self):
        env = {"ING_API_USER": "u", "ING_API_PASSWORD": "p"}
        self.assertEqual(config_from_environment(env).timeout_ms, 20000)
        d = datetime(2026, 1, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(format_ing_date(d), "20251231")
        self.assertEqual(format_ing_date(mandate_end_date(d)), "20281231")


class BasicTransportMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_wire_budget_and_deadline_units(self):
        opts, creds, http = fixture()
        deadlines = []
        async def immediate(deadline, start):
            deadlines.append(deadline)
            return await start()
        loop = asyncio.get_running_loop()
        body = json.dumps(RESPONSE).encode().ljust(16384, b" ")
        http.request.return_value = HttpResponse(200, body)
        creds.return_value = {"userName": " ", "password": "~" * 30}
        for timeout in (1, 20000):
            deadlines.clear()
            with patch.object(loop, "time", return_value=100.0):
                with patch("ing_anaf_sdk.ing_webpay_status_transport._await_before", side_effect=immediate):
                    result = await create_ing_webpay_status_transport(replace(opts, timeout_ms=timeout)).read(INPUT)
            self.assertEqual(result, {"status": "received", "requestedExternalOrderId": INPUT["externalOrderId"], "response": NORMAL})
            self.assertEqual(deadlines, [100.0 + timeout / 1000] * 2)
            req = http.request.call_args.kwargs
            self.assertEqual(req["timeout_ms"], timeout)
            self.assertEqual(req["max_bytes"], 16384)
            self.assertEqual(parse_qs(req["body"].decode())["userName"], [" "])
        http.request.return_value = HttpResponse(200, body + b" ")
        self.assertEqual(await create_ing_webpay_status_transport(opts).read(INPUT), UNKNOWN)

    async def test_alias_exact_types_and_missing_canonical(self):
        opts, _, http = fixture()
        transport = create_ing_webpay_status_transport(opts)
        for alias, value in (("orderStatus", 2), ("orderStatus", 2.0), ("errorCode", "0")):
            http.request.return_value = HttpResponse(200, json.dumps({**RESPONSE, alias: value}).encode())
            self.assertEqual((await transport.read(INPUT))["response"], NORMAL)
        for response in ({**RESPONSE, "orderStatus": "2"}, {**RESPONSE, "orderStatus": True},
                         {**{k: v for k, v in RESPONSE.items() if k != "OrderStatus"}, "orderStatus": 2}):
            http.request.return_value = HttpResponse(200, json.dumps(response).encode())
            self.assertEqual(await transport.read(INPUT), UNKNOWN)
