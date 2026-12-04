"""bounded ZIP parsing and exact official custody."""
import base64,hashlib,struct,unittest,zlib
from array import array
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.archive_evidence import inspect_fiscal_zip as inspect,archive_official_fiscal_response as archive,MAX_ARCHIVE_BYTES

def member(name="invoice.xml",data=b"",method=0,extra=b"",suffix=b""):
    name=name.encode("utf-8")
    if method==8:
        c=zlib.compressobj(wbits=-15);packed=c.compress(data)+c.flush()+suffix
    else:packed=data+suffix
    crc=zlib.crc32(data)
    local=bytearray(30);directory=bytearray(46)
    struct.pack_into("<IHHHHHIIIHH",local,0,0x04034b50,20,0,method,0,0,crc,len(packed),len(data),len(name),len(extra))
    struct.pack_into("<IHHHHHHIIIHHHHHII",directory,0,0x02014b50,20,20,0,method,0,0,crc,len(packed),len(data),len(name),len(extra),0,0,0,0,0)
    return bytes(local)+name+extra+packed,bytes(directory)+name+extra
def zip_of(*members,gap=b"",comment=b""):
    locals_=bytearray();central=bytearray()
    for index,(local,entry) in enumerate(members):
        if index:locals_.extend(gap)
        d=bytearray(entry);struct.pack_into("<I",d,42,len(locals_));central.extend(d);locals_.extend(local)
    end=struct.pack("<IHHHHIIH",0x06054b50,0,0,len(members),len(members),len(central),len(locals_),len(comment))
    return bytes(locals_+central+end+comment)
BASE=zip_of(member())
C=30+len("invoice.xml");E=len(BASE)-22
def mutate(*patches):
    b=bytearray(BASE)
    for offset,fmt,value in patches:struct.pack_into("<"+fmt,b,offset,value)
    return bytes(b)
MSG={"id":"9","requestId":"123","createdAt":"","messageType":"invoice","details":""}
def fixture(data=BASE):
    files={}
    async def put(k,v):files[k]=bytes(v)
    async def get(k):return files[k]
    return {"issuer_cui":"12345674","upload_index":"123","client":SimpleNamespace(status=AsyncMock(return_value={"status":"ok","downloadId":"9"}),list_messages=AsyncMock(return_value=[MSG]),download=AsyncMock(return_value=data)),"storage":SimpleNamespace(put=AsyncMock(side_effect=put),get=AsyncMock(side_effect=get))}
