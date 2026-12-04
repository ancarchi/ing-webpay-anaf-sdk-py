import unittest
from ing_anaf_sdk.payment_status import classify_payment_outcome, payment_verdict, order_status_label
from ing_anaf_sdk.strict_json import parse_strict_provider_json
from ing_anaf_sdk.fiscal_deadline import calculate_fiscal_due_date
from ing_anaf_sdk.fiscal_numbering import allocate_fiscal_number
from ing_anaf_sdk.registry_identity import parse_registry_identifiers
from ing_anaf_sdk.upload_response import parse_anaf_upload_acknowledgement
from ing_anaf_sdk.status_evidence import interpret_anaf_status, messages_for_upload
from ing_anaf_sdk.extended_status import verify_extended_payment_status


class FoundationTests(unittest.TestCase):
    def test_statuses(self):
        for i, outcome in enumerate(("pending", "pending", "paid", "failed", "failed", "pending", "failed")):
            for value in (i, str(i), float(i)):
                with self.subTest(value=value):
                    self.assertEqual(classify_payment_outcome(value), outcome)
                    self.assertEqual(payment_verdict(value), "paid" if i == 2 else "unpaid")
        for bad in (True, False, None, "02", " 2", "2.0", {}, [], float("nan"), 8):
            self.assertEqual(classify_payment_outcome(bad), "pending")
            self.assertEqual(order_status_label(bad), "Unknown")

    def test_json(self):
        self.assertEqual(parse_strict_provider_json('{"a":[1,{"b":true}]}'), {"a":[1,{"b":True}]})
        for bad in ('{"a":1,"a":2}', r'{"a":1,"\u0061":2}', '{"a":{"b":1,"b":2}}', 'NaN', 'Infinity', '[1,]', '1 2', '['*65+'0'+']'*65, '['*10000+']'*10000):
            with self.subTest(bad=bad[:100]), self.assertRaises(ValueError):
                parse_strict_provider_json(bad)
        self.assertEqual(parse_strict_provider_json('['*64+'0'+']'*64)[0][0][0][0][0] is not None, True)

    def test_deadline(self):
        self.assertEqual(calculate_fiscal_due_date(issue_date="2026-12-29", days=5, basis="calendar"), "2027-01-03")
        self.assertEqual(calculate_fiscal_due_date(issue_date="2026-11-27", days=2, basis="business", holidays=["2026-11-30","2026-12-01"]), "2026-12-03")
        for patch in ({"issue_date":"2026-02-30"}, {"issue_date":"1999-12-31"}, {"days":True}, {"days":0}, {"days":367}, {"days":1.5}, {"basis":"other"}, {"basis":"business"}, {"holidays":"bad"}, {"issue_date":"9999-12-31"}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                calculate_fiscal_due_date(**({"issue_date":"2026-11-24","days":1,"basis":"calendar"} | patch))

    def test_registry(self):
        self.assertEqual(parse_registry_identifiers(" j1/999999/2020 ")["tradeRegisterFormat"], "legacy")
        self.assertIsNone(parse_registry_identifiers("J1234567890123")["euid"])
        self.assertEqual(parse_registry_identifiers("ROONRC.J1234567890123")["euid"], "ROONRC.J1234567890123")
        for value in (None, 1, "J123", "ROONRC.X1234567890123", "J１２３４５６７８９０１２３"):
            self.assertIsNone(parse_registry_identifiers(value)["tradeRegisterNumber"])

    def test_upload(self):
        for xml in ('<header ExecutionStatus="0" index_incarcare="12345"/>', "<?xml version='1.0'?><header ExecutionStatus='0' index_incarcare='12345'></header>", '<a:header xmlns:a="urn:synthetic" ExecutionStatus="0" index_incarcare="12345"/>'):
            self.assertEqual(parse_anaf_upload_acknowledgement(xml), {"kind":"accepted","uploadIndex":"12345"})
        for xml in ('', '<header/>', '<header ExecutionStatus="1" index_incarcare="12345"/>', '<header ExecutionStatus="0" index_incarcare="12345" index_incarcare="999"/>', '<!DOCTYPE header><header ExecutionStatus="0" index_incarcare="12345"/>', '<header ExecutionStatus="0" index_incarcare="12345"/>trailing', '<header ExecutionStatus="0" index_incarcare="12345"><Errors/></header>', '<header ExecutionStatus="0" index_incarcare="12345" errorMessage="rejected"/>', '<bad:header ExecutionStatus="0" index_incarcare="12345"/>', '<header ExecutionStatus="0" index_incarcare="../../etc/passwd"/>', '<header ExecutionStatus="0" index_incarcare="12345" a:extra="x"/>'):
            with self.subTest(xml=xml):
                self.assertEqual(parse_anaf_upload_acknowledgement(xml)["kind"], "unverified")

    def test_anaf_status(self):
        self.assertEqual(interpret_anaf_status({"status":" IN PRELUCRARE "}), {"kind":"processing"})
        self.assertEqual(interpret_anaf_status({"status":"ok","downloadId":"12"}), {"kind":"ready","downloadId":"12"})
        self.assertEqual(interpret_anaf_status({"status":"nok","downloadId":"12"}), {"kind":"rejected","downloadId":"12"})
        for bad in ("", "../x", "１", None):
            self.assertEqual(interpret_anaf_status({"status":"ok","downloadId":bad}), {"kind":"unknown"})
        self.assertEqual(messages_for_upload([{"id":"1","requestId":"2"},{"id":"3","requestId":"1"}],"2"), [{"id":"1","requestId":"2"}])
        with self.assertRaisesRegex(ValueError,"Invalid ANAF message identity"):
            messages_for_upload([{"id":"1","requestId":"2"},{"id":"bad","requestId":"2"},{"id":"3","requestId":"1"}],"2")
        with self.assertRaises(ValueError):
            messages_for_upload([], "../x")

    def test_extended_status(self):
        expected = {"orderNumber":"synthetic-order","amountMinor":100,"currency":"RON","bindingId":"binding","recurrenceId":"recurrence","clientId":"client"}
        response = expected | {"orderStatus":2,"depositAmountMinor":100}
        self.assertEqual(verify_extended_payment_status(response, expected), {"kind":"verified"})
        for field, value, reason in (("orderStatus","2","not_authorized"),("orderNumber","other","order_mismatch"),("amountMinor",99,"amount_mismatch"),("currency","EUR","currency_mismatch"),("depositAmountMinor",None,"deposit_unverified"),("bindingId","other","binding_mismatch"),("recurrenceId","other","recurrence_mismatch"),("clientId","other","customer_mismatch")):
            with self.subTest(field=field):
                self.assertEqual(verify_extended_payment_status(response | {field:value}, expected), {"kind":"review_required","reason":reason})


class NumberingTests(unittest.IsolatedAsyncioTestCase):
    async def test_numbering(self):
        class Store:
            def __init__(self, value):
                self.value = value
                self.calls = []
            async def next(self, request):
                self.calls.append(request)
                return self.value
        store = Store(42)
        self.assertEqual(await allocate_fiscal_number(store, " inv ", 2026), "INV-2026-000042")
        self.assertEqual(store.calls, [{"series":"INV","year":2026}])
        for bad in (True, 0, 1.5, 1000000000, None):
            with self.assertRaises(ValueError):
                await allocate_fiscal_number(Store(bad), "INV", 2026)
        with self.assertRaises(ValueError):
            await allocate_fiscal_number(store, "../", 2026)
        self.assertEqual(len(store.calls), 1)
