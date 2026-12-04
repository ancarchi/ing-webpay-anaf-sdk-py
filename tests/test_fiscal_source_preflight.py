"""independent commercial identity and VAT constraints."""
import copy,itertools,unittest
from ing_anaf_sdk.fiscal_source_preflight import prepare_fiscal_source_candidate as prepare
LINE={"lineId":"line-1","skuId":"sku-1","quantity":1,"kind":"paid"}
PRICE={**LINE,"unitPriceMinor":10000,"lineGrossMinor":12100}
TAX={"skuId":"sku-1","version":1,"approved":True,"vatRateBasisPoints":2100,"priceIncludesVat":False}
BASE={"order":{"orderId":"order-1","accountScope":"merchant:one","buyerAccountId":"buyer-1","version":2,"status":"confirmed","lines":[LINE]},"pricing":{"orderId":"order-1","accountScope":"merchant:one","orderVersion":2,"currency":"RON","grossTotalMinor":12100,"lines":[PRICE]},"issuerCui":"12345674","buyer":{"type":"individual","name":"Example Customer","street":"Street 1","city":"SECTOR3","county":"RO-B"},"buyerBinding":{"accountScope":"merchant:one","buyerAccountId":"buyer-1","orderId":"order-1","orderVersion":2},"taxProfiles":[TAX]}
def change(section,**p):return {**BASE,section:{**BASE[section],**p}}
def blocked(reason):return {"status":"blocked","reason":reason}
MISMATCH=blocked("COMMERCIAL_EVIDENCE_MISMATCH")
INVALID=blocked("INVALID_SOURCE")
class PreflightTests(unittest.TestCase):
    def test_exact_fingerprint_and_vat_inclusive(self):
        r=prepare(BASE);self.assertEqual(r["status"],"candidate_only")
        c=r["candidate"];self.assertEqual((c["netAmountMinor"],c["vatAmountMinor"],c["grossAmountMinor"]),(10000,2100,12100))
        self.assertRegex(r["fingerprint"],r"^[a-f0-9]{64}$")
        self.assertEqual(prepare(copy.deepcopy(BASE)),r)
        s=change("pricing",lines=[{**PRICE,"unitPriceMinor":12100}]);s["taxProfiles"]=[{**TAX,"priceIncludesVat":True}]
        self.assertEqual(prepare(s),r)
    def test_version_and_buyer_binding(self):
        cases=[(change("pricing",orderVersion=1),"ORDER_VERSION_CHANGED"),(change("pricing",orderId="other"),"ORDER_VERSION_CHANGED"),(change("order",status="pending"),"ORDER_NOT_CONFIRMED"),({**BASE,"buyer":None},"BUYER_IDENTITY_MISSING"),(change("buyer",city="Bucuresti"),"BUYER_IDENTITY_MISSING")]
        cases.extend((change(section,**p),"SOURCE_IDENTITY_MISMATCH") for section,p in (("pricing",{"accountScope":"merchant:two"}),("buyerBinding",{"accountScope":"merchant:two"}),("buyerBinding",{"buyerAccountId":"buyer-2"}),("buyerBinding",{"orderId":"order-2"}),("buyerBinding",{"orderVersion":1})))
        cases.append(({k:v for k,v in BASE.items() if k!="buyerBinding"},"SOURCE_IDENTITY_MISMATCH"))
        for raw,reason in cases:self.assertEqual(prepare(raw),blocked(reason))
        s=change("order",buyerAccountId="buyer-2");s["buyerBinding"]={**BASE["buyerBinding"],"buyerAccountId":"buyer-2"}
        self.assertNotEqual(prepare(s)["fingerprint"],prepare(BASE)["fingerprint"])
    def test_snapshot_is_independent(self):
        source=copy.deepcopy(BASE);result=prepare(source);source["buyer"]["name"]="Changed";source["order"]["lines"][0]["quantity"]=99
        self.assertEqual(result["candidate"]["buyer"]["name"],"Example Customer");self.assertEqual(result["candidate"]["lines"][0]["quantity"],1)
    def test_plain_data_and_bounds(self):
        class Hostile(dict):
            def items(self):raise AssertionError("hostile source evaluated")
        invalid=[None,[],123,True,"source",Hostile(BASE),{**BASE,"order":Hostile(BASE["order"])},{**BASE,"extra":{"a":{"b":{"c":{"d":{"e":{"f":{"g":1}}}}}}}},{**BASE,"extra":{str(i):i for i in range(33)}},{**BASE,"extra":"x"*4097},{**BASE,"extra":lambda:None},{**BASE,1:1},{**BASE,"extra":{"constructor":1}},{**BASE,"extra":{"prototype":1}},{**BASE,"extra":{"x"*129:1}},change("order",lines=[LINE]*129)]
        for raw in invalid:self.assertEqual(prepare(raw),INVALID)
        for raw in ({**BASE,"order":None},{**BASE,"pricing":None},{**BASE,"taxProfiles":None},{**BASE,"issuerCui":None},{**BASE,"issuerCui":"invalid"},change("order",lines=None),change("pricing",lines=None),change("order",accountScope=""),change("order",buyerAccountId=""),change("order",version=0),change("order",lines=[]),change("pricing",lines=[]),change("pricing",currency="USD")):
            self.assertEqual(prepare(raw),INVALID)
        for raw in (change("order",lines=[None]),change("pricing",lines=[None]),{**BASE,"taxProfiles":[None]},change("buyerBinding",buyerAccountId=123)):
            self.assertEqual(prepare(raw)["status"],"blocked")
    def test_independent_commercial_and_tax_fields(self):
        for p in ({"lineId":""},{"skuId":""},{"quantity":0},{"unitPriceMinor":-1},{"lineGrossMinor":1.5},{"skuId":"other"},{"quantity":2},{"kind":"promotional_free"},{"unitPriceMinor":0},{"lineGrossMinor":12099}):
            self.assertEqual(prepare(change("pricing",lines=[{**PRICE,**p}])),MISMATCH)
        for p in ({"skuId":""},{"quantity":0},{"kind":"other"},{"quantity":1.5}):
            self.assertEqual(prepare(change("order",lines=[{**LINE,**p}])),MISMATCH)
        for p in ({"skuId":""},{"version":0},{"vatRateBasisPoints":-1},{"vatRateBasisPoints":10001},{"priceIncludesVat":"yes"},{"approved":False},{"approved":"true"}):
            self.assertEqual(prepare({**BASE,"taxProfiles":[{**TAX,**p}]}),blocked("SKU_PROFILE_INVALID"))
        self.assertEqual(prepare({**BASE,"taxProfiles":[]}),blocked("SKU_PROFILE_MISSING"))
        self.assertEqual(prepare({**BASE,"taxProfiles":[TAX,TAX]}),blocked("SKU_PROFILE_INVALID"))
        self.assertEqual(prepare({**BASE,"taxProfiles":[TAX,{**TAX,"skuId":"unused"}]}),MISMATCH)
        for gross in (0,-1,1.5,1):self.assertEqual(prepare(change("pricing",grossTotalMinor=gross)),MISMATCH)
        self.assertEqual(prepare(change("pricing",grossTotalMinor=9007199254740992)),INVALID)
    def test_permutations_promotions_and_duplicate_lines(self):
        free={**LINE,"lineId":"line-2","kind":"promotional_free"};third={**LINE,"lineId":"line-3"}
        prices=[PRICE,{**free,"unitPriceMinor":0,"lineGrossMinor":0},{**PRICE,"lineId":"line-3"}]
        s=change("pricing",lines=prices,grossTotalMinor=24200,currency="EUR");s["order"]={**BASE["order"],"lines":[LINE,free,third]}
        result=prepare(s);self.assertEqual(result["status"],"candidate_only")
        for perm in itertools.permutations([LINE,free,third]):
            self.assertEqual(prepare({**s,"order":{**s["order"],"lines":list(perm)}}),result)
        self.assertEqual(result["candidate"]["lines"][1]["unitNetAmountMinor"],0)
        self.assertEqual(result["candidate"]["currency"],"EUR")
        self.assertEqual(prepare({**s,"pricing":{**s["pricing"],"lines":[PRICE,{**prices[1],"unitPriceMinor":1},prices[2]]}}),MISMATCH)
        self.assertEqual(prepare({**s,"order":{**s["order"],"lines":[LINE,LINE,third]}}),MISMATCH)
        self.assertEqual(prepare({**s,"pricing":{**s["pricing"],"lines":[PRICE,PRICE,prices[2]]}}),MISMATCH)
    def test_max_safe_and_exact_vat(self):
        maximum=9007199254740991
        s=change("pricing",lines=[{**PRICE,"unitPriceMinor":maximum,"lineGrossMinor":maximum}],grossTotalMinor=maximum);s["taxProfiles"]=[{**TAX,"vatRateBasisPoints":0}]
        r=prepare(s);self.assertEqual(r["status"],"candidate_only");self.assertEqual(r["candidate"]["grossAmountMinor"],maximum)
        s["order"]={**BASE["order"],"lines":[{**LINE,"quantity":2}]};s["pricing"]["lines"][0]["quantity"]=2
        self.assertEqual(prepare(s),MISMATCH)
        s=change("pricing",lines=[{**PRICE,"lineGrossMinor":20000}],grossTotalMinor=20000);s["taxProfiles"]=[{**TAX,"vatRateBasisPoints":10000}]
        self.assertEqual(prepare(s)["candidate"]["vatAmountMinor"],10000)


    def test_candidate_facts_cannot_change_after_hashing(self):
        result=prepare(copy.deepcopy(BASE))
        self.assertEqual(result["status"],"candidate_only")
        candidate=result["candidate"]
        for target,key,value in ((candidate,"grossAmountMinor",1),(candidate["buyer"],"name","changed"),(candidate["lines"][0],"quantity",99)):
            with self.assertRaises(TypeError):target[key]=value
        with self.assertRaises(TypeError):candidate["lines"][0]={}
        self.assertEqual(result,prepare(BASE))


    def test_source_copy_rejects_nonfinite_and_oversized_values(self):
        for value in (float("nan"),float("inf"),10**100):
            self.assertEqual(prepare({**BASE,"extra":value}),INVALID)
        self.assertEqual(prepare({**BASE,"x\U0001f600"*65:1}),INVALID)
