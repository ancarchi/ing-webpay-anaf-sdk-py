"""Remaining canonical acceptance scenario families. Synthetic providers exclusively."""
from __future__ import annotations
import asyncio,hashlib,io,json,os,sys,zipfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit
from psycopg.types.json import Jsonb
from psycopg.errors import CheckViolation
from ing_anaf_sdk import (
    ANAFSubmissionWorker as Worker,IngRecurringCharges as Recurring,
    ANAFLateResponse as Late,ANAFRetryApproval as Retry,ANAFManualReconciliation as Manual,
    IngRefundSettlement as Settlement,IngCombinedEvidence as Capture,
    IngWebPay,PaymentSafety,ANAFVatUBL as UBL,ANAFEfactura as Anaf,
    ANAFValidation as Validation,ANAFOfficialEvidence as Official,ANAFSubmission as Fiscal,
    IngPaymentInitiation as Payment,ANAFOAuthRotation as Rotation,IngRefundLifecycle as Refund,
)
from ing_anaf_sdk.http_transport import HttpResponse
from fixtures import execute,query,FiscalStore,FiscalArchive,PaymentStore,RotationStore,RefundStore,ObservedRefundStore
from fixture_workflows import FiscalJobStore,RecurringStore,AUDIT,append_audited_operation,read_audit,CaptureStore,SettlementStore,LateStore,ManualStore

def now(): return datetime.now(timezone.utc)
async def yes(_): return True
async def forbidden(_): raise AssertionError("Duplicate provider write")
async def seed_charge(id,active=True):
    await execute("INSERT INTO sdk_test_recurring_charges(charge_id,consent_active) VALUES(%s,%s)",(id,active))
async def charge_state(id):
    return (await query("SELECT * FROM sdk_test_recurring_charges WHERE charge_id=%s",(id,)))["state"]
def matching(id):
    return {"orderStatus":2,"orderNumber":id,"amountMinor":1200,"depositAmountMinor":1200,"currency":"RON","bindingId":"fixture-binding","recurrenceId":"fixture-recurrence"}
async def charge_worker(id,holder,create=forbidden,read=forbidden):
    return await Recurring.process_recurring_charge_batch(store=RecurringStore(id),transport=SimpleNamespace(create_charge=create,get_status=read),now=now(),holder=holder)
def refund_req(id,order):
    return {"refundId":id,"providerOrderId":order,"amountMinor":700,"currency":"RON","reason":"synthetic"}
async def child(mode):
    p=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).with_name("run.py")),mode)
    try: assert await asyncio.wait_for(p.wait(),30)==93
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()

async def worker_overlap():
    sid="worker-invoice"
    data=b"synthetic"
    await FiscalArchive().put("fixture/worker",data)
    await FiscalStore().prepare({"submissionId":sid,"issuerCui":"12345674","xmlSha256":hashlib.sha256(data).hexdigest(),"artifactKey":"fixture/worker","state":"prepared","standard":"UBL","b2c":False})
    await execute("INSERT INTO sdk_test_fiscal_jobs(job_id,submission_id,issuer_cui) VALUES('job-worker',%s,'12345674')",(sid,))
    calls=0
    async def handle(job,claim):
        nonlocal calls
        calls+=1
        await asyncio.sleep(.04)
        assert await execute("UPDATE sdk_test_fiscal_jobs SET state='processed' WHERE job_id=%s AND claim_id=%s AND state='prepared' AND lease_until>clock_timestamp()",(job["jobId"],claim))==1
        return "accepted"
    results=await asyncio.gather(*(Worker.run_fiscal_submission_batch(enabled=True,store=FiscalJobStore(),handler=SimpleNamespace(process=handle),now=now(),worker_id=h,batch_size=1) for h in ("worker-a","worker-b")))
    assert calls==1 and sum(r["claimed"] for r in results)==1 and sum(r["processed"] for r in results)==1

