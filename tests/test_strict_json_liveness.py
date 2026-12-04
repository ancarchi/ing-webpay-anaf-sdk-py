"""Tests for strict json liveness."""
import subprocess,sys,unittest
class StrictJsonLivenessTests(unittest.TestCase):
    def test_scalar_and_malformed_terminate_in_child(self):
        code='''
from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse
assert parse('{"x":2}') == {"x":2}
assert parse("42") == 42
try:
    parse("true false")
except ValueError:
    pass
else:
    raise AssertionError("Trailing input accepted")
'''
        result=subprocess.run([sys.executable,"-c",code],capture_output=True,timeout=3,check=False)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors="replace")[:2000])


    def test_nonfinite_exponents_rejected(self):
        from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse
        for raw in ("1e309","-1e309",'{"x":1e999}',"[1e999]", "NaN","Infinity",b"{}"):
            with self.assertRaises(ValueError):parse(raw)
        self.assertEqual(parse("1e308"),1e308)

    def test_scalar_container_and_trailing_space_liveness(self):
        code = """
from ing_anaf_sdk.strict_json import parse_strict_provider_json as parse
for raw, expected in [('42',42),('true',True),('null',None),('[42]',[42]),('{"x":42}',{'x':42}),('42 ',42)]:
    assert parse(raw) == expected
for raw in ('42x','[42','{"x":42','true false'):
    try:
        parse(raw)
    except ValueError:
        pass
    else:
        raise AssertionError("Malformed input accepted")
"""
        result=subprocess.run([sys.executable,"-c",code],capture_output=True,timeout=3,check=False)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors="replace")[:2000])
