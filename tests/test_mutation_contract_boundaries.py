"""Independent public status contracts and parser admission boundaries."""
import json
import unittest
from typing import get_args,get_type_hints
from unittest.mock import patch
from ing_anaf_sdk import payment_status_matcher as contract
from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse
from ing_anaf_sdk.registry_identity import parse_registry_identifiers as registry


class MutationContractBoundaryTests(unittest.TestCase):
    def test_public_payment_status_discriminants(self):
        for record,expected in (
            (contract.ProviderPaymentObservation,(2,)),
            (contract.Pending,(0,1,5)),
            (contract.NotPaid,(3,4,6)),
        ):
            with self.subTest(record=record.__name__):
                self.assertEqual(get_args(get_type_hints(record)["providerStatus"]),expected)

    def test_json_exact_depth_empty_and_nonempty(self):
        self.assertEqual(parse("["*65+"]"*65),json.loads("["*65+"]"*65))
        self.assertEqual(parse("["*64+"0"+"]"*64),json.loads("["*64+"0"+"]"*64))
        for raw in ("["*65+"0"+"]"*65,"["*66+"]"*66):
            with self.assertRaisesRegex(ValueError,"Invalid or ambiguous"):
                parse(raw)
        with patch("ing_anaf_sdk.strict_json.json.loads",side_effect=AssertionError("decoder called beyond structural bound")) as decoder:
            with self.assertRaisesRegex(ValueError,"Invalid or ambiguous"):
                parse("["*66+"]"*66)
            decoder.assert_not_called()

    def test_json_string_escapes_do_not_count_as_structure(self):
        for value in ("["*100,"}"*100,'"'+"["*100,"\\"+"["*100,'\\\\\"'+"["*100):
            for doc in (value,{"nested":[value]}):
                with self.subTest(doc=doc):
                    self.assertEqual(parse(json.dumps(doc)),doc)
        text='{"a":1,"b":{"a":2}}'
        self.assertEqual(parse(text),{"a":1,"b":{"a":2}})

    def test_registry_raw_length_and_exact_normalization(self):
        expected={"tradeRegisterNumber":"J1/1/2026","tradeRegisterFormat":"legacy","euid":None}
        self.assertEqual(registry("J1/1/2026".ljust(256)),expected)
        self.assertEqual(registry("J1/1/2026".ljust(257)),{"tradeRegisterNumber":None,"tradeRegisterFormat":None,"euid":None})
        self.assertEqual(registry(" roonrc.j1234567890123 "),{"tradeRegisterNumber":"J1234567890123","tradeRegisterFormat":"modern","euid":"ROONRC.J1234567890123"})