async def oauth_process_crash():
    from run import seed_rotation,Sealer
    await seed_rotation("rotation-crash")
    await child("--simulate-oauth-crash")
    await execute("UPDATE sdk_test_oauth_rotation SET lease_until=clock_timestamp()-interval '1 second' WHERE scope_id='rotation-crash'")
    assert (await Rotation.rotate_refresh_token(store=RotationStore("rotation-crash"),sealer=Sealer(),exchange=forbidden,holder="next"))["kind"]=="reauthorization_required"
    r=await query("SELECT version,simulated_calls FROM sdk_test_oauth_rotation WHERE scope_id='rotation-crash'")
    assert r=={"version":1,"simulated_calls":1}

async def refund_process_crash():
    await execute("INSERT INTO sdk_test_captured_payments VALUES('refund-crash-bank',1000,'RON')")
    await child("--simulate-refund-crash")
    req=refund_req("refund-crash","refund-crash-bank")
    store=ObservedRefundStore()
    calls=0
    async def duplicate(_):
        nonlocal calls
        calls+=1
        raise AssertionError("Duplicate provider write")
    async def dispatch(i): return await Refund.execute_authorized_refund(i,authorize=yes,store=store,transport=SimpleNamespace(refund=duplicate))
    assert (await dispatch(req))["kind"]=="already_recorded"
    assert await dispatch({**req,"refundId":"refund-crash-over","amountMinor":301})=={"kind":"manual_review"}
    assert store.capacity_denials==["refund-crash-over"] and calls==0
    assert await query("SELECT refund_id FROM sdk_test_refunds WHERE refund_id='refund-crash-over'") is None
    assert await query("SELECT state,simulated_calls,amount_minor FROM sdk_test_refunds WHERE refund_id='refund-crash'")=={"state":"executing","simulated_calls":1,"amount_minor":700}

async def recurring_concurrent():
    id="charge-concurrent"
    await seed_charge(id)
    started=asyncio.Event();release=asyncio.Event();calls=0
    async def create(_):
        nonlocal calls
        calls+=1;started.set()
        await release.wait()
        return {"orderId":"fixture-order"}
    first=asyncio.create_task(charge_worker(id,"first",create))
    try:
        await asyncio.wait_for(started.wait(),5)
        others=await asyncio.gather(*(charge_worker(id,"other-"+str(i),create) for i in range(5)))
        assert sum(r["claimed"] for r in others)==0
    finally: release.set()
    assert (await first)["reviewRequired"]==0 and calls==1
    async def read(_): return matching(id)
    assert (await charge_worker(id,"status",create,read))["reviewRequired"]==0
    assert await charge_state(id)=="settled" and calls==1

async def recurring_revocation():
    id="charge-revoked"
    await seed_charge(id)
    class Revoked(RecurringStore):
        async def may_charge(self,*args):
            await execute("UPDATE sdk_test_recurring_charges SET consent_active=false WHERE charge_id=%s",(id,))
            return await super().may_charge(*args)
    calls=0
    async def create(_):
        nonlocal calls
        calls+=1
        raise AssertionError("Revoked consent")
    r=await Recurring.process_recurring_charge_batch(store=Revoked(id),transport=SimpleNamespace(create_charge=create,get_status=forbidden),now=now(),holder="revoked-worker")
    assert r["reviewRequired"]==1 and calls==0 and await charge_state(id)=="manual_review"

async def recurring_process_crash():
    id="charge-crash"
    await seed_charge(id)
    await child("--simulate-recurring-crash")
    await execute("UPDATE sdk_test_recurring_charges SET lease_until=clock_timestamp()-interval '1 second' WHERE charge_id=%s",(id,))
    assert (await charge_worker(id,"next"))["claimed"]==0
    r=await query("SELECT state,simulated_calls FROM sdk_test_recurring_charges WHERE charge_id=%s",(id,))
    assert r=={"state":"call_started","simulated_calls":1}

