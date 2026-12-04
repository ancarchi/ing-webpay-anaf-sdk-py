"""Tests for secret vault."""
import base64,unittest
from ing_anaf_sdk.secret_vault import SecretVaultConfig,create_secret_vault
KEY1=b"\x0b"*32
KEY2=b"\x16"*32
FP=b"\x21"*32
def make(active="v1",**patch):
    return create_secret_vault(SecretVaultConfig(**{"active_key_id":active,"keys":{"v1":KEY1,"v2":KEY2},"fingerprint_key":FP,"purpose":"recurring-binding",**patch}))
class SecretVaultTests(unittest.TestCase):
    def test_rotation(self):
        e=make().encrypt("opaque-bank-binding","merchant:one")
        self.assertNotIn("opaque-bank-binding",e["envelope"])
        self.assertEqual(make("v2").decrypt(e,"merchant:one"),"opaque-bank-binding")
        self.assertEqual(make("v2").encrypt("opaque-bank-binding","merchant:one")["keyId"],"v2")
    def test_scope_tamper_and_missing_key(self):
        v=make();e=v.encrypt("binding","merchant:one")
        for value,scope in [(e,"merchant:two"),({**e,"envelope":e["envelope"][:-3]+"!!!"},"merchant:one"),({**e,"keyId":"missing"},"merchant:one"),(e,"bad scope")]:
            with self.assertRaises(ValueError): v.decrypt(value,scope)
        with self.assertRaises(ValueError): make("missing",keys={"v1":KEY1})
    def test_fingerprint(self):
        v=make();digest=v.fingerprint("binding","merchant:one")
        self.assertEqual(len(digest),64)
        self.assertEqual(digest,v.fingerprint("binding","merchant:one"))
        self.assertNotEqual(digest,v.fingerprint("binding","merchant:two"))
    def test_config_boundaries(self):
        for patch in [{"active_key_id":"bad key"},{"purpose":"bad purpose"},{"keys":{"bad key":KEY1}},{"keys":{"v1":bytes(31)}},{"fingerprint_key":bytes(31)}]:
            with self.subTest(patch=tuple(patch)),self.assertRaises(ValueError): make(**patch)
    def test_envelope_boundaries(self):
        v=make();e=v.encrypt("binding","merchant")
        for text,scope in [("", "merchant"),("x"*4097,"merchant"),("binding","")]:
            with self.assertRaises(ValueError): v.encrypt(text,scope)
        iv,tag,payload=e["envelope"].split(".")
        big=base64.urlsafe_b64encode(bytes(8193)).decode().rstrip("=")
        for envelope in ["invalid",f"{iv}.{tag}",f"AA.{tag}.{payload}",f"{iv}.AA.{payload}",f"{iv}.{tag}.{big}"]:
            with self.assertRaises(ValueError): v.decrypt({**e,"envelope":envelope},"merchant")


    def test_utf8_byte_limit_roundtrip(self):
        v=make()
        # 4096 UTF-16 code units and 8192 UTF-8 bytes: exact accepted bound.
        exact="é"*4096
        self.assertEqual(v.decrypt(v.encrypt(exact,"merchant"),"merchant"),exact)
        # Below the character limit but above the ciphertext byte limit.
        with self.assertRaisesRegex(ValueError,"ciphertext limit"):
            v.encrypt("€"*3000,"merchant")


    def test_fingerprint_key_separation_and_literal_envelopes(self):
        with self.assertRaises(ValueError):make(fingerprint_key=KEY1)
        v=make();e=v.encrypt("binding","merchant")
        with self.assertRaises(ValueError):v.decrypt({**e,"extra":True},"merchant")
        for reference in ("","\ud800","x"*4097):
            with self.assertRaises(ValueError):v.fingerprint(reference,"merchant")
