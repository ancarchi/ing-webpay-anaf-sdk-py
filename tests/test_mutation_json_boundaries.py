"""Independent structural admission checks before the standard JSON decoder."""
import json
import unittest
from unittest.mock import patch
from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse


class JsonMutationBoundaries(unittest.TestCase):
    def test_depth_resets_across_siblings_and_mixed_structures(self):
        branch="["*63+"0"+"]"*63
        raw="["+branch+","+branch+"]"
        self.assertEqual(parse(raw),json.loads(raw))
        too_deep='{"a":' * 65 + "0" + "}" * 65
        with self.assertRaises(ValueError):
            parse(too_deep)
        valid='{"a":' * 64 + "0" + "}" * 64
        self.assertEqual(parse(valid),json.loads(valid))

    def test_structural_limit_after_quotes_and_escaped_backslashes(self):
        for prefix in ("plain",'"', "\\",'\\"','"}]'):
            raw="["+json.dumps(prefix)+","+"["*65+"]"*65+"]"
            with self.subTest(prefix=prefix):
                with patch("ing_anaf_sdk.strict_json.json.loads",side_effect=AssertionError("decoder entered beyond depth budget")) as decoder:
                    with self.assertRaises(ValueError):
                        parse(raw)
                    decoder.assert_not_called()
        for value in ('["' * 100, '\\' * 100, '"]' * 100):
            raw=json.dumps({"value":value})
            self.assertEqual(parse(raw),{"value":value})