async def recurring_stale_status():
    id="charge-stale"
    await seed_charge(id)
    async def create(_): return {"orderId":"fixture-order"}
    await charge_worker(id,"create",create)
    started=asyncio.Event();release=asyncio.Event()
    async def slow(_):
        started.set()
        await release.wait()
        return matching(id)
    first=asyncio.create_task(charge_worker(id,"old",read=slow))
    try:
        await asyncio.wait_for(started.wait(),5)
        await execute("UPDATE sdk_test_recurring_charges SET lease_until=clock_timestamp()-interval '1 second' WHERE charge_id=%s",(id,))
        async def successor(_): return matching(id)
        assert (await charge_worker(id,"new",read=successor))["reviewRequired"]==0
    finally: release.set()
    await first
    assert await charge_state(id)=="settled"
    assert not await RecurringStore(id).record_paid(id,"fixture-order","old")
    await RecurringStore(id).require_manual_review(id,"late","old")
    assert await charge_state(id)=="settled"

async def audit_concurrent():
    await execute("INSERT INTO sdk_test_audit_head VALUES(1,0,%s)",("0"*64,))
    signed=await asyncio.gather(*(append_audited_operation("audit-"+str(i),100+i) for i in range(6)))
    checkpoint={"sequence":6,"digest":next(s["digest"] for s in signed if s["event"]["sequence"]==6)}
    rows=await read_audit()
    assert AUDIT.verify_complete_chain(rows,checkpoint)
    assert not AUDIT.verify_complete_chain(rows[:-1],checkpoint)
    altered=[{**rows[0],"event":{**rows[0]["event"],"details":{"amount":999}}},*rows[1:]]
    assert not AUDIT.verify_complete_chain(altered,checkpoint)
    assert (await query("SELECT count(*) AS n FROM sdk_test_audited_operations"))["n"]==6

async def audit_rollback():
    before=await query("SELECT sequence,digest FROM sdk_test_audit_head WHERE id=1")
    try: await append_audited_operation("audit-invalid",1,fail=True)
    except CheckViolation as exc:
        assert exc.diag.table_name=="sdk_test_signed_audit"
    else: raise AssertionError("Audit CHECK expected")
    assert await query("SELECT sequence,digest FROM sdk_test_audit_head WHERE id=1")==before
    assert (await query("SELECT count(*) AS n FROM sdk_test_audited_operations WHERE operation_id='audit-invalid'"))["n"]==0

async def late_race():
    store=LateStore("late-race");await store.seed()
    async def consume(): return await Retry.consume_fiscal_retry(store,decision_id="decision-late-race",operator_id="fixture-operator",read_archive=store.read_archive)
    late,retry=await asyncio.gather(Late.reconcile_fiscal_late_response(attempt_id=store.attempt,transport=store,store=store),consume(),return_exceptions=True)
    row=await store.read_attempt(store.attempt)
    if row["state"]=="reconciled":
        assert isinstance(retry,Retry.FiscalReviewRequired) and late["kind"]=="reconciled"
    else:
        assert row["state"]=="retry_authorized_with_risk" and not isinstance(retry,Exception) and late["kind"]!="reconciled"
    assert (await query("SELECT count(*) AS n FROM sdk_test_late_events WHERE attempt_id=%s AND event_type IN ('reconciled','retry_consumed')",(store.attempt,)))["n"]==1
    try: await consume()
    except Retry.FiscalReviewRequired: pass
    else: raise AssertionError("Retry must be single-use")

async def late_after_retry():
    store=LateStore("late-after");await store.seed()
    await Retry.consume_fiscal_retry(store,decision_id="decision-late-after",operator_id="fixture-operator",read_archive=store.read_archive)
    assert (await Late.reconcile_fiscal_late_response(attempt_id=store.attempt,transport=store,store=store))["kind"]=="duplicate_risk_incident"
    assert (await store.read_attempt(store.attempt))["state"]=="retry_authorized_with_risk"
    assert (await query("SELECT count(*) AS n FROM sdk_test_late_events WHERE attempt_id=%s AND event_type='late_after_retry'",(store.attempt,)))["n"]==1

