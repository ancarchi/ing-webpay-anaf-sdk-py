"""exclusively generated synthetic identifiers."""
import unittest
from ing_anaf_sdk.fiscal_identity import (
    has_valid_cui_checksum as valid,normalize_cui as cui,normalize_cnp as cnp,
    iso_county_code as county,cius_city_name as city,normalize_national_id_card as card,
)
def synthetic_cnp(body):
    remainder=sum(int(x)*w for x,w in zip(body,(2,7,9,1,4,6,3,5,8,2,7,9)))%11
    return body+str(1 if remainder==10 else remainder)
class IdentityTests(unittest.TestCase):
    def test_cui(self):
        for value in ("12345674","87654329"): self.assertTrue(valid(value))
        for value in ("12345675","12345670","87654321","x"): self.assertFalse(valid(value))
        for value in (" ro 12345674 ","RO12345674"): self.assertEqual(cui(value),"12345674")
        for value in ("","ABC","12345678901234","0"*13,None): self.assertIsNone(cui(value))
    def test_county(self):
        for value,expected in (("CJ","RO-CJ"),("cluj","RO-CJ"),("MUNICIPIUL BUCUREŞTI","RO-B"),("RO-B","RO-B"),("Wallonia",None),("",None)):
            self.assertEqual(county(value),expected)
    def test_city(self):
        for value,region,expected in (("Sector 6 Mun. Bucureşti","RO-B","SECTOR6"),("sector 1","RO-B","SECTOR1"),("SECTOR3","RO-B","SECTOR3"),("Cluj-Napoca","RO-CJ","Cluj-Napoca"),("Bucuresti","RO-B",None),("Sector 9","RO-B",None),(" ","RO-CJ",None)):
            self.assertEqual(city(value,region),expected)
    def test_personal_calendar_and_checksum(self):
        for body in ("190010141001","196022941001","500022941001","900010141001","190010100101"):
            identifier=synthetic_cnp(body)
            self.assertEqual(cnp(identifier),identifier)
            self.assertEqual(cnp(" "+identifier+" "),identifier)
        for body in ("190130141001","190123241001","190010041001","197022941001","100022941001","190023041001","190043141001","090010141001"):
            self.assertIsNone(cnp(synthetic_cnp(body)))
        good=synthetic_cnp("190010141001")
        for invalid in ("","9"*13,"0"*13,good[:-1],good+"2",good[:-1]+str((int(good[-1])+1)%10)):
            self.assertIsNone(cnp(invalid))
    def test_card(self):
        self.assertEqual(card("cj","123456"),"CJ123456")
        self.assertEqual(card(" CJ "," 123456 "),"CJ123456")
        for s,n in (("C","123456"),("CJ1","123456"),("C1","123456"),("CJ","12345"),("CJ","1234567"),("CJ","12345A"),("","")):
            self.assertIsNone(card(s,n))
    def test_remainder_ten(self):
        body=next(str(i) for i in range(10,110) if sum(int(c)*w for c,w in zip(str(i).zfill(9),(7,5,3,2,1,7,5,3,2)))*10%11==10)
        self.assertTrue(valid(body+"0"));self.assertFalse(valid(body+"1"))
        body=next("190010141"+str(i).zfill(3) for i in range(100) if sum(int(c)*w for c,w in zip("190010141"+str(i).zfill(3),(2,7,9,1,4,6,3,5,8,2,7,9)))%11==10)
        self.assertEqual(cnp(synthetic_cnp(body)),body+"1")


    def test_bounded_literal_identity_inputs(self):
        class Hostile(str):
            def strip(self,*args):raise AssertionError("custom string accessor")
        self.assertIsNone(cui(Hostile("12345674")))
        self.assertIsNone(county(" "*257+"CJ"))
        self.assertIsNone(city("Cluj","invalid"))
        self.assertIsNone(card(Hostile("CJ"),"123456"))
