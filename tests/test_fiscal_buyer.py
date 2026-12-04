"""fiscal identity and scoped encrypted snapshots."""
import json,unittest
from types import SimpleNamespace
from unittest.mock import Mock
from ing_anaf_sdk.fiscal_buyer import validate_fiscal_buyer as validate,create_fiscal_buyer_cipher as create,snapshot_fiscal_buyer as snapshot,restore_fiscal_buyer as restore,display_fiscal_buyer as display
COMPANY={"type":"company","name":"Example Vendor LLC","companyCui":"12345674","street":"Example Avenue 12","city":"Cluj-Napoca","county":"CJ"}
PERSON={"type":"individual","name":"Sample Customer","street":"Example Street 1","city":"Sector 3","county":"B"}
KEY=bytes([7])*32
BODY="500010101001"
CONTROL=sum(int(d)*w for d,w in zip(BODY,(2,7,9,1,4,6,3,5,8,2,7,9)))%11
TAX_ID=BODY+str(1 if CONTROL==10 else CONTROL)
INVALID={"kind":"invalid","fields":["snapshot"]}
class BuyerTests(unittest.TestCase):
    def test_normalization_and_all_missing(self):
        result=validate({**COMPANY,"name":"","street":"","companyCui":"invalid","city":"","county":"wrong"})
        self.assertEqual(result["kind"],"invalid");self.assertEqual(set(result["fields"]),{"name","street","companyCui","county","city"})
        v=validate(COMPANY);self.assertEqual(v["kind"],"valid");self.assertEqual(v["profile"]["county"],"RO-CJ")
        self.assertEqual(display(v["profile"])["companyCui"],COMPANY["companyCui"])
        self.assertEqual(validate({**COMPANY,"registrationNumber":" J-TEST "})["profile"]["registrationNumber"],"J-TEST")
    def test_optional_b2c_identity_and_sector(self):
        v=validate(PERSON);self.assertEqual(v["kind"],"valid");self.assertEqual(v["profile"]["city"],"SECTOR3")
        seal=Mock(side_effect=AssertionError("unexpected encryption"))
        stored=snapshot(v["profile"],SimpleNamespace(seal=seal))
        self.assertNotIn("encryptedPersonalTaxId",stored);self.assertNotIn("personalTaxId",stored);seal.assert_not_called()
        self.assertEqual(validate(PERSON,{"requireIndividualTaxId":True})["kind"],"invalid")
        self.assertEqual(validate({**PERSON,"city":"Bucuresti"})["kind"],"invalid")
    def test_scoped_cipher_and_privacy(self):
        v=validate({**PERSON,"personalTaxId":TAX_ID});self.assertEqual(v["kind"],"valid")
        c=create(KEY,"merchant:one","invoice:1");stored=snapshot(v["profile"],c)
        self.assertNotIn(TAX_ID,json.dumps(dict(stored)))
        self.assertEqual(c.open(stored["encryptedPersonalTaxId"]),TAX_ID)
        self.assertEqual(restore(stored,c),v)
        for account,record in (("merchant:two","invoice:1"),("merchant:one","invoice:2")):
            foreign=create(KEY,account,record)
            with self.assertRaisesRegex(ValueError,"authentication failed"):foreign.open(stored["encryptedPersonalTaxId"])
            self.assertEqual(restore(stored,foreign),INVALID)
        self.assertEqual(display(v["profile"])["personalTaxId"],TAX_ID[:2]+"*********"+TAX_ID[-2:])
        self.assertNotIn(TAX_ID,json.dumps(display(v["profile"])))
        self.assertIsNone(display(PERSON)["companyCui"]);self.assertIsNone(display(PERSON)["personalTaxId"])
        self.assertEqual(display(COMPANY)["companyCui"],COMPANY["companyCui"]);self.assertIsNone(display(COMPANY)["personalTaxId"])
    def test_scope_delimiter_collision(self):
        a=create(KEY,"a:b","c");b=create(KEY,"a","b:c");sealed=a.seal(TAX_ID)
        self.assertEqual(a.open(sealed),TAX_ID)
        with self.assertRaisesRegex(ValueError,"authentication failed"):b.open(sealed)
        self.assertEqual(restore({**PERSON,"encryptedPersonalTaxId":sealed},a)["kind"],"valid")
        self.assertEqual(restore({**PERSON,"encryptedPersonalTaxId":sealed},b),INVALID)
    def test_snapshot_roundtrip_and_freeze(self):
        c=create(KEY,"account","document")
        for raw in (COMPANY,PERSON):
            v=validate(raw);stored=snapshot(v["profile"],c)
            self.assertEqual(restore(stored,c),v)
            with self.assertRaises(TypeError):stored["name"]="changed"
    def test_invalid_fields(self):
        for field in ("name","street","city","county"):
            self.assertEqual(validate({**COMPANY,field:123}),{"kind":"invalid","fields":["profile"]})
        for patch,field in (({"name":"A"},"name"),({"name":""},"name"),({"street":""},"street"),({"companyCui":123},"companyCui"),({"registrationNumber":123},"registrationNumber")):
            self.assertEqual(validate({**COMPANY,**patch}),{"kind":"invalid","fields":[field]})
        for p in ({"name":"x"*201},{"name":"A\x01B"},{"street":"x"*256},{"street":"A\x01B"},{"registrationNumber":"x"*65},{"registrationNumber":"A\x01B"},{"city":"x"*129},{"type":"unknown"}):
            self.assertEqual(validate({**COMPANY,**p})["kind"],"invalid")
        for p in ({"personalTaxId":123},{"personalTaxId":"bad"}):
            self.assertEqual(validate({**PERSON,**p}),{"kind":"invalid","fields":["personalTaxId"]})
    def test_cipher_bounds_and_authenticated_invalid_identity(self):
        for k,a,r in ((bytes(31),"acct","doc"),(KEY,"bad scope","doc"),(KEY,"acct","")):
            with self.assertRaises(ValueError):create(k,a,r)
        c=create(KEY,"acct","doc")
        with self.assertRaises(ValueError):c.seal("invalid")
        for raw in ("v1.AA.AA.AA","v2.AA.AA","v2.AA.AA.!!!","v2.AA.AA.AA","x"*257,None):
            with self.assertRaises(ValueError):c.open(raw)
        with self.assertRaises(ValueError):c.open(c.seal("1"*13))
    def test_malformed_snapshot_before_decrypt(self):
        open_=Mock(return_value="invalid");c=SimpleNamespace(open=open_)
        invalid=[None,[],False,1,"snapshot",{**COMPANY,"type":"unknown"}]
        invalid.extend({**PERSON,**p} for p in ({"name":123},{"street":123},{"city":123},{"county":123},{"personalTaxId":None},{"companyCui":None},{"registrationNumber":None},{"encryptedPersonalTaxId":123}))
        invalid.extend({**COMPANY,**p} for p in ({"companyCui":123},{"encryptedPersonalTaxId":None},{"registrationNumber":123}))
        for raw in invalid:self.assertEqual(restore(raw,c),INVALID)
        open_.assert_not_called()
        self.assertEqual(restore({**PERSON,"encryptedPersonalTaxId":"opaque"},c),INVALID);open_.assert_called_once_with("opaque")


    def test_snapshot_rejects_plaintext_return_and_invalid_profile(self):
        raw={**PERSON,"personalTaxId":TAX_ID}
        v=validate(raw)["profile"]
        for envelope in (TAX_ID,123,"","x"*257):
            with self.assertRaises(ValueError):
                snapshot(v,SimpleNamespace(seal=Mock(return_value=envelope)))
        with self.assertRaises(ValueError):
            snapshot({**PERSON,"personalTaxId":"bad"},SimpleNamespace(seal=Mock()))
        for field in ("name","street","city"):
            self.assertEqual(validate({**PERSON,field:"Example\ud800"})["kind"],"invalid")
        self.assertEqual(validate(PERSON,{"requireIndividualTaxId":"false"})["kind"],"invalid")
