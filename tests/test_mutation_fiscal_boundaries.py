"""Exact fiscal identity, arithmetic and preflight boundaries; synthetic fixtures only."""
import copy
import hashlib
import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ing_anaf_sdk.fiscal_identity import (
    normalize_cui, normalize_cnp, iso_county_code, cius_city_name,
    normalize_national_id_card,
)
from ing_anaf_sdk.fiscal_buyer import (
    validate_fiscal_buyer, create_fiscal_buyer_cipher, snapshot_fiscal_buyer,
    restore_fiscal_buyer, display_fiscal_buyer,
)
from ing_anaf_sdk.fiscal_deadline import calculate_fiscal_due_date
from ing_anaf_sdk.fiscal_numbering import allocate_fiscal_number
from ing_anaf_sdk.fiscal_source_preflight import prepare_fiscal_source_candidate
from ing_anaf_sdk.secret_vault import _decode
from ing_anaf_sdk.vat_ubl import (
    calculate_fiscal_totals, create_invoice_ubl, create_credit_note_ubl,
    FiscalValidationError,
)
from test_fiscal_buyer import COMPANY, PERSON, KEY, TAX_ID
from test_fiscal_source_preflight import BASE, LINE as SOURCE_LINE, PRICE, TAX
from test_vat_ubl import DOC, LINE as VAT_LINE, REF

MAX_SAFE = 9007199254740991


