"""exact XML, write-ahead and uncertain POST."""
import unittest,hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from ing_anaf_sdk.fiscal_submission import FiscalSubmissionPorts,submit_fiscal_document as submit,validate_and_submit_fiscal_document as validated
from ing_anaf_sdk.status_evidence import interpret_anaf_status,messages_for_upload
INPUT={"submissionId":"invoice-01","issuerCui":"12345674","xml":"<Invoice/>","standard":"UBL","b2c":False}
GOOD={"valid":True,"standard":"FACT1","ruleCodes":[],"messages":[]}
REVIEW={"kind":"manual_review"}
def fixture():
    objects={};calls=[];cell={"row":None}
    async def prepare(i):
        calls.append("prepare")
        if cell["row"] is not None:return {"kind":"existing","attempt":dict(cell["row"])}
        cell["row"]={k:i[k] for k in ("submissionId","issuerCui","xmlSha256","standard","b2c","state")}
        return {"kind":"prepared","attempt":dict(cell["row"])}
    async def started(id):calls.append("started");cell["row"]["state"]="call_started";return True
    async def accepted(id,index):calls.append("accepted");cell["row"].update(state="accepted",uploadIndex=index);return True
    async def rejected(id,reason):calls.append("rejected");cell["row"]["state"]="verified_rejection";return True
    async def uncertain(id,reason):calls.append("uncertain");cell["row"]["state"]="uncertain"
    async def put(k,v):calls.append("archive");objects[k]=bytes(v)
    async def get(k):calls.append("readback");return objects[k]
    async def upload(i):calls.append("upload");return {"kind":"accepted","uploadIndex":"12345"}
    store=SimpleNamespace(prepare=AsyncMock(side_effect=prepare),mark_call_started=AsyncMock(side_effect=started),mark_accepted=AsyncMock(side_effect=accepted),mark_verified_rejection=AsyncMock(side_effect=rejected),mark_uncertain=AsyncMock(side_effect=uncertain))
    ports=FiscalSubmissionPorts(store,SimpleNamespace(put=AsyncMock(side_effect=put),get=AsyncMock(side_effect=get)),SimpleNamespace(upload=AsyncMock(side_effect=upload)))
    return SimpleNamespace(input=dict(INPUT),ports=ports,calls=calls,cell=cell,objects=objects)
