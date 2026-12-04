"""synthetic public registry payloads only."""
import json,unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.company_details import lookup_company
from ing_anaf_sdk.registry_identity import parse_registry_identifiers as parse
from ing_anaf_sdk.anaf_client import AnafAmbiguousError,AnafExplicitError
from ing_anaf_sdk.http_transport import HttpResponse
NOW=datetime(2026,8,25,10,tzinfo=timezone.utc)
RECORD={"date_generale":{"cui":12345674,"denumire":"Example Commerce SRL","address":"Example registered-office address","nrRegCom":"J00/0000/2026","stare_inregistrare":"REGISTERED","statusRO_e_Factura":False},"inregistrare_scop_Tva":{"scpTVA":True},"stare_inactiv":{"statusInactivi":False},"adresa_sediu_social":{"sdenumire_Localitate":"Sector 6 Bucuresti","sdenumire_Strada":"Sample Street","snumar_Strada":"148","sdenumire_Judet":"Bucuresti","scod_JudetAuto":"B","sdetalii_Adresa":"Suite 12"}}
PAYLOAD={"found":[RECORD],"notFound":[]}
MODERN="J"+"2099"+"000000"+"00"+"0"
EUID="ROONRC."+MODERN
EMPTY={"tradeRegisterNumber":None,"tradeRegisterFormat":None,"euid":None}
def fixture(payload=PAYLOAD,*,status=200,raw=None,redirected=False):
    return SimpleNamespace(request=AsyncMock(return_value=HttpResponse(status,json.dumps(payload).encode() if raw is None else raw,redirected)))
