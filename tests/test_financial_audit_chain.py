"""Tests for financial audit chain."""
import hashlib,hmac,json,unittest
from ing_anaf_sdk.financial_audit_chain import create_financial_audit_chain,AUDIT_GENESIS_DIGEST as GENESIS
KEY=bytes([21])*32
EVENT={"sequence":1,"operationId":"operation-1","actorId":"user-1","kind":"fiscal_document_prepared","ledgerKinds":["submission_created"],"details":{"approved":True,"issuer":"synthetic"}}
class AuditChainTests(unittest.TestCase):
    def setUp(self): self.chain=create_financial_audit_chain(KEY)
    def test_order_tamper_and_wrong_key(self):
        c=self.chain;a=c.sign(EVENT,GENESIS);b=c.sign({**EVENT,"sequence":2,"operationId":"operation-2","kind":"fiscal_document_sent"},a["digest"])
        self.assertTrue(c.verify(a,GENESIS));self.assertTrue(c.verify_chain([a,b]))
        self.assertFalse(c.verify_chain([b,a]))
        self.assertFalse(c.verify({**a,"event":{**EVENT,"details":{"approved":False}}},GENESIS))
        self.assertFalse(c.verify(a,"1"*64))
        self.assertFalse(create_financial_audit_chain(bytes([22])*32).verify(a,GENESIS))
        self.assertFalse(c.verify_chain([a,c.sign({**EVENT,"sequence":3},a["digest"])]))
    def test_checkpoint(self):
        c=self.chain;a=c.sign(EVENT,GENESIS);b=c.sign({**EVENT,"sequence":2},a["digest"]);p={"sequence":2,"digest":b["digest"]}
        self.assertTrue(c.verify_complete_chain([a,b],p))
        for rows,checkpoint in [([a],p),([],p),([a,b],{**p,"digest":a["digest"]}),(None,p),([a],None),([],{"sequence":0,"digest":"a"*64})]:
            self.assertFalse(c.verify_complete_chain(rows,checkpoint))
        self.assertTrue(c.verify_complete_chain([],{"sequence":0,"digest":GENESIS}))
        self.assertFalse(c.verify_chain([c.sign({**EVENT,"sequence":2},GENESIS)]))
        self.assertTrue(c.verify_chain([b],a["digest"]))
        self.assertFalse(c.verify_chain([b],"bad"))
        self.assertFalse(c.verify_chain([None]));self.assertFalse(c.verify_chain(None))
        self.assertFalse(c.verify(None,GENESIS));self.assertFalse(c.verify({**a,"digest":"bad"},GENESIS))
    def test_independent_digest_and_order(self):
        c=self.chain
        self.assertEqual(c.sign({**EVENT,"details":{"a":1,"b":2}},GENESIS)["digest"],c.sign({**EVENT,"details":{"b":2,"a":1}},GENESIS)["digest"])
        for fields in ({"z":None,"m":False,"a":7},{"z":"x"*1024,"a":0,"b":None}):
            raw=["financial-audit-chain:v1",GENESIS,1,EVENT["operationId"],EVENT["actorId"],EVENT["kind"],EVENT["ledgerKinds"],sorted(fields.items())]
            expected=hmac.new(KEY,json.dumps(raw,separators=(",",":"),ensure_ascii=False).encode(),hashlib.sha256).hexdigest()
            self.assertEqual(c.sign({**EVENT,"details":fields},GENESIS)["digest"],expected)
    def test_invalid_event(self):
        c=self.chain
        for patch in [{"sequence":0},{"sequence":1.5},{"operationId":""},{"operationId":123},{"actorId":123},{"actorId":"../other"},{"actorId":""},{"kind":"bad kind"},{"kind":123},{"kind":""},{"ledgerKinds":None},{"ledgerKinds":["entry"]*1001},{"ledgerKinds":[123]},{"ledgerKinds":["invalid kind"]},{"ledgerKinds":"entry"},{"details":None},{"details":[]},{"details":"text"},{"details":{f"k{i}":i for i in range(65)}},{"details":{"bad key":1}},{"details":{"value":float("inf")}},{"details":{"value":"x"*1025}},{"details":{"value":[]}}]:
            with self.subTest(patch=str(patch)[:70]),self.assertRaises((ValueError,TypeError)): c.sign({**EVENT,**patch},GENESIS)
        for event,prev in [(None,GENESIS),(EVENT,"bad"),(EVENT,123)]:
            with self.assertRaises((ValueError,TypeError)): c.sign(event,prev)
        for key in (bytes(31),[21]*32):
            with self.assertRaises(ValueError): create_financial_audit_chain(key)
    def test_invalid_checkpoint(self):
        c=self.chain;a=c.sign(EVENT,GENESIS)
        for checkpoint in (None,{"sequence":-1,"digest":GENESIS},{"sequence":1.5,"digest":a["digest"]},{"sequence":0,"digest":123},{"sequence":0,"digest":"bad"},{"sequence":"0","digest":GENESIS},{"sequence":0,"digest":a["digest"]}):
            self.assertFalse(c.verify_complete_chain([],checkpoint))
        self.assertTrue(c.verify_complete_chain([a],{"sequence":1,"digest":a["digest"]}))


    def test_large_integers_cannot_alias_under_binary64(self):
        for n in (9007199254740992,9007199254740993,-9007199254740992,10**500):
            with self.assertRaises(ValueError):
                self.chain.sign({**EVENT,"details":{"amount":n}},GENESIS)
        a=self.chain.sign({**EVENT,"details":{"amount":9007199254740991}},GENESIS)
        self.assertTrue(self.chain.verify(a,GENESIS))
        self.assertFalse(self.chain.verify({**a,"event":{**EVENT,"details":{"amount":9007199254740992}}},GENESIS))


    def test_uncommitted_event_fields_and_hostile_digest_rejected(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe equality")
        a=self.chain.sign(EVENT,GENESIS)
        with self.assertRaises(ValueError):self.chain.sign({**EVENT,"unsignedField":"unexpected"},GENESIS)
        self.assertFalse(self.chain.verify({**a,"event":{**EVENT,"unsignedField":"unexpected"}},GENESIS))
        self.assertFalse(self.chain.verify(a,Fake()))
        self.assertFalse(self.chain.verify_complete_chain([a],{"sequence":1,"digest":a["digest"],"extra":True}))

    def test_utf16_canonicalization_matches_astral_character(self):
        c=self.chain
        pair={**EVENT,"details":{"description":"\ud83d\ude00"}}
        scalar={**EVENT,"details":{"description":"\U0001f600"}}
        self.assertEqual(c.sign(pair,GENESIS)["digest"],c.sign(scalar,GENESIS)["digest"])
        lone={**EVENT,"details":{"description":"\ud83d"}}
        raw=["financial-audit-chain:v1",GENESIS,1,EVENT["operationId"],EVENT["actorId"],EVENT["kind"],EVENT["ledgerKinds"],[["description","\ud83d"]]]
        expected=hmac.new(KEY,json.dumps(raw,ensure_ascii=True,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
        self.assertEqual(c.sign(lone,GENESIS)["digest"],expected)

    def test_sign_snapshot_is_independent_of_input(self):
        source={**EVENT,"ledgerKinds":["first"],"details":{"amount":123}}
        signed=self.chain.sign(source,GENESIS)
        source["ledgerKinds"].append("other")
        source["details"]["amount"]=456
        source["sequence"]=2
        self.assertEqual(signed["event"]["ledgerKinds"],["first"])
        self.assertEqual(signed["event"]["details"],{"amount":123})
        self.assertEqual(signed["event"]["sequence"],1)
        self.assertTrue(self.chain.verify(signed,GENESIS))

    def test_verified_head_does_not_reread_mutated_link(self):
        from unittest.mock import patch
        from ing_anaf_sdk import financial_audit_chain as module
        a=self.chain.sign(EVENT,GENESIS)
        b=self.chain.sign({**EVENT,"sequence":2},a["digest"])
        checkpoint={"sequence":2,"digest":b["digest"]}
        original=module.hmac.compare_digest
        calls=0
        def mutate(left,right):
            nonlocal calls
            valid=original(left,right)
            calls+=1
            if calls==1:
                a["event"]["sequence"]=999
                a["digest"]="f"*64
            return valid
        with patch.object(module.hmac,"compare_digest",side_effect=mutate):
            self.assertTrue(self.chain.verify_complete_chain([a,b],checkpoint))
        self.assertFalse(self.chain.verify_complete_chain([a,b],checkpoint))

    def test_checkpoint_never_accepts_unverified_replacement_head(self):
        from unittest.mock import patch
        from ing_anaf_sdk import financial_audit_chain as module
        a=self.chain.sign(EVENT,GENESIS)
        foreign="f"*64
        checkpoint={"sequence":1,"digest":foreign}
        original=module.hmac.compare_digest
        def mutate(left,right):
            valid=original(left,right)
            a["digest"]=foreign
            return valid
        with patch.object(module.hmac,"compare_digest",side_effect=mutate):
            self.assertFalse(self.chain.verify_complete_chain([a],checkpoint))

    def test_non_genesis_segment_is_not_complete_chain(self):
        c=self.chain
        prior="a"*64
        a=c.sign({**EVENT,"sequence":9},prior)
        b=c.sign({**EVENT,"sequence":10},a["digest"])
        self.assertTrue(c.verify_chain([a,b],prior))
        self.assertFalse(c.verify_complete_chain([a,b],{"sequence":2,"digest":b["digest"]}))

    def test_exact_key_admission_and_invalid_details_identity(self):
        class DynamicDetails(dict):
            def items(self):
                raise AssertionError("untrusted detail accessor")
        for size in (0,1,16,30,31):
            with self.assertRaisesRegex(ValueError,"Private 256-bit audit key required"):
                create_financial_audit_chain(bytes(size))
        for size in (32,33,64):
            chain=create_financial_audit_chain(bytes(size))
            self.assertTrue(chain.verify(chain.sign(EVENT,GENESIS),GENESIS))
        for details in (None,[],42,"text",DynamicDetails(amount=1)):
            with self.assertRaisesRegex(ValueError,"Invalid financial audit event identity"):
                self.chain.sign({**EVENT,"details":details},GENESIS)
