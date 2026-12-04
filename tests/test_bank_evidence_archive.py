"""encrypted quarantine, admission and read-only recovery."""
import hashlib,hmac,json,unittest
from array import array
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock,Mock,patch
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from ing_anaf_sdk.bank_evidence_archive import create_bank_evidence_archive as create,admit_bank_evidence as admit,audit_bank_evidence_recovery as audit
DATA=b"sample test banking data - UNVERIFIED"
KEY=bytes([0x91])*32
INDEX=bytes([0x28])*32
C={"commandId":"claim-1","accountScope":"merchant-1","actorSubject":"operator-1","source":{"kind":"bank_statement","format":"csv"},"sha256":hashlib.sha256(DATA).hexdigest(),"byteLength":len(DATA)}
OTHER={**C,"commandId":"claim-2"}
UNKNOWN={"kind":"outcome_unknown"}
INVALID={"kind":"invalid_candidate"}
INTEGRITY={"kind":"integrity_exception"}
def candidate(data,**p):return {**C,"sha256":hashlib.sha256(data).hexdigest(),"byteLength":len(data),**p}
def fixture():
    values={};records={}
    async def put(id,v):
        if id in values:return "existing"
        values[id]=dict(v);return "created"
    async def get(id):return values.get(id)
    async def register(c):
        key=(c["accountScope"],c["commandId"])
        if key in records:return {"kind":"replayed","candidate":records[key]}
        records[key]=c;return {"kind":"recorded","candidate":c}
    store=SimpleNamespace(put_if_absent=AsyncMock(side_effect=put),get=AsyncMock(side_effect=get))
    archive=create(key_id="v1",encryption_key=KEY,index_key=INDEX,store=store)
    return SimpleNamespace(archive=archive,store=store,values=values,records=records,authorize=AsyncMock(return_value=True),manifest=SimpleNamespace(register=AsyncMock(side_effect=register)))
def recovery(f,manifests=None,pending=0):
    manifests=[C] if manifests is None else manifests
    return {"archive":f.archive,"ledger":SimpleNamespace(list_unverified=AsyncMock(return_value={"kind":"complete","revision":"rev-1","manifests":manifests})),"catalog":SimpleNamespace(list_opaque_objects=AsyncMock(return_value={"kind":"complete","revision":"rev-1","objectIds":list(f.values),"pendingCount":pending}))}
async def admission(f,c=C,data=DATA,**p):return await admit(c,data,**{"archive":f.archive,"authorize":f.authorize,"manifest":f.manifest,**p})
def tamper(f):
    id=next(iter(f.values));r=f.values[id];raw=bytearray(r["sealedBytes"]);raw[15]^=1;f.values[id]={**r,"sealedBytes":bytes(raw)}
class BankArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_encrypted_create_replay_scope(self):
        f=fixture();a=f.archive
        result=await a.archive(C,DATA);self.assertEqual(result["kind"],"archived_unverified")
        oid=result["objectId"];self.assertNotIn(DATA,f.values[oid]["sealedBytes"])
        self.assertEqual(await a.inspect(C),{"kind":"intact_unverified","objectId":oid,"sha256":C["sha256"]})
        self.assertEqual((await a.archive(C,DATA))["kind"],"already_archived_unverified")
        self.assertEqual(await a.archive({**C,"actorSubject":"other-actor"},DATA),INTEGRITY)
        self.assertEqual(len(f.values),1)
        self.assertEqual(await a.inspect({**C,"accountScope":"merchant-2"}),{"kind":"not_found"})
        tamper(f);self.assertEqual(await a.inspect(C),INTEGRITY)
    def test_exact_independent_hmac(self):
        f=fixture();oid=hmac.new(INDEX,json.dumps(["bank-archive:v1",C["accountScope"],C["commandId"]],separators=(",",":")).encode(),hashlib.sha256).hexdigest()
        self.assertEqual(f.archive.identify(C),{"kind":"identified_unverified","objectId":oid})
        self.assertNotEqual(f.archive.identify(OTHER),f.archive.identify(C))
    async def test_invalid_candidate_and_source(self):
        f=fixture()
        class Hostile(dict):
            def __getitem__(self,k):raise AssertionError("Hostile candidate evaluated")
        invalid=[None,[],123,True,"candidate",MappingProxyType(C),Hostile(C),{**C,"extra":True},{**{k:v for k,v in C.items() if k!="commandId"},1:"claim-1"}]
        invalid.extend({**C,**p} for p in ({"commandId":1},{"commandId":""},{"accountScope":1},{"accountScope":""},{"actorSubject":1},{"actorSubject":""},{"sha256":1},{"sha256":"bad"},{"byteLength":"1"},{"byteLength":1.5},{"byteLength":0},{"byteLength":2097153}))
        invalid.extend({**C,"source":s} for s in ({"kind":"unknown","format":"csv"},{"kind":"merchant_report","format":"csv"},{"kind":"bank_statement","format":"unqualified"},{"kind":"bank_statement","format":None},{"kind":123,"format":"csv"},{"kind":"bank_statement","format":"zip"},{**C["source"],"extra":True}))
        for raw in invalid:
            self.assertEqual(f.archive.identify(raw),INVALID);self.assertEqual(await f.archive.inspect(raw),INVALID)
            self.assertEqual(await f.archive.archive(raw,DATA),INVALID)
        for kind,fmt in (("bank_statement","csv"),("bank_statement","camt052"),("bank_statement","mt940"),("bank_statement","mt942"),("merchant_report","unqualified")):
            self.assertEqual(f.archive.identify({**C,"source":{"kind":kind,"format":fmt}})["kind"],"identified_unverified")
        f.store.get.assert_not_awaited();f.store.put_if_absent.assert_not_awaited()
    async def test_key_and_payload_bounds(self):
        f=fixture();config={"key_id":"v1","encryption_key":KEY,"index_key":INDEX,"store":f.store}
        for p in ({"key_id":"bad id"},{"key_id":1},{"encryption_key":"bad"},{"index_key":"bad"},{"encryption_key":[1]*32},{"index_key":[2]*32},{"encryption_key":bytes(31)},{"index_key":bytes(31)},{"encryption_key":bytes(33)},{"index_key":bytes(33)},{"index_key":KEY}):
            with self.assertRaises(ValueError):create(**{**config,**p})
        for data in (b"",b"x","bad",123,bytes(2097153),memoryview(array("I",[0])*524289)):
            self.assertEqual(await f.archive.archive(C,data),INVALID)
        self.assertEqual(await f.archive.archive({**C,"sha256":"a"*64},DATA),INVALID)
        f.store.put_if_absent.assert_not_awaited()
        big=bytes([4])*2097152;c=candidate(big)
        self.assertEqual((await f.archive.archive(c,big))["kind"],"archived_unverified")
        self.assertEqual((await f.archive.inspect(dict(reversed(list(c.items())))))["kind"],"intact_unverified")
        self.assertEqual((await f.archive.archive(candidate(b"x",commandId="one-byte"),b"x"))["kind"],"archived_unverified")
    async def test_stored_object_and_unknown_ack(self):
        f=fixture();await f.archive.archive(C,DATA);id=next(iter(f.values));record=f.values[id]
        for p in ({"objectId":"foreign"},{"keyId":"foreign"},{"sealedBytes":"bad"},{"sealedBytes":[]},{"sealedBytes":123},{"sealedBytes":bytes(28)},{"sealedBytes":bytes(2097152+29)}):
            f.values[id]={**record,**p};self.assertEqual(await f.archive.inspect(C),INTEGRITY)
        f.values[id]=record;f.store.get.side_effect=ConnectionError()
        self.assertEqual(await f.archive.inspect(C),UNKNOWN)
        f.store.get.side_effect=None;f.store.get.return_value=None
        self.assertEqual(await f.archive.archive(C,DATA),INTEGRITY)
        f.store.put_if_absent.side_effect=ConnectionError();self.assertEqual(await f.archive.archive(C,DATA),UNKNOWN)
        f.store.put_if_absent.side_effect=None;f.store.put_if_absent.return_value="unexpected"
        self.assertEqual(await f.archive.archive(C,DATA),UNKNOWN)
    async def test_valid_gcm_wrong_plaintext(self):
        f=fixture();oid=f.archive.identify(C)["objectId"]
        for claim,plaintext in (({**C,"byteLength":len(DATA)+1},DATA),(C,b"E"*len(DATA))):
            nonce=bytes([3])*12;aad=json.dumps(["bank-archive:v1",oid,"v1",claim],separators=(",",":")).encode()
            sealed=AESGCM(KEY).encrypt(nonce,plaintext,aad)
            f.values[oid]={"objectId":oid,"keyId":"v1","sealedBytes":nonce+sealed[-16:]+sealed[:-16]}
            self.assertEqual(await f.archive.inspect(claim),INTEGRITY)
    async def test_admission_replay_and_unknown_manifest(self):
        f=fixture()
        async def lost(c):
            f.records[(c["accountScope"],c["commandId"])]=c;raise ConnectionError()
        original=f.manifest.register.side_effect;f.manifest.register.side_effect=lost
        self.assertEqual(await admission(f),UNKNOWN);self.assertEqual(len(f.values),1)
        f.manifest.register.side_effect=original
        result=await admission(f)
        self.assertEqual(result,{"kind":"quarantined_unverified","objectId":f.archive.identify(C)["objectId"],"sha256":C["sha256"]})
        self.assertEqual(await admission(f),result);self.assertEqual((len(f.records),len(f.values)),(1,1))
        self.assertEqual(DATA,b"sample test banking data - UNVERIFIED")
    async def test_admission_authority_and_bad_bytes(self):
        f=fixture()
        for data in (DATA[:-1],DATA+b"x",b"x"*len(DATA),"bad",b"",memoryview(array("I",[0])*524289)):
            self.assertEqual(await admission(f,data=data),INVALID)
        self.assertEqual(await admission(f,c=None),INVALID)
        self.assertEqual(await admission(f,c={**C,"sha256":"a"*64}),INVALID)
        f.authorize.assert_not_awaited()
        for ack in (False,"true"):
            f.authorize.return_value=ack;self.assertEqual(await admission(f),{"kind":"not_authorized"})
        f.store.put_if_absent.assert_not_awaited();f.manifest.register.assert_not_awaited()
    async def test_admission_rejects_corruption_and_wrong_ack(self):
        f=fixture();await f.archive.archive(C,DATA);tamper(f)
        self.assertEqual(await admission(f),INTEGRITY);f.manifest.register.assert_not_awaited()
        f=fixture();f.manifest.register.side_effect=None
        for ack,expected in (({"kind":"conflict"},{"kind":"conflict"}),(UNKNOWN,UNKNOWN),(None,INTEGRITY),({"kind":"unknown","candidate":C},INTEGRITY),({"kind":"recorded","candidate":None},INTEGRITY),({"kind":"recorded","candidate":{**C,"accountScope":"other"}},INTEGRITY)):
            f.manifest.register.return_value=ack;self.assertEqual(await admission(f),expected)
        self.assertEqual(len(f.values),1)
    async def test_archive_identity_and_ack_fences(self):
        f=fixture();a=f.archive;oid=a.identify(C)["objectId"]
        for raw in (INVALID,{"kind":"identified_unverified","objectId":"bad"}):
            with patch.object(a,"identify",return_value=raw):
                self.assertEqual(await admission(f),INTEGRITY)
        f.store.put_if_absent.assert_not_awaited()
        for raw,expected in (({"kind":"conflict"},{"kind":"conflict"}),(UNKNOWN,UNKNOWN),(INTEGRITY,INTEGRITY),({"kind":"archived_unverified","objectId":"other"},INTEGRITY)):
            with patch.object(a,"archive",AsyncMock(return_value=raw)):
                self.assertEqual(await admission(f),expected)
        for raw,expected in ((UNKNOWN,UNKNOWN),({"kind":"not_found"},INTEGRITY),({"kind":"intact_unverified","objectId":oid,"sha256":"bad"},INTEGRITY),({"kind":"intact_unverified","objectId":"b"*64,"sha256":C["sha256"]},INTEGRITY)):
            with patch.object(a,"inspect",AsyncMock(return_value=raw)):
                self.assertEqual(await admission(f),expected)
        f.manifest.register.assert_not_awaited()
    async def test_inventory_intact_and_counts(self):
        f=fixture();await f.archive.archive(C,DATA)
        self.assertEqual(await audit(**recovery(f)),{"kind":"inventory_intact_unverified","manifestCount":1,"encryptedObjectCount":1,"intactUnverified":1,"missingOriginal":0,"corruptOriginal":0,"unlinkedEncrypted":0,"pendingTemporary":0})
        await f.archive.archive(OTHER,DATA);tamper(f)
        self.assertEqual(await audit(**recovery(f,[C,{**C,"commandId":"missing"}],2)),{"kind":"review_required","manifestCount":2,"encryptedObjectCount":2,"intactUnverified":0,"missingOriginal":1,"corruptOriginal":1,"unlinkedEncrypted":1,"pendingTemporary":2})
        self.assertEqual(len(f.values),2)
    async def test_bad_inventory_before_inspection(self):
        f=fixture();await f.archive.archive(C,DATA);p=recovery(f);id=next(iter(f.values))
        lm=p["ledger"].list_unverified;lc=p["catalog"].list_opaque_objects;m=lm.return_value;cat=lc.return_value
        with patch.object(f.archive,"identify",wraps=f.archive.identify) as identify,patch.object(f.archive,"inspect",wraps=f.archive.inspect) as inspect:
            for raw in [None,*({**m,**q} for q in ({"kind":"unavailable"},{"revision":"bad rev"},{"revision":123},{"manifests":None},{"manifests":[None]},{"manifests":[C,C]},{"manifests":[C]*10001}))]:
                lm.return_value=raw;self.assertEqual(await audit(**p),UNKNOWN)
            lm.return_value=m
            for raw in [None,*({**cat,**q} for q in ({"kind":"unavailable"},{"revision":"bad rev"},{"revision":123},{"objectIds":None},{"objectIds":[id,id]},{"objectIds":[123]},{"objectIds":["bad"]},{"objectIds":[id]*10001},{"pendingCount":-1},{"pendingCount":1.5},{"pendingCount":10001}))]:
                lc.return_value=raw;self.assertEqual(await audit(**p),UNKNOWN)
            identify.assert_not_called();inspect.assert_not_awaited()
    async def test_inventory_second_snapshot_exact(self):
        f=fixture();await f.archive.archive(C,DATA)
        for port,patches in (("ledger",({"kind":"unavailable"},{"revision":"rev-2"},{"manifests":[{**C,"actorSubject":"other"}]})),("catalog",({"kind":"unavailable"},{"revision":"rev-2"},{"pendingCount":1},{"objectIds":[next(iter(f.values)),"a"*64]}))):
            for q in patches:
                p=recovery(f);method=p[port].list_unverified if port=="ledger" else p[port].list_opaque_objects
                original=method.return_value;method.side_effect=[original,{**original,**q}]
                self.assertEqual(await audit(**p),UNKNOWN)
        p=recovery(f);p["ledger"].list_unverified.side_effect=ConnectionError();self.assertEqual(await audit(**p),UNKNOWN)
    async def test_inventory_identity_observation_contradictions(self):
        f=fixture();await f.archive.archive(C,DATA);id=next(iter(f.values));p=recovery(f)
        for raw in (INVALID,{"kind":"identified_unverified","objectId":"bad"},{"kind":"identified_unverified","objectId":123}):
            with patch.object(f.archive,"identify",return_value=raw):self.assertEqual(await audit(**p),UNKNOWN)
        for raw in ({"kind":"not_found"},UNKNOWN,{"kind":"intact_unverified","objectId":id,"sha256":"bad"},{"kind":"intact_unverified","objectId":"bad","sha256":C["sha256"]}):
            with patch.object(f.archive,"inspect",AsyncMock(return_value=raw)):self.assertEqual(await audit(**p),UNKNOWN)
        p["catalog"].list_opaque_objects.return_value={"kind":"complete","revision":"rev-1","objectIds":[],"pendingCount":0}
        self.assertEqual(await audit(**p),UNKNOWN)
        p=recovery(f,[C,OTHER])
        with patch.object(f.archive,"identify",return_value={"kind":"identified_unverified","objectId":id}),patch.object(f.archive,"inspect",AsyncMock(return_value={"kind":"intact_unverified","objectId":id,"sha256":C["sha256"]})) as inspect:
            self.assertEqual(await audit(**p),UNKNOWN);inspect.assert_awaited_once()


    async def test_nonliteral_archive_and_manifest_acknowledgements(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe equality")
            def __ne__(self,other):raise AssertionError("unsafe equality")
        f=fixture()
        self.assertEqual(f.archive.identify({**C,"source":{"kind":Fake(),"format":"csv"}}),INVALID)
        f.store.put_if_absent.side_effect=None
        f.store.put_if_absent.return_value=Fake()
        self.assertEqual(await f.archive.archive(C,DATA),UNKNOWN)
        f.store.get.assert_not_awaited()
        f=fixture();f.manifest.register.side_effect=None
        f.manifest.register.return_value={"kind":Fake(),"candidate":C}
        self.assertEqual(await admission(f),INTEGRITY)