def settlement_req(id):
    return {**refund_req(id,"bank-"+id),"accountScope":"fixture-account","environment":"uat"}
def settlement_evidence(req,ref="provider-reference"):
    return {**{k:v for k,v in req.items() if k!="reason"},"status":"settled","providerReference":ref,"settlementReference":"settlement-"+req["refundId"],"settledAt":"2026-11-24T10:00:00.000Z"}

async def refund_settlement():
    req=settlement_req("settled-refund")
    store=SettlementStore();calls=0
    async def submit(_):
        nonlocal calls
        calls+=1
        return {"status":"accepted","providerReference":"provider-reference"}
    results=await asyncio.gather(*(Settlement.dispatch_refund(req,authorize=yes,store=store,transport=SimpleNamespace(submit=submit)) for _ in range(4)))
    assert results.count("accepted")==1 and calls==1
    assert (await query("SELECT state FROM sdk_test_refund_settlement WHERE id=%s",(req["refundId"],)))["state"]=="accepted"
    scope={k:req[k] for k in ("refundId","accountScope")}
    async def lookup(_): return settlement_evidence(req)
    async def wrong(_): return {**settlement_evidence(req),"amountMinor":699}
    assert await Settlement.reconcile_refund_settlement(scope,authorize=yes,store=store,source=SimpleNamespace(lookup=wrong))=="manual_review"
    results=await asyncio.gather(*(Settlement.reconcile_refund_settlement(scope,authorize=yes,store=store,source=SimpleNamespace(lookup=lookup)) for _ in range(4)))
    assert results.count("settled")==1 and calls==1
    assert (await query("SELECT count(*) AS n FROM sdk_test_refund_settlement_audit WHERE id=%s",(req["refundId"],)))["n"]==1

