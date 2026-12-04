"""synthetic signatures only."""
import hashlib,io,unittest,zipfile
from types import SimpleNamespace,MappingProxyType
from unittest.mock import AsyncMock
from ing_anaf_sdk.official_read_only_evidence import verify_official_fiscal_evidence as verify

TARGET={"issuerCui":"12345674","uploadIndex":"12345","documentId":"INV-001","kind":"Invoice"}
CLAIMS={k:TARGET[k] for k in ("issuerCui","documentId","kind")}
MESSAGE={"id":"67890","requestId":"12345","messageType":"FACTURA TRIMISA","createdAt":"","details":""}
def fixture():
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z: z.writestr("invoice.xml",b"")
    archive=stream.getvalue()
    client=SimpleNamespace(status=AsyncMock(return_value={"status":"ok","downloadId":"67890"}),list_messages=AsyncMock(return_value=[dict(MESSAGE)]),download=AsyncMock(return_value=archive))
    objects={};committed=None
    async def put(k,v): objects[k]=bytes(v)
    async def get(k): return objects[k]
    async def record(v):
        nonlocal committed
        committed=dict(v)
        return "recorded"
    async def read(t): return dict(committed) if committed else None
    return {"target":dict(TARGET),"client":client,"storage":SimpleNamespace(put=AsyncMock(side_effect=put),get=AsyncMock(side_effect=get)),"signature_verifier":SimpleNamespace(verify=AsyncMock(return_value=True)),"claims_reader":SimpleNamespace(read_claims=AsyncMock(return_value=dict(CLAIMS))),"audit":SimpleNamespace(record=AsyncMock(side_effect=record),read=AsyncMock(side_effect=read))}
