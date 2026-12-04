"""Tests for fiscal deadline."""
import unittest
from ing_anaf_sdk.fiscal_deadline import calculate_fiscal_due_date as due

class FiscalDeadlineTests(unittest.TestCase):
    def test_calendar_year_boundary(self):
        self.assertEqual(due(issue_date="2026-12-29",days=5,basis="calendar"),"2027-01-03")
    def test_business_days(self):
        self.assertEqual(due(issue_date="2026-11-27",days=2,basis="business",holidays=["2026-11-30","2026-12-01"]),"2026-12-03")
        with self.assertRaisesRegex(ValueError,"holiday"):
            due(issue_date="2026-11-24",days=5,basis="business")
    def test_invalid_policy(self):
        base={"issue_date":"2026-11-24","days":1,"basis":"calendar"}
        for patch in [{"issue_date":None},{"issue_date":"2026-1-01"},{"issue_date":"1999-12-31"},{"issue_date":"2026-13-01"},{"issue_date":"2026-02-30"},{"days":0},{"days":1.5},{"days":367},{"basis":"other"},{"holidays":"invalid"},{"holidays":["2026-11-24"]*3661},{"issue_date":"9999-12-31"}]:
            with self.subTest(patch=str(patch)[:80]),self.assertRaises(ValueError): due(**{**base,**patch})
    def test_boundaries(self):
        self.assertEqual(due(issue_date="2000-01-01",days=1,basis="calendar"),"2000-01-02")
        self.assertEqual(due(issue_date="2024-01-01",days=366,basis="calendar"),"2025-01-01")
        self.assertEqual(due(issue_date="2026-11-27",days=1,basis="calendar",holidays=["2026-11-28"]),"2026-11-28")