async def refund_unknown_settlement():
    req=settlement_req("lost-refund");store=SettlementStore();calls=0
    async def submit(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    assert await Settlement.dispatch_refund(req,authorize=yes,store=store,transport=SimpleNamespace(submit=submit))=="manual_review"
    assert await Settlement.dispatch_refund(req,authorize=yes,store=store,transport=SimpleNamespace(submit=submit))=="existing"
    scope={k:req[k] for k in ("refundId","accountScope")}
    original=await store.read_unknown_dispatch(*scope.values())
    e={**settlement_evidence(req),"dispatchAttemptId":original["dispatchAttemptId"],"sourceVersion":"fixture-v1"}
    async def wrong(_): return {**e,"dispatchAttemptId":"wrong"}
    async def lookup(_): return dict(e)
    assert await Settlement.reconcile_unknown_refund_settlement(scope,authorize=yes,store=store,source=SimpleNamespace(lookup=wrong))=="manual_review"
    results=await asyncio.gather(*(Settlement.reconcile_unknown_refund_settlement(scope,authorize=yes,store=store,source=SimpleNamespace(lookup=lookup)) for _ in range(4)))
    assert results.count("settled")==1 and calls==1
    assert (await query("SELECT count(*) AS n FROM sdk_test_refund_settlement_audit WHERE id=%s",(req["refundId"],)))["n"]==1

async def manual_reconciliation():
    clock=now()
    facts={"documentId":"INV-MANUAL","issuerCui":"12345674","buyerTaxId":"12345674","issueDate":"2026-11-24","grossMinor":1210,"currency":"RON"}
    store=ManualStore(facts,clock)
    await execute("INSERT INTO sdk_test_manual_reconciliation(id,xml_hash,evidence_hash) VALUES('manual-attempt',%s,%s)",("a"*64,"b"*64))
    d=await Manual.request_manual_reconciliation(store,attempt_id="manual-attempt",operator_id="requester",upload_index="123",observed_facts=facts,justification="Synthetic reviewed evidence")
    try: await Manual.approve_manual_reconciliation(store,id=d["id"],approver_id="requester",now=clock)
    except ValueError: pass
    else: raise AssertionError("Self approval prohibited")
    results=await asyncio.gather(*(Manual.approve_manual_reconciliation(store,id=d["id"],approver_id=h,now=clock) for h in ("approver-a","approver-b")),return_exceptions=True)
    assert sum(r is True for r in results)==1
    assert await query("SELECT state,invoice_state FROM sdk_test_manual_reconciliation WHERE id='manual-attempt'")=={"state":"reconciled","invoice_state":"in_progress"}
    assert (await query("SELECT count(*) AS n FROM sdk_test_manual_audit WHERE id='manual-attempt'"))["n"]==1

async def capture_recovery():
    i={"accountScope":"capture-account","externalOrderId":"capture-order","orderNumber":"CAPTURE-1","amountMinor":1500,"currency":"RON"}
    await execute("INSERT INTO sdk_test_capture_orders(id,identity) VALUES(%s,%s)",(i["externalOrderId"],Jsonb(i)))
    calls=0;paid=False
    async def status(_): return {"orderStatus":2 if paid else 1,"orderNumber":i["orderNumber"],"amountMinor":1500,"depositAmountMinor":1500 if paid else 0,"currency":"RON"}
    async def capture(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    ports=Capture.CapturePorts(authorize=yes,store=CaptureStore(),transport=SimpleNamespace(status=status,capture=capture))
    results=await asyncio.gather(*(Capture.ensure_authorized_capture(i,ports) for _ in range(4)))
    assert all(r["kind"]=="manual_review" for r in results) and calls==1
    paid=True
    assert (await Capture.ensure_authorized_capture(i,ports))["kind"]=="verified" and calls==1
    assert (await query("SELECT count(*) AS n FROM sdk_test_capture_audit WHERE id='capture-order'"))["n"]==1

async def end_to_end():
    order="E2E-ORDER";external="e2e-bank-order";amount=1210;deposited=1209
    url="https://securepay-uat.ing.ro/mpi_uat/merchants/synthetic/payment_ro.html?mdOrder="+external
    registrations=status_reads=uploads=validations=0
    valid=False
    def j(v): return HttpResponse(200,json.dumps(v).encode())
    class BankHttp:
        async def request(self,**i):
            nonlocal registrations,status_reads
            assert urlsplit(i["url"]).hostname=="securepay-uat.ing.ro"
            fields=parse_qs(i["body"].decode())
            if i["url"].endswith("/register.do"):
                assert fields["orderNumber"]==[order] and fields["amount"]==[str(amount)]
                registrations+=1
                return j({"errorCode":"0","orderId":external,"formUrl":url})
            assert i["url"].endswith("/getOrderStatus.do") and fields["orderId"]==[external]
            status_reads+=1
            return j({"ErrorCode":"0","OrderStatus":2,"OrderNumber":order,"Amount":amount,"depositAmount":deposited,"currency":"946"})
    bank=IngWebPay.IngWebPayClient(IngWebPay.IngConfig("synthetic","synthetic",merchant_supplies_order_number=True),BankHttp())
    async def create(_):
        r=await bank.initiate(order_number=order,amount_minor=amount,currency="RON",description="Synthetic service",return_url="https://merchant.example.test/return")
        return {"id":r["orderId"],"url":r["formUrl"]}
    session=await Payment.initiate_payment_session(Payment.PaymentInitiationDependencies(PaymentStore(),{},lambda u:u==url),{"orderId":order,"liveKey":order,"provider":"ing_webpay","amountMinor":amount,"currency":"RON","createSession":create})
    assert session["kind"]=="session" and registrations==1
    binding={"bindingId":"e2e-binding","intentId":order,"provider":"ing_webpay","environment":"uat","accountScope":"fixture-account","externalOrderId":external,"providerOrderNumber":order,"amountMinor":amount,"currency":"RON"}
    async def load(_): return {"status":"found","binding":dict(binding)}
    async def credentials(): return {"userName":"synthetic","password":"synthetic"}
    async def record(e):
        if any(e[k]!=binding[k] for k in binding): return {"status":"outcome_unknown"}
        changed=await execute("""INSERT INTO sdk_test_e2e_paid(order_id,evidence) SELECT order_id,%s FROM sdk_test_payment_sessions
          WHERE order_id=%s AND provider_order_id=%s AND amount_minor=%s AND currency='RON' ON CONFLICT DO NOTHING""",(Jsonb(e),order,external,amount))
        return {"status":"recorded" if changed==1 else "outcome_unknown"}
    transport=PaymentSafety.BasicTransport.create_ing_webpay_status_transport(PaymentSafety.BasicTransport.TransportOptions(environment="uat",account_scope=binding["accountScope"],credentials=credentials,transport=BankHttp()))
    verifier=PaymentSafety.PaymentVerifier.create_provider_payment_verifier(PaymentSafety.PaymentVerifier.PaymentVerificationDependencies(SimpleNamespace(read=load),transport,PaymentSafety.BasicStatus.create_ing_webpay_status_matcher(),SimpleNamespace(record=record)))
    assert (await verifier.verify(binding["bindingId"]))["status"]=="review_required"
    assert await query("SELECT evidence FROM sdk_test_e2e_paid WHERE order_id=%s",(order,)) is None
    deposited=amount
    assert (await verifier.verify(binding["bindingId"]))["status"]=="verified" and status_reads==2
    paid=(await query("SELECT evidence FROM sdk_test_e2e_paid WHERE order_id=%s",(order,)))["evidence"]
    party={"partyType":"company","name":"Synthetic issuer","taxId":"12345674","address":{"street":"Example","number":"1","city":"Cluj","countrySubentity":"RO-CJ","countryCode":"RO"}}
    invoice={"invoiceNumber":"INV-E2E","issueDate":"2026-11-24","currency":"RON","issuer":party,"customer":{**party,"name":"Synthetic buyer"},"lines":[{"id":"1","description":"Synthetic service","quantity":1,"unitCode":"C62","unitNetAmountMinor":1000,"vatRateBasisPoints":2100}]}
    assert UBL.calculate_fiscal_totals(invoice)["grossAmountMinor"]==paid["depositedAmountMinor"]
    xml=UBL.create_invoice_ubl(invoice)
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z: z.writestr("invoice.xml",xml)
    archive_bytes=stream.getvalue()
    idx="99001";download="99002"
    class FiscalHttp:
        async def request(self,**i):
            nonlocal uploads,validations
            u=urlsplit(i["url"])
            if u.path.endswith("/validare/FACT1"):
                assert i["body"]==xml.encode()
                validations+=1
                return j({"stare":"ok" if valid else "nok","Messages":[]})
            assert u.hostname=="webserviceapl.anaf.ro" and i["headers"]["authorization"]=="Bearer synthetic-token"
            if u.path.endswith("/upload"):
                uploads+=1
                assert i["body"]==xml.encode()
                assert (await query("SELECT state FROM sdk_test_fiscal_attempts WHERE submission_id=%s",(invoice["invoiceNumber"],)))["state"]=="call_started"
                return HttpResponse(200,f'<header ExecutionStatus="0" index_incarcare="{idx}"/>'.encode())
            if u.path.endswith("/stareMesaj"):
                assert parse_qs(u.query)["id_incarcare"]==[idx]
                return HttpResponse(200,f'<header stare="ok" id_descarcare="{download}"/>'.encode())
            if u.path.endswith("/listaMesajeFactura"): return j({"mesaje":[{"id":download,"id_solicitare":idx,"tip":"FACTURA TRIMISA"}]})
            assert u.path.endswith("/descarcare") and parse_qs(u.query)["id"]==[download]
            return HttpResponse(200,archive_bytes)
    fiscal_http=FiscalHttp()
    anaf=Anaf.AnafClient(Anaf.AnafConfig("synthetic-token",party["taxId"]),fiscal_http)
    async def upload(i): return {"kind":"accepted",**await anaf.upload(i["xml"],i["standard"],i["b2c"])}
    async def validate(x): return await Validation.validate_anaf_xml(x,fiscal_http)
    inp={"submissionId":invoice["invoiceNumber"],"issuerCui":party["taxId"],"xml":xml,"standard":"UBL","b2c":False}
    storage=FiscalArchive()
    ports=Fiscal.FiscalSubmissionPorts(FiscalStore(),storage,SimpleNamespace(upload=upload))
    assert (await Fiscal.validate_and_submit_fiscal_document(inp,ports,validate))["kind"]=="validation_rejected" and uploads==0
    valid=True
    assert (await Fiscal.validate_and_submit_fiscal_document(inp,ports,validate))=={"kind":"accepted","uploadIndex":idx}
    assert (await Fiscal.submit_fiscal_document(inp,ports))["kind"]=="already_recorded" and uploads==1 and validations==2
    target={"issuerCui":party["taxId"],"uploadIndex":idx,"documentId":invoice["invoiceNumber"],"kind":"Invoice"}
    async def audit_record(e):
        await execute("INSERT INTO sdk_test_e2e_fiscal VALUES(%s,%s)",(e["documentId"],Jsonb(e)))
        return "recorded"
    async def audit_read(t):
        r=await query("SELECT evidence FROM sdk_test_e2e_fiscal WHERE document_id=%s",(t["documentId"],))
        return r["evidence"] if r else None
    args={"target":target,"client":anaf,"storage":storage,"audit":SimpleNamespace(record=audit_record,read=audit_read)}
    assert (await Official.verify_official_fiscal_evidence(**args))=={"kind":"hold","reason":"trusted_verifier_not_configured"}
    async def signature(b,_): return b==archive_bytes
    async def claims(b): return {k:target[k] for k in ("documentId","issuerCui","kind")} if b==archive_bytes else None
    result=await Official.verify_official_fiscal_evidence(**args,signature_verifier=SimpleNamespace(verify=signature),claims_reader=SimpleNamespace(read_claims=claims))
    assert result=={"kind":"verified","sha256":hashlib.sha256(archive_bytes).hexdigest(),"downloadId":download}

async def crash_hook(mode):
    from run import Sealer
    if mode=="--simulate-oauth-crash":
        async def exchange(_):
            await execute("UPDATE sdk_test_oauth_rotation SET simulated_calls=simulated_calls+1 WHERE scope_id='rotation-crash'")
            os._exit(93)
        await Rotation.rotate_refresh_token(store=RotationStore("rotation-crash"),sealer=Sealer(),exchange=exchange,holder="crash-worker")
    elif mode=="--simulate-refund-crash":
        async def refund(_):
            await execute("UPDATE sdk_test_refunds SET simulated_calls=simulated_calls+1 WHERE refund_id='refund-crash'")
            os._exit(93)
        await Refund.execute_authorized_refund(refund_req("refund-crash","refund-crash-bank"),authorize=yes,store=RefundStore(),transport=SimpleNamespace(refund=refund))
    elif mode=="--simulate-recurring-crash":
        async def create(_):
            await execute("UPDATE sdk_test_recurring_charges SET simulated_calls=simulated_calls+1 WHERE charge_id='charge-crash'")
            os._exit(93)
        await charge_worker("charge-crash","crash-worker",create)
    else: raise ValueError("Unknown crash hook")
    raise AssertionError("Crash hook not reached")

SCENARIOS=[worker_overlap,oauth_process_crash,refund_process_crash,recurring_concurrent,recurring_revocation,recurring_process_crash,recurring_stale_status,audit_concurrent,audit_rollback,late_race,late_after_retry,refund_settlement,refund_unknown_settlement,manual_reconciliation,capture_recovery,end_to_end]