def hold(reason): return {"kind":"hold","reason":reason}
class OfficialEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_verified_readback(self):
        f=fixture()
        result=await verify(**f)
        self.assertEqual(result,{"kind":"verified","sha256":hashlib.sha256(f["client"].download.return_value).hexdigest(),"downloadId":"67890"})
        f["signature_verifier"].verify.assert_awaited_once()
        f["audit"].read.assert_awaited_once_with(TARGET)
        self.assertEqual(f["audit"].record.call_args.args[0]["documentId"],TARGET["documentId"])
    async def test_signature_required(self):
        for patch in ({"signature_verifier":None},{"claims_reader":None}):
            f=fixture()
            self.assertEqual(await verify(**{**f,**patch}),hold("trusted_verifier_not_configured"))
            f["audit"].record.assert_not_awaited()
        for value in (False,"true",1,None):
            f=fixture();f["signature_verifier"].verify.return_value=value
            self.assertEqual(await verify(**f),hold("official_signature_not_verified"))
            f["audit"].record.assert_not_awaited()
    async def test_claims(self):
        for value in (None,{**CLAIMS,"issuerCui":"other"},{**CLAIMS,"kind":"CreditNote"},{**CLAIMS,"documentId":"OTHER"}):
            f=fixture();f["claims_reader"].read_claims.return_value=value
            self.assertEqual(await verify(**f),hold("signed_document_identity_mismatch"))
            f["audit"].record.assert_not_awaited()
    async def test_duplicate_and_wrong_message(self):
        for messages in ([MESSAGE,MESSAGE],[{**MESSAGE,"id":"123"}],[{**MESSAGE,"messageType":"other"}],[{**MESSAGE,"requestId":"other"}]):
            f=fixture();f["client"].list_messages.return_value=messages
            self.assertEqual(await verify(**f),hold("official_spv_message_identity_mismatch"))
            f["client"].download.assert_not_awaited()
    async def test_processing_and_rejection(self):
        f=fixture();f["client"].status.return_value={"status":"in prelucrare","downloadId":""}
        self.assertEqual(await verify(**f),{"kind":"processing"})
        f["client"].status.return_value={"status":"nok","downloadId":"67890"}
        self.assertEqual((await verify(**f))["kind"],"hold")
    async def test_snapshot_and_immutable_bytes(self):
        f=fixture();original=f["client"].download.return_value
        async def status(_):
            f["target"]["documentId"]="CHANGED"
            return {"status":"ok","downloadId":"67890"}
        async def sig(data,_):
            self.assertIs(type(data),bytes)
            data=bytes(len(data))
            return True
        async def claims(data):
            self.assertEqual(data,original)
            return CLAIMS
        f["client"].status.side_effect=status;f["signature_verifier"].verify.side_effect=sig;f["claims_reader"].read_claims.side_effect=claims
        self.assertEqual((await verify(**f))["kind"],"verified")
        self.assertEqual(f["audit"].record.call_args.args[0]["documentId"],TARGET["documentId"])
    async def test_uncertain_write_and_read(self):
        f=fixture();f["audit"].record.side_effect=None;f["audit"].record.return_value="outcome_unknown"
        self.assertEqual((await verify(**f))["kind"],"hold")
        f=fixture();f["audit"].read.side_effect=ConnectionError()
        self.assertEqual((await verify(**f))["kind"],"hold")
        f=fixture();f["audit"].read.side_effect=None;f["audit"].read.return_value=None
        self.assertEqual(await verify(**f),hold("verified_evidence_readback_mismatch"))
    async def test_exact_plain_receipt(self):
        transforms=[lambda r:[],lambda r:MappingProxyType(r),lambda r:{**r,"extra":True}]
        transforms.extend((lambda r,field=field:{**r,field:"different"}) for field in ("issuerCui","uploadIndex","documentId","kind","downloadId","sha256"))
        class Hostile(dict):
            def __eq__(self,other): raise AssertionError("Non-plain receipt compared")
        transforms.append(Hostile)
        for transform in transforms:
            f=fixture();read=f["audit"].read.side_effect
            async def wrong(t): return transform(await read(t))
            f["audit"].read.side_effect=wrong
            self.assertEqual(await verify(**f),hold("verified_evidence_readback_mismatch"))
    async def test_invalid_target_and_days(self):
        f=fixture()
        for patch in ({"issuerCui":1},{"issuerCui":"bad"},{"uploadIndex":1},{"uploadIndex":"bad"},{"documentId":1},{"documentId":"bad id"},{"kind":"other"}):
            self.assertEqual(await verify(**{**f,"target":{**TARGET,**patch}}),hold("invalid_persisted_document_identity"))
        for days in (0,61,1.5):
            self.assertEqual(await verify(**f,days=days),hold("invalid_message_lookup_window"))
        f["client"].status.assert_not_awaited()
    async def test_read_and_custody_failures(self):
        for port,reason in (("status","provider_status_unavailable"),("list_messages","official_spv_message_unavailable"),("download","archive_download_or_custody_failed")):
            f=fixture();getattr(f["client"],port).side_effect=ConnectionError()
            self.assertEqual(await verify(**f),hold(reason))
        f=fixture();f["storage"].get.side_effect=None;f["storage"].get.return_value=b"corrupt"
        self.assertEqual(await verify(**f),hold("archive_readback_mismatch"))
        f["signature_verifier"].verify.assert_not_awaited()


    async def test_nonliteral_signed_identity_or_audit_ack_never_verified(self):
        class Fake:
            def __eq__(self,other):raise AssertionError("unsafe equality")
            def __ne__(self,other):raise AssertionError("unsafe equality")
        f=fixture();f["claims_reader"].read_claims.return_value={**CLAIMS,"documentId":Fake()}
        self.assertEqual(await verify(**f),hold("signed_document_identity_mismatch"))
        f["audit"].record.assert_not_awaited()
        f=fixture();f["audit"].record.side_effect=None;f["audit"].record.return_value=Fake()
        self.assertEqual(await verify(**f),hold("verified_evidence_not_committed"))
        f["audit"].read.assert_not_awaited()
        f=fixture();f["client"].list_messages.return_value=[MESSAGE,{**MESSAGE,"requestId":Fake()}]
        self.assertEqual(await verify(**f),hold("official_spv_message_unavailable"))
        f["client"].download.assert_not_awaited()

    async def test_nonrecord_target_rejected_before_provider_access(self):
        for target in (None, [], MappingProxyType(TARGET)):
            f=fixture()
            self.assertEqual(await verify(**{**f,"target":target}),hold("invalid_persisted_document_identity"))
            f["client"].status.assert_not_awaited()
            f["storage"].put.assert_not_awaited()

    async def test_same_length_archive_readback_digest_mismatch(self):
        f=fixture()
        original=f["client"].download.return_value
        changed=bytearray(original)
        changed[-1]^=1
        self.assertEqual(len(changed),len(original))
        self.assertNotEqual(hashlib.sha256(changed).digest(),hashlib.sha256(original).digest())
        f["storage"].get.side_effect=None
        f["storage"].get.return_value=bytes(changed)
        self.assertEqual(await verify(**f),hold("archive_readback_mismatch"))
        f["signature_verifier"].verify.assert_not_awaited()
        f["audit"].record.assert_not_awaited()