class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_payload_and_classic_zip(self):
        for method in (0,8):
            data=b"<Invoice>Synthetic</Invoice>"
            raw=zip_of(member(data=data,method=method))
            self.assertEqual(inspect(raw),{"sha256":hashlib.sha256(raw).hexdigest(),"memberNames":["invoice.xml"],"compressedBytes":len(raw),"declaredExpandedBytes":len(data)})
        self.assertEqual(inspect(BASE)["memberNames"],["invoice.xml"])
        with self.assertRaises(ValueError):inspect(zip_of(member(data=b"<Invoice/>",method=8,suffix=b"hidden")))
    def test_size_and_eocd(self):
        for raw in (b"PK fake",bytes(21),bytes(MAX_ARCHIVE_BYTES+1),memoryview(array("I",[0])*(MAX_ARCHIVE_BYTES//4+1))):
            with self.assertRaisesRegex(ValueError,"ZIP size"):inspect(raw)
        for patches in (((E+20,"H",1),),((E,"I",0),)):
            with self.assertRaisesRegex(ValueError,"Missing ZIP end-of-directory"):inspect(mutate(*patches))
        fake=struct.pack("<IHHHHIIH",0x06054b50,0,0,0,0,0,0,1)
        self.assertEqual(inspect(zip_of(member(),comment=fake))["memberNames"],["invoice.xml"])
        self.assertEqual(inspect(zip_of(member(),comment=b"x"*65535))["memberNames"],["invoice.xml"])
        class HostileBytes(bytes):
            def __len__(self):raise AssertionError("Untrusted length evaluated")
        with self.assertRaises(ValueError):inspect(HostileBytes(BASE))
        for offset in (E+12,E+16):
            with self.assertRaisesRegex(ValueError,"Invalid ZIP directory range"):inspect(mutate((offset,"I",0xffffffff)))
        with self.assertRaises(ValueError):inspect(BASE[:E]+b"hidden"+BASE[E:])
    def test_directory_and_local_header_matrix(self):
        for patches in (((E+4,"H",1),),((E+6,"H",1),),((E+10,"H",65),),((E+8,"H",0),),((E+8,"H",0),(E+10,"H",0)),((C,"I",0),),((C+34,"H",1),),((C+38,"I",0x10),),((C+5,"B",3),(C+38,"I",0xa0000000)),((C+28,"H",0),),((C+20,"I",0xffffffff),),((C+24,"I",0xffffffff),),((C+42,"I",C),),((C+8,"H",1),),((C+10,"H",99),),((C+24,"I",1),),((C+20,"I",1),(C+24,"I",201)),((C+32,"H",65535),),((6,"H",1),),((28,"H",65535),),((26,"H",1),),((8,"H",8),),((18,"I",1),),((22,"I",1),),((30,"B",ord("x")),),((14,"I",1),(C+16,"I",1))):
            with self.subTest(patches=patches),self.assertRaises(ValueError):inspect(mutate(*patches))
        self.assertEqual(inspect(mutate((C+5,"B",3),(C+38,"I",0x80000000)))["memberNames"],["invoice.xml"])
        for p in ((0,"I",0),(C+42,"I",C-1)):
            with self.assertRaisesRegex(ValueError,"Invalid ZIP local header reference"):inspect(mutate(p))
        with self.assertRaisesRegex(ValueError,"Unsupported or unsafe ZIP member"):inspect(mutate((C+20,"I",1),(C+24,"I",201),(C+10,"H",8)))
        with self.assertRaisesRegex(ValueError,"ZIP local and central headers disagree"):inspect(mutate((C+20,"I",1),(C+24,"I",200),(C+10,"H",8)))
    async def test_ambiguous_zip64_locator_fuzz_regression(self):
        raw=base64.b64decode("AlBLAwQUAAAAAAAAACFcVzTfcAoAAAAKAAAACwAAAGludm9pY2UueG1sPEludm9pY2UvPlBLAQIUAxQAAAAAAAAAIVxXNN9wCgAAAAoAAAALAAAAAAAAAABQSwYHAQAAAABpbnZvaWNlLnhtbFBLBQYAAAAAAQABADkAAAAzAAAAAAA=")[1:]
        self.assertEqual(raw[-42:-38],b"PK\x06\x07")
        with self.assertRaisesRegex(ValueError,"Unsupported ZIP64 locator"):
            inspect(raw)
        f=fixture(raw)
        self.assertEqual(await archive(**f),{"kind":"hold","reason":"unsafe_archive"})
        f["storage"].put.assert_not_awaited()
        # The same entry without the ambiguous marker remains a valid classic ZIP.
        control=bytearray(raw)
        control[-42]=0
        self.assertEqual(inspect(bytes(control))["memberNames"],["invoice.xml"])

    def test_unsupported_zip_extraction_version(self):
        for version in (64,148,255):
            for offset in (4,C+6):
                with self.subTest(version=version,offset=offset),self.assertRaises(ValueError):
                    inspect(mutate((offset,"B",version)))

    def test_names_extras_and_ranges(self):
        for name in ("../private.xml","/invoice.xml","\\invoice.xml","x\\invoice.xml","x:invoice.xml","x\x00.xml","x\x01.xml","x//invoice.xml","x/./invoice.xml","é.xml"):
            with self.assertRaises(ValueError):inspect(zip_of(member(name)))
        self.assertEqual(inspect(zip_of(member(extra=b"\x34\x12\x00\x00")))["memberNames"],["invoice.xml"])
        for extra in (b"\x01",b"\x34\x12\x05\x00",b"\x01\x00\x00\x00",b"\x75\x70\x00\x00",b"\x75\x63\x00\x00"):
            with self.assertRaises(ValueError):inspect(zip_of(member(extra=extra)))
        self.assertEqual(inspect(zip_of(member(),member("other.xml")))["memberNames"],["invoice.xml","other.xml"])
        with self.assertRaisesRegex(ValueError,"between"):inspect(zip_of(member(),member("other.xml"),gap=b"\x00"))
        with self.assertRaisesRegex(ValueError,"duplicate"):inspect(zip_of(member(),member()))
        self.assertEqual(len(inspect(zip_of(*(member(f"{i}.xml") for i in range(64))))["memberNames"]),64)
        with self.assertRaises(ValueError):inspect(zip_of(*(member(f"{i}.xml") for i in range(65))))
    async def test_archived_but_not_implicitly_verified(self):
        f=fixture();result=await archive(**f);digest=hashlib.sha256(BASE).hexdigest()
        scope=hashlib.sha256(b"12345674").hexdigest()[:24]
        self.assertEqual(result,{"kind":"archived","archiveKey":f"fiscal/{scope}/responses/123/{digest}.zip","sha256":digest,"signature":"unverified","documentStatus":"ok","memberNames":["invoice.xml"]})
        f["storage"].put.assert_awaited_once_with(result["archiveKey"],BASE)
        for ack,sig in ((True,"verified"),(False,"rejected"),("true","rejected"),(ConnectionError(),"unverified")):
            f=fixture();f["client"].status.return_value={"status":"nok","downloadId":"9"}
            verifier=SimpleNamespace(verify=AsyncMock(side_effect=ack if isinstance(ack,Exception) else None,return_value=ack))
            r=await archive(**f,verifier=verifier);self.assertEqual(r["signature"],sig);self.assertEqual(r["documentStatus"],"nok")
            verifier.verify.assert_awaited_once_with(BASE,{"issuerCui":"12345674","uploadIndex":"123","downloadId":"9"})
    async def test_exact_message_correlation(self):
        for rows in ([],[MSG,dict(MSG)],[{**MSG,"id":"7"}],[{**MSG,"requestId":"124"}]):
            f=fixture();f["client"].list_messages.return_value=rows
            self.assertEqual(await archive(**f),{"kind":"hold","reason":"message_download_index_mismatch"})
            f["client"].download.assert_not_awaited();f["storage"].put.assert_not_awaited()
    async def test_holds_before_signature_and_storage(self):
        f=fixture()
        with self.assertRaises(ValueError):await archive(**{**f,"issuer_cui":"wrong"})
        with self.assertRaises(ValueError):await archive(**f,list_days=0)
        f["client"].status.return_value={"status":"in prelucrare","downloadId":""}
        self.assertEqual(await archive(**f),{"kind":"processing"})
        f["client"].status.return_value={"status":"unknown","downloadId":"9"}
        self.assertEqual(await archive(**f),{"kind":"hold","reason":"unverified_upload_status"})
        f["storage"].put.assert_not_awaited()
        for data in (b"bad",None,memoryview(array("I",[0])*(MAX_ARCHIVE_BYTES//4+1))):
            f=fixture(data)
            self.assertEqual(await archive(**f),{"kind":"hold","reason":"unsafe_archive"});f["storage"].put.assert_not_awaited()
        for data in (b"corrupt",None,zip_of(member("other.xml"))):
            f=fixture();f["storage"].get.side_effect=None;f["storage"].get.return_value=data
            verifier=SimpleNamespace(verify=AsyncMock(return_value=True))
            self.assertEqual(await archive(**f,verifier=verifier),{"kind":"hold","reason":"archive_integrity_failed"})
            verifier.verify.assert_not_awaited()

    async def test_invalid_identity_and_period_precede_provider_access(self):
        class Nonliteral(str):
            pass
        for changes in ({"issuer_cui":Nonliteral("12345674")},{"upload_index":Nonliteral("123")},{"list_days":False},{"list_days":61}):
            f=fixture()
            with self.assertRaises(ValueError):
                await archive(**{**f,**changes})
            f["client"].status.assert_not_awaited()
            f["client"].list_messages.assert_not_awaited()
            f["storage"].put.assert_not_awaited()

    async def test_unavailable_status_and_message_inventory_prevent_download(self):
        for port,reason in (("status","provider_status_unavailable"),("list_messages","message_inventory_unavailable")):
            f=fixture()
            getattr(f["client"],port).side_effect=TimeoutError()
            self.assertEqual(await archive(**f),{"kind":"hold","reason":reason})
            f["client"].download.assert_not_awaited()
            f["storage"].put.assert_not_awaited()
        f=fixture()
        f["client"].list_messages.return_value=[{"id":True,"requestId":"123"}]
        self.assertEqual(await archive(**f),{"kind":"hold","reason":"message_inventory_unavailable"})
        f["client"].download.assert_not_awaited()

    async def test_lost_archive_write_ack_never_claims_verified_evidence(self):
        f=fixture()
        original=f["storage"].put.side_effect
        async def lost_ack(key,contents):
            await original(key,contents)
            raise TimeoutError()
        f["storage"].put.side_effect=lost_ack
        verifier=SimpleNamespace(verify=AsyncMock(return_value=True))
        self.assertEqual(await archive(**f,verifier=verifier),{"kind":"hold","reason":"archive_write_unconfirmed"})
        f["storage"].get.assert_not_awaited()
        verifier.verify.assert_not_awaited()
        f["storage"].put.side_effect=original
        self.assertEqual((await archive(**f,verifier=verifier))["signature"],"verified")
        verifier.verify.assert_awaited_once()