async def run(f,**patch):return await submit({**f.input,**patch},f.ports)
class FiscalSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_exact_archive(self):
        f=fixture();self.assertEqual(await run(f),{"kind":"accepted","uploadIndex":"12345"})
        self.assertEqual(f.calls,["archive","readback","prepare","started","upload","accepted"])
        digest=hashlib.sha256(INPUT["xml"].encode()).hexdigest();issuer=hashlib.sha256(INPUT["issuerCui"].encode()).hexdigest()[:24]
        self.assertEqual(f.objects,{f"fiscal/{issuer}/{digest}.xml":INPUT["xml"].encode()})
        self.assertEqual(await run(f),{"kind":"already_recorded","state":"accepted"});f.ports.transport.upload.assert_awaited_once()
    async def test_uncertain_post_not_repeated(self):
        f=fixture();f.ports.transport.upload.side_effect=TimeoutError()
        self.assertEqual(await run(f),REVIEW);self.assertEqual(await run(f),{"kind":"already_recorded","state":"uncertain"})
        f.ports.transport.upload.assert_awaited_once()
    async def test_bad_archive_and_marker_before_post(self):
        f=fixture();f.ports.archive.get.side_effect=None;f.ports.archive.get.return_value=b"<wrong/>"
        with self.assertRaisesRegex(ValueError,"artifact"):await run(f)
        f.ports.store.prepare.assert_not_awaited();f.ports.transport.upload.assert_not_awaited()
        for value in (False,"true"):
            f=fixture();f.ports.store.mark_call_started.side_effect=None;f.ports.store.mark_call_started.return_value=value
            self.assertEqual(await run(f),REVIEW);f.ports.transport.upload.assert_not_awaited()
    async def test_uncommitted_receipt(self):
        for value in (False,"true",ConnectionError()):
            f=fixture();m=f.ports.store.mark_accepted;m.side_effect=value if isinstance(value,Exception) else None;m.return_value=value
            self.assertEqual(await run(f),{"kind":"manual_review","uploadIndex":"12345"})
            self.assertEqual(await run(f),{"kind":"already_recorded","state":"uncertain"});f.ports.transport.upload.assert_awaited_once()
        f=fixture();f.ports.store.mark_accepted.side_effect=ConnectionError();f.ports.store.mark_uncertain.side_effect=ConnectionError()
        self.assertEqual(await run(f),{"kind":"manual_review","uploadIndex":"12345"})
        self.assertEqual(await run(f),{"kind":"already_recorded","state":"call_started"});f.ports.transport.upload.assert_awaited_once()
    async def test_invalid_provider_and_rejection_bounds(self):
        for raw in (None,{"kind":"accepted","uploadIndex":"not-an-id"},{"kind":"verified_rejection","reason":""},{"kind":"verified_rejection","reason":"x"*257},{"kind":"verified_rejection","reason":123},{"kind":"verified_rejection","reason":None}):
            f=fixture();f.ports.transport.upload.side_effect=None;f.ports.transport.upload.return_value=raw
            self.assertEqual(await run(f),REVIEW);f.ports.store.mark_verified_rejection.assert_not_awaited()
            f.ports.store.mark_uncertain.assert_awaited_once_with(INPUT["submissionId"],"unverified_provider_response")
        for ack in (True,False,"true",ConnectionError()):
            f=fixture();f.ports.transport.upload.side_effect=None;f.ports.transport.upload.return_value={"kind":"verified_rejection","reason":"x"*256}
            if ack is not True:
                f.ports.store.mark_verified_rejection.side_effect=ack if isinstance(ack,Exception) else None;f.ports.store.mark_verified_rejection.return_value=ack
            self.assertEqual(await run(f),{"kind":"verified_rejection"} if ack is True else REVIEW)
            f.ports.store.mark_verified_rejection.assert_awaited_once_with(INPUT["submissionId"],"x"*256)
            self.assertEqual(f.ports.store.mark_uncertain.await_count,int(ack is not True))
    async def test_validation_before_archive_and_dispatch(self):
        f=fixture()
        async def validate(xml):self.assertEqual(xml,INPUT["xml"]);f.calls.append("validate");return GOOD
        self.assertEqual(await validated(f.input,f.ports,validate),{"kind":"accepted","uploadIndex":"12345"})
        self.assertEqual(f.calls,["validate","archive","readback","prepare","started","upload","accepted"])
        for verdict,kind in (({**GOOD,"valid":False},"validation_rejected"),({**GOOD,"valid":"true"},"validation_unavailable"),({**GOOD,"standard":"FCN"},"validation_unavailable"),(None,"validation_unavailable")):
            f=fixture();self.assertEqual(await validated(f.input,f.ports,AsyncMock(return_value=verdict)),{"kind":kind});self.assertEqual(f.calls,[])
        f=fixture();v=AsyncMock(side_effect=ConnectionError())
        self.assertEqual(await validated(f.input,f.ports,v),{"kind":"validation_unavailable"})
        self.assertEqual(await validated({**f.input,"standard":"CN"},f.ports,v),{"kind":"validation_rejected"});v.assert_awaited_once();self.assertEqual(f.calls,[])
    async def test_mutation_during_validation_and_archive(self):
        f=fixture()
        async def validate(xml):f.input["xml"]="<Invoice>changed</Invoice>";return GOOD
        self.assertEqual((await validated(f.input,f.ports,validate))["kind"],"accepted")
        self.assertEqual(f.ports.transport.upload.call_args.args[0]["xml"],INPUT["xml"])
        f=fixture();original=f.ports.archive.put.side_effect
        async def put(k,v):f.input["xml"]="<Invoice>changed</Invoice>";await original(k,v)
        f.ports.archive.put.side_effect=put
        self.assertEqual((await submit(f.input,f.ports))["kind"],"accepted")
        self.assertEqual(f.ports.transport.upload.call_args.args[0]["xml"],INPUT["xml"])
    async def test_conflicting_route_or_xml_not_replay(self):
        f=fixture();await run(f)
        for p in ({"b2c":True},{"standard":"CN"},{"xml":"<Invoice>other</Invoice>"}):
            self.assertEqual(await run(f,**p),REVIEW)
        f.ports.transport.upload.assert_awaited_once()
    async def test_invalid_request_before_ports(self):
        f=fixture();v=AsyncMock()
        for p in ({"submissionId":"bad id"},{"issuerCui":"bad"},{"issuerCui":None},{"issuerCui":12345674},{"xml":""},{"xml":123},{"xml":"x"*5000001},{"standard":"invalid"},{"b2c":1},{"b2c":None},{"submissionId":12}):
            raw={**INPUT,**p}
            with self.assertRaisesRegex(ValueError,"Invalid fiscal submission request"):await submit(raw,f.ports)
            self.assertEqual(await validated(raw,f.ports,v),{"kind":"validation_rejected"})
        v.assert_not_awaited();self.assertEqual(f.calls,[])
    async def test_invalid_reservation_identity_state_and_receipt(self):
        for raw in (None,{},{"kind":"prepared","attempt":None},{"kind":"unexpected"}):
            f=fixture();f.ports.store.prepare.side_effect=None;f.ports.store.prepare.return_value=raw
            self.assertEqual(await run(f),REVIEW);f.ports.store.mark_call_started.assert_not_awaited();f.ports.transport.upload.assert_not_awaited()
        for p in ({"submissionId":"other"},{"issuerCui":"99999999"},{"xmlSha256":"bad"},{"state":"unknown"},{"state":"call_started"},{"standard":"CN"},{"b2c":True}):
            f=fixture();original=f.ports.store.prepare.side_effect
            async def prepare(i):
                v=await original(i);return {**v,"attempt":{**v["attempt"],**p}}
            f.ports.store.prepare.side_effect=prepare
            self.assertEqual(await run(f),REVIEW);f.ports.store.mark_call_started.assert_not_awaited();f.ports.transport.upload.assert_not_awaited()
        for index in (None,"not-numeric"):
            f=fixture();original=f.ports.store.prepare.side_effect
            async def prepare(i):
                v=await original(i);return {"kind":"existing","attempt":{**v["attempt"],"state":"accepted","uploadIndex":index}}
            f.ports.store.prepare.side_effect=prepare
            self.assertEqual(await run(f),REVIEW);f.ports.transport.upload.assert_not_awaited()
    def test_status_and_exact_message_correlation(self):
        for raw,expected in (({"status":"in prelucrare"},{"kind":"processing"}),({"status":"ok","downloadId":"123"},{"kind":"ready","downloadId":"123"}),({"status":"nok","downloadId":"456"},{"kind":"rejected","downloadId":"456"}),({"status":"ok"},{"kind":"unknown"})):
            self.assertEqual(interpret_anaf_status(raw),expected)
        rows=[{"createdAt":"today","requestId":"123","messageType":"FACTURA","details":"sample","id":"10"},{"createdAt":"today","requestId":"124","messageType":"FACTURA","details":"sample","id":"11"}]
        self.assertEqual(messages_for_upload(rows,"123"),[rows[0]])


    async def test_nonliteral_receipt_and_verdict_cannot_authorize(self):
        class Hostile:
            def __eq__(self,other):raise AssertionError("untrusted equality")
            def __ne__(self,other):raise AssertionError("untrusted equality")
        f=fixture()
        self.assertEqual(await validated(f.input,f.ports,AsyncMock(return_value={**GOOD,"standard":Hostile()})),{"kind":"validation_unavailable"})
        self.assertEqual(f.calls,[])
        f.ports.transport.upload.side_effect=None
        f.ports.transport.upload.return_value={"kind":Hostile(),"uploadIndex":"12345"}
        self.assertEqual(await run(f),REVIEW)
        f.ports.store.mark_accepted.assert_not_awaited()
        f.ports.store.mark_uncertain.assert_awaited_once()

    async def test_archive_readback_must_be_exact_bounded_bytes(self):
        f=fixture();f.ports.archive.get.side_effect=None
        f.ports.archive.get.return_value=bytearray(INPUT["xml"].encode())
        with self.assertRaisesRegex(ValueError,"artifact"):await run(f)
        f.ports.store.prepare.assert_not_awaited();f.ports.transport.upload.assert_not_awaited()

    async def test_lost_preparation_or_execution_ack_never_uploads(self):
        for port in ("prepare","mark_call_started"):
            f=fixture()
            getattr(f.ports.store,port).side_effect=TimeoutError()
            self.assertEqual(await run(f),REVIEW)
            f.ports.transport.upload.assert_not_awaited()
            f.ports.store.mark_accepted.assert_not_awaited()
            f.ports.store.mark_uncertain.assert_not_awaited()
            if port=="prepare":
                f.ports.store.mark_call_started.assert_not_awaited()

    async def test_committed_execution_marker_with_lost_ack_blocks_replay(self):
        f=fixture()
        original=f.ports.store.mark_call_started.side_effect
        async def lost_ack(sid):
            await original(sid)
            raise TimeoutError()
        f.ports.store.mark_call_started.side_effect=lost_ack
        self.assertEqual(await run(f),REVIEW)
        self.assertEqual(await run(f),{"kind":"already_recorded","state":"call_started"})
        f.ports.store.mark_call_started.assert_awaited_once()
        f.ports.transport.upload.assert_not_awaited()


    async def test_receipt_identity_survives_mutation_during_persistence(self):
        for committed in (True, False):
            with self.subTest(committed=committed):
                f=fixture()
                receipt={"kind":"accepted","uploadIndex":"12345"}
                f.ports.transport.upload.side_effect=None
                f.ports.transport.upload.return_value=receipt
                async def accept(sid,index):
                    self.assertEqual(index,"12345")
                    receipt["uploadIndex"]="99999"
                    return committed
                f.ports.store.mark_accepted.side_effect=accept
                self.assertEqual(await run(f),{"kind":"accepted" if committed else "manual_review","uploadIndex":"12345"})
                f.ports.store.mark_accepted.assert_awaited_once_with(INPUT["submissionId"],"12345")

    async def test_dynamic_receipt_mapping_rejected_without_access(self):
        class DynamicReceipt(dict):
            def get(self,*args,**kwargs):
                raise AssertionError("untrusted receipt accessor")
            def __getitem__(self,key):
                raise AssertionError("untrusted receipt accessor")
        f=fixture()
        f.ports.transport.upload.side_effect=None
        f.ports.transport.upload.return_value=DynamicReceipt(kind="accepted",uploadIndex="12345")
        self.assertEqual(await run(f),REVIEW)
        f.ports.store.mark_accepted.assert_not_awaited()
        f.ports.store.mark_uncertain.assert_awaited_once_with(INPUT["submissionId"],"unverified_provider_response")