def result(**p):return {"found":[{**RECORD,**p}],"notFound":[]}
def general(**p):return result(date_generale={**RECORD["date_generale"],**p})
async def lookup(t,cui="12345674"):return await lookup_company(cui,t,lambda:NOW)
class CompanyTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_endpoint_and_address(self):
        t=fixture();v=await lookup(t,"RO 12345674");req=t.request.call_args.kwargs
        self.assertEqual(req["url"],"https://webservicesp.anaf.ro/api/PlatitorTvaRest/v9/tva")
        self.assertEqual(req["method"],"POST");self.assertEqual(json.loads(req["body"]),[{"cui":12345674,"data":"2026-08-25"}]);self.assertEqual(req["max_bytes"],262144)
        self.assertEqual(v,{"cui":"12345674","name":"Example Commerce SRL","tradeRegister":"J00/0000/2026","tradeRegisterNumber":"J00/0000/2026","tradeRegisterFormat":"legacy","euid":None,"registeredOffice":"Sector 6 Bucuresti, Bucuresti, Sample Street, nr. 148, Suite 12","street":"Sample Street, nr. 148, Suite 12","city":"SECTOR6","county":"RO-B","vatRegistered":True,"inactive":False})
    async def test_no_invented_address_or_fiscal_status(self):
        for address in ({},None):
            v=await lookup(fixture(result(adresa_sediu_social=address)))
            self.assertEqual((v["registeredOffice"],v["street"],v["county"],v["city"]),(None,"",None,None))
        v=await lookup(fixture(result(inregistrare_scop_Tva={"scpTVA":False},stare_inactiv={"statusInactivi":False})))
        self.assertIs(v["vatRegistered"],False);self.assertIs(v["inactive"],False)
        for p in ({"inregistrare_scop_Tva":None},{"inregistrare_scop_Tva":{"scpTVA":None}},{"inregistrare_scop_Tva":{"scpTVA":"false"}},{"stare_inactiv":None},{"stare_inactiv":{"statusInactivi":None}},{"stare_inactiv":{"statusInactivi":"false"}},{"adresa_sediu_social":[]},{"adresa_sediu_social":{"sdenumire_Strada":123}}):
            with self.assertRaises(AnafAmbiguousError):await lookup(fixture(result(**p)))
        for name in ("","   ",None,123):
            with self.assertRaises(AnafAmbiguousError):await lookup(fixture(general(denumire=name)))
    def test_registry_number_no_fabrication(self):
        self.assertEqual(parse(" J00/0000/2099 "),{"tradeRegisterNumber":"J00/0000/2099","tradeRegisterFormat":"legacy","euid":None})
        self.assertEqual(parse(MODERN),{"tradeRegisterNumber":MODERN,"tradeRegisterFormat":"modern","euid":None})
        self.assertEqual(parse(" "+EUID.lower()+" "),{"tradeRegisterNumber":MODERN,"tradeRegisterFormat":"modern","euid":EUID})
        for prefix in "JFC":
            self.assertEqual(parse(prefix+MODERN[1:])["tradeRegisterFormat"],"modern")
            self.assertEqual(parse(prefix+"40/123/2018")["tradeRegisterFormat"],"legacy")
        for raw in ("",MODERN[1:],"ROONRC.","J40/abc/2018",MODERN+"suffix",EUID+"suffix",123456,None):
            self.assertEqual(parse(raw),EMPTY)
    async def test_registry_mapping(self):
        for raw,parsed in ((MODERN,parse(MODERN)),(EUID,parse(EUID)),("incomplete-registry-field",EMPTY)):
            v=await lookup(fixture(general(nrRegCom=raw)))
            self.assertEqual(v["tradeRegister"],raw);self.assertEqual({k:v[k] for k in EMPTY},parsed)
    async def test_identity_and_absence(self):
        for raw in (12345674," RO12345674 "):
            self.assertIsNone(await lookup(fixture({"notFound":[raw]})))
        self.assertEqual((await lookup(fixture(general(cui="RO12345674"))))["cui"],"12345674")
        for raw in (12345676,None,"unexpected",{},-1,True):
            with self.assertRaises(AnafAmbiguousError):await lookup(fixture(general(cui=raw)))
        t=fixture()
        with self.assertRaises(AnafExplicitError):await lookup(t,"87654321")
        t.request.assert_not_awaited()
    async def test_ambiguous_result_sets(self):
        for raw in ({"found":[RECORD],"notFound":[12345674]},{"found":[RECORD,RECORD],"notFound":[]},{"found":[],"notFound":[]},{"found":[],"notFound":[12345676]},{"found":[],"notFound":[12345674,12345676]},{"found":"not-an-array"},{"notFound":{"cui":12345674}},{},None,[],123,True,"response",{"found":None,"notFound":[]},{"found":[None]},{"found":[[]]},{"found":[42]},{"notFound":[]},{"found":[]},{"found":[],"notFound":[12345674,12345674]}):
            with self.subTest(raw=raw),self.assertRaises(AnafAmbiguousError):await lookup(fixture(raw))
        self.assertEqual((await lookup(fixture({"found":[RECORD]})))["cui"],"12345674")
    async def test_byte_bounds_and_transport_failure(self):
        body=json.dumps(PAYLOAD).encode()
        self.assertEqual((await lookup(fixture(raw=body.ljust(262144,b" "))))["cui"],"12345674")
        for t in (fixture(status=503),fixture(redirected=True),fixture(raw=b"x"*262145),fixture(raw=b"\xff"),fixture(raw=b'{"found":[],"found":[]}'),fixture(raw=body+b" "*(262145-len(body)))):
            with self.assertRaises(AnafAmbiguousError):await lookup(t)
        t=fixture();t.request.side_effect=ConnectionError("synthetic-private-error-value")
        with self.assertRaises(AnafAmbiguousError) as caught:await lookup(t)
        self.assertNotIn("synthetic-private-error-value",str(caught.exception))


    async def test_nonliteral_transport_cannot_verify_company_absence(self):
        payload=json.dumps({"notFound":[12345674]}).encode()
        for raw in (SimpleNamespace(status=200,body=payload,redirected=False),HttpResponse(200.0,payload),HttpResponse(200,bytearray(payload)),HttpResponse(200,payload,0)):
            with self.assertRaises(AnafAmbiguousError):
                await lookup(SimpleNamespace(request=AsyncMock(return_value=raw)))