class IdentityMutationBoundaries(unittest.TestCase):
    def test_exact_raw_identity_limits(self):
        for fn, raw, expected in (
            (normalize_cui, COMPANY["companyCui"], COMPANY["companyCui"]),
            (normalize_cnp, TAX_ID, TAX_ID),
            (iso_county_code, "CJ", "RO-CJ"),
        ):
            exact = raw.rjust(256)
            self.assertEqual(fn(exact), expected)
            self.assertIsNone(fn(" " + exact))
        self.assertEqual(cius_city_name("a" * 256, "RO-CJ"), "a" * 256)
        self.assertIsNone(cius_city_name("a" * 257, "RO-CJ"))
        self.assertEqual(normalize_national_id_card("CJ".rjust(64), "123456".rjust(64)), "CJ123456")
        self.assertIsNone(normalize_national_id_card("CJ".rjust(65), "123456"))
        self.assertIsNone(normalize_national_id_card("CJ", "123456".rjust(65)))
        for sector in range(1, 7):
            self.assertEqual(cius_city_name(f"Sector {sector}", "RO-B"), f"SECTOR{sector}")

    def test_buyer_exact_utf16_and_address_limits(self):
        exact = {**COMPANY, "name": "\U0001f600" * 100, "street": "s" * 255,
                 "city": "c" * 128, "registrationNumber": "r" * 64}
        result = validate_fiscal_buyer(exact)
        self.assertEqual(result["kind"], "valid")
        for field in ("name", "street", "city", "registrationNumber"):
            self.assertEqual(result["profile"][field], exact[field])
            self.assertEqual(validate_fiscal_buyer({**exact, field: exact[field] + "x"}),
                             {"kind": "invalid", "fields": [field]})
        self.assertEqual(validate_fiscal_buyer({**COMPANY, "name": "AB", "street": "s", "city": "c"})["kind"], "valid")

    def test_buyer_cipher_independent_envelope_and_snapshot_limits(self):
        account, record = "a" * 128, "r" * 128
        cipher = create_fiscal_buyer_cipher(KEY, account, record)
        raw = {**PERSON, "personalTaxId": TAX_ID}
        saved = snapshot_fiscal_buyer(raw, cipher)
        version, nonce, tag, payload = saved["encryptedPersonalTaxId"].split(".")
        self.assertEqual(version, "v2")
        nonce, tag, payload = map(_decode, (nonce, tag, payload))
        self.assertEqual((len(nonce), len(tag), len(payload)), (12, 16, 13))
        aad = json.dumps(["anaf-buyer:v2", account, record], ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(AESGCM(KEY).decrypt(nonce, payload + tag, aad), TAX_ID.encode())
        self.assertEqual(restore_fiscal_buyer(saved, cipher), validate_fiscal_buyer(raw))
        self.assertEqual(display_fiscal_buyer(raw)["personalTaxId"], TAX_ID[:2] + "*" * 9 + TAX_ID[-2:])
        for field in ("personalTaxId",):
            self.assertNotIn(field, saved)
        for envelope in ("x", "x" * 256):
            result = snapshot_fiscal_buyer(raw, SimpleNamespace(seal=Mock(return_value=envelope)))
            self.assertEqual(result["encryptedPersonalTaxId"], envelope)
        with self.assertRaises(ValueError):
            snapshot_fiscal_buyer(raw, SimpleNamespace(seal=Mock(return_value="x" * 257)))
        with self.assertRaises(ValueError):
            create_fiscal_buyer_cipher(KEY, account + "x", record)


class CalendarMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    def test_exact_calendar_and_holiday_limits(self):
        due = calculate_fiscal_due_date
        self.assertEqual(due(issue_date="2000-01-01", days=1, basis="calendar"), "2000-01-02")
        self.assertEqual(due(issue_date="2024-01-01", days=366, basis="calendar"), "2025-01-01")
        holidays = ["2026-11-30"] * 3660
        self.assertEqual(due(issue_date="2026-11-27", days=1, basis="business", holidays=holidays), "2026-12-01")
        self.assertEqual(due(issue_date="2026-11-26", days=1, basis="business", holidays=[]), "2026-11-27")
        with self.assertRaises(ValueError):
            due(issue_date="2026-11-27", days=1, basis="business", holidays=holidays + ["2026-11-30"])
        start = date(2026, 1, 1)
        expected = start
        remaining = 366
        while remaining:
            expected += timedelta(days=1)
            if expected.isoweekday() in (1, 2, 3, 4, 5):
                remaining -= 1
        self.assertEqual(due(issue_date=start.isoformat(), days=366, basis="business", holidays=[]), expected.isoformat())

    async def test_exact_numbering_year_sequence_and_series(self):
        store = SimpleNamespace(next=AsyncMock())
        for series, year, value, expected in (
            ("a", 2000, 1, "A-2000-000001"),
            ("x" * 16, 9999, 999999999, "X" * 16 + "-9999-999999999"),
        ):
            store.next.reset_mock()
            store.next.return_value = value
            self.assertEqual(await allocate_fiscal_number(store, series, year), expected)
            store.next.assert_awaited_once_with({"series": series.upper(), "year": year})
        store.next.reset_mock()
        for series, year in (("x" * 17, 2000), ("A", 1999), ("A", 10000), ("A", True)):
            with self.assertRaises(ValueError):
                await allocate_fiscal_number(store, series, year)
        store.next.assert_not_awaited()
        for value in (0, 1000000000, True):
            store.next.return_value = value
            with self.assertRaises(ValueError):
                await allocate_fiscal_number(store, "A", 2000)


class VatMutationBoundaries(unittest.TestCase):
    def test_exact_rounding_and_quantity_limits(self):
        for quantity, unit, rate, net, vat in (
            (0.001, 500, 5000, 1, 1),
            (0.001, 499, 5000, 0, 0),
            (1, 1, 4999, 1, 0),
            (1, 1, 5000, 1, 1),
            (1, 1, 10000, 1, 1),
            (1000000, 1, 0, 1000000, 0),
        ):
            line = {**VAT_LINE, "quantity": quantity, "unitNetAmountMinor": unit, "vatRateBasisPoints": rate}
            self.assertEqual(calculate_fiscal_totals({"lines": [line]}),
                             {"netAmountMinor": net, "vatAmountMinor": vat, "grossAmountMinor": net + vat})
        for quantity in (0, 0.0009, 1000001):
            with self.assertRaises(FiscalValidationError):
                calculate_fiscal_totals({"lines": [{**VAT_LINE, "quantity": quantity}]})

    def test_exact_document_text_and_line_count(self):
        line = {**VAT_LINE, "id": "i" * 32, "description": "d" * 200, "unitCode": "C" * 10,
                "quantity": 0.001, "unitNetAmountMinor": 1000, "vatRateBasisPoints": 0}
        doc = {**DOC, "invoiceNumber": "N" * 64,
               "lines": [{**line, "id": str(i).rjust(32, "0")} for i in range(100)]}
        xml = create_invoice_ubl(doc)
        self.assertEqual(xml.count("<cac:InvoiceLine>"), 100)
        self.assertIn('<cbc:InvoicedQuantity unitCode="CCCCCCCCCC">0.001</cbc:InvoicedQuantity>', xml)
        self.assertIn('<cbc:PayableAmount currencyID="RON">1.00</cbc:PayableAmount>', xml)
        self.assertEqual(create_credit_note_ubl({**doc, **REF}).count("<cac:CreditNoteLine>"), 100)
        for field in ("id", "description", "unitCode"):
            with self.assertRaises(FiscalValidationError):
                create_invoice_ubl({**DOC, "lines": [{**line, field: line[field] + "x"}]})
        with self.assertRaises(FiscalValidationError):
            create_invoice_ubl({**doc, "invoiceNumber": "N" * 65})
        with self.assertRaises(FiscalValidationError):
            create_invoice_ubl({**doc, "lines": doc["lines"] + [line]})


class PreflightMutationBoundaries(unittest.TestCase):
    def test_exact_inclusive_exclusive_rounding_and_fingerprint(self):
        for inclusive, rate, unit_price, net, vat in (
            (True, 10000, 1, 1, 1),
            (True, 10000, 2, 1, 1),
            (False, 5000, 1, 1, 1),
            (False, 4999, 1, 1, 0),
        ):
            source = copy.deepcopy(BASE)
            gross = net + vat
            source["pricing"]["lines"] = [{**PRICE, "unitPriceMinor": unit_price, "lineGrossMinor": gross}]
            source["pricing"]["grossTotalMinor"] = gross
            source["taxProfiles"] = [{**TAX, "priceIncludesVat": inclusive, "vatRateBasisPoints": rate}]
            result = prepare_fiscal_source_candidate(source)
            self.assertEqual(result["status"], "candidate_only")
            candidate = dict(result["candidate"])
            self.assertEqual((candidate["netAmountMinor"], candidate["vatAmountMinor"], candidate["grossAmountMinor"]), (net, vat, gross))
            self.assertEqual(candidate["lines"][0]["unitNetAmountMinor"], net)
            candidate["buyer"] = dict(candidate["buyer"])
            candidate["lines"] = [dict(x) for x in candidate["lines"]]
            canonical = json.dumps(["fiscal-preflight:v2", candidate], ensure_ascii=False, separators=(",", ":")).encode()
            self.assertEqual(result["fingerprint"], hashlib.sha256(canonical).hexdigest())
            source["pricing"]["lines"][0]["lineGrossMinor"] += 1
            self.assertEqual(prepare_fiscal_source_candidate(source), {"status": "blocked", "reason": "COMMERCIAL_EVIDENCE_MISMATCH"})

    def test_exact_source_shape_limits(self):
        for extra in ("x" * 4096, [0] * 128, {str(i): 0 for i in range(32)}, {"k" * 128: 0}):
            self.assertEqual(prepare_fiscal_source_candidate({**BASE, "extra": extra}), prepare_fiscal_source_candidate(BASE))
        for extra in ("x" * 4097, [0] * 129, {str(i): 0 for i in range(33)}, {"k" * 129: 0}):
            self.assertEqual(prepare_fiscal_source_candidate({**BASE, "extra": extra}), {"status": "blocked", "reason": "INVALID_SOURCE"})

    def test_exact_safe_totals_and_correlated_versions(self):
        source = copy.deepcopy(BASE)
        source["order"]["version"] = MAX_SAFE
        source["pricing"]["orderVersion"] = MAX_SAFE
        source["buyerBinding"]["orderVersion"] = MAX_SAFE
        source["taxProfiles"] = [{**TAX, "vatRateBasisPoints": 0, "version": MAX_SAFE}]
        source["pricing"]["lines"] = [{**PRICE, "unitPriceMinor": MAX_SAFE, "lineGrossMinor": MAX_SAFE}]
        source["pricing"]["grossTotalMinor"] = MAX_SAFE
        result = prepare_fiscal_source_candidate(source)
        self.assertEqual(result["status"], "candidate_only")
        c = result["candidate"]
        self.assertEqual((c["orderVersion"], c["lines"][0]["taxProfileVersion"]), (MAX_SAFE, MAX_SAFE))
        self.assertEqual((c["netAmountMinor"], c["vatAmountMinor"], c["grossAmountMinor"]), (MAX_SAFE, 0, MAX_SAFE))
        with self.assertRaises(TypeError):
            c["grossAmountMinor"] = 0
        source["order"]["lines"].append({**SOURCE_LINE, "lineId": "line-2"})
        source["pricing"]["lines"].append({**PRICE, "lineId": "line-2", "unitPriceMinor": 1, "lineGrossMinor": 1})
        self.assertEqual(prepare_fiscal_source_candidate(source), {"status": "blocked", "reason": "COMMERCIAL_EVIDENCE_MISMATCH"})
