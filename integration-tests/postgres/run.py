"""Unexecuted PostgreSQL 18 acceptance runner, synthetic data and fake providers only."""
from __future__ import annotations
import asyncio
from datetime import datetime,timedelta,timezone
import hashlib
import os
import sys
from psycopg.errors import UniqueViolation
from pathlib import Path
from types import SimpleNamespace
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from ing_anaf_sdk import (
    IngPaymentInitiation as Payment,ANAFSubmission as Fiscal,
    ANAFOAuthRotation as Rotation,IngRenewalPeriod as Renewal,
    IngRefundLifecycle as Refund,ANAFNumbering as Numbering,
    ANAFReversal as Credit,ANAFVatUBL as UBL,IngBankEvidenceArchive as Bank,
)
from fixtures import (
    guard,reset_schema,execute,query,PaymentStore,FiscalArchive,FiscalStore,
    RotationStore,RenewalStore,RefundStore,ObservedRefundStore,NumberingStore,CreditStore,BankManifestStore,
)

def now(): return datetime.now(timezone.utc)
async def yes(_): return True
async def state(_): return "payable"
def payment_input(key,create,amount=1000):
    return {"orderId":key,"liveKey":key,"provider":"synthetic","amountMinor":amount,"currency":"RON","createSession":create}
def payment_deps():
    return Payment.PaymentInitiationDependencies(store=PaymentStore(),control={"synthetic":{"replayableCreate":False,"readState":state}},is_safe_url=lambda v:v=="https://checkout.invalid/synthetic")
def fiscal_input(sid,**changes):
    return {"submissionId":sid,"issuerCui":"12345674","xml":"<Invoice xmlns='urn:oasis:names:specification:ubl:schema:xsd:Invoice-2'><ID>SYNTHETIC</ID></Invoice>","standard":"UBL","b2c":False,**changes}
def fiscal_ports(upload,store=None):
    return Fiscal.FiscalSubmissionPorts(store=store or FiscalStore(),archive=FiscalArchive(),transport=SimpleNamespace(upload=upload))
async def fiscal_state(sid):
    return (await query("SELECT state FROM sdk_test_fiscal_attempts WHERE submission_id=%s",(sid,)))["state"]

class Sealer:
    """Synthetic key only."""
    _key=b"\x17"*32
    def seal(self,value,version):
        iv=os.urandom(12)
        return iv+AESGCM(self._key).encrypt(iv,value.encode(),str(version).encode())
    def open(self,value,version):
        return AESGCM(self._key).decrypt(value[:12],value[12:],str(version).encode()).decode("utf-8")

async def seed_rotation(scope):
    await execute("INSERT INTO sdk_test_oauth_rotation(scope_id,version,ciphertext) VALUES(%s,1,%s)",(scope,Sealer().seal("fixture-refresh",1)))

async def payment_concurrent():
    calls=0
    async def create(_):
        nonlocal calls
        calls+=1
        await asyncio.sleep(.04)
        return {"id":"provider-1","url":"https://checkout.invalid/synthetic"}
    a,b=await asyncio.gather(*(Payment.initiate_payment_session(payment_deps(),payment_input("checkout-one",create)) for _ in range(2)))
    assert calls==1
    assert {a["kind"],b["kind"]}<={"session","initiation_in_progress"}
    assert "session" in (a["kind"],b["kind"])

async def payment_timeout():
    calls=0
    async def create(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    first=await Payment.initiate_payment_session(payment_deps(),payment_input("checkout-timeout",create))
    second=await Payment.initiate_payment_session(payment_deps(),payment_input("checkout-timeout",create))
    assert first["kind"]=="manual_review" and second["kind"]=="payment_in_progress" and calls==1
    assert (await query("SELECT status FROM sdk_test_payment_sessions WHERE live_key=%s",("checkout-timeout",)))["status"]=="manual_review"

async def payment_economics():
    calls=0
    async def create(_):
        nonlocal calls
        calls+=1
        return {"id":"provider-e","url":"https://checkout.invalid/synthetic"}
    assert (await Payment.initiate_payment_session(payment_deps(),payment_input("checkout-econ",create)))["kind"]=="session"
    assert (await Payment.initiate_payment_session(payment_deps(),payment_input("checkout-econ",create,1001)))["kind"]=="manual_review"
    assert calls==1

async def fiscal_concurrent():
    calls=0
    async def upload(_):
        nonlocal calls
        calls+=1
        assert await fiscal_state("fiscal-one")=="call_started"
        await asyncio.sleep(.04)
        return {"kind":"accepted","uploadIndex":"123"}
    results=await asyncio.gather(*(Fiscal.submit_fiscal_document(fiscal_input("fiscal-one"),fiscal_ports(upload)) for _ in range(2)))
    assert calls==1 and {r["kind"] for r in results}=={"accepted","already_recorded"}
    assert await fiscal_state("fiscal-one")=="accepted"

async def fiscal_timeout():
    calls=0
    async def upload(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    a=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-timeout"),fiscal_ports(upload))
    b=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-timeout"),fiscal_ports(upload))
    assert a["kind"]=="manual_review" and b=={"kind":"already_recorded","state":"uncertain"} and calls==1

async def fiscal_lost_receipt():
    calls=0
    class Lost(FiscalStore):
        async def mark_accepted(self,sid,index):
            raise ConnectionError("synthetic lost receipt commit")
    async def upload(_):
        nonlocal calls
        calls+=1
        return {"kind":"accepted","uploadIndex":"124"}
    a=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-lost"),fiscal_ports(upload,Lost()))
    b=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-lost"),fiscal_ports(upload))
    assert a=={"kind":"manual_review","uploadIndex":"124"} and b["kind"]=="already_recorded" and calls==1

async def fiscal_rollback():
    calls=0
    async def upload(_):
        nonlocal calls
        calls+=1
        return {"kind":"accepted","uploadIndex":"125"}
    await execute("INSERT INTO sdk_test_fiscal_audit(submission_id,event_type) VALUES(%s,'call_started')",("fiscal-rollback",))
    # Observe the real database exception at the port boundary, then allow
    # the SDK's intentional fail-closed exception handling to return review.
    class ObservedStore(FiscalStore):
        def __init__(self):
            self.failures=[]
        async def mark_call_started(self,sid):
            try:
                return await super().mark_call_started(sid)
            except UniqueViolation as exc:
                self.failures.append((exc.sqlstate,exc.diag.table_name))
                raise
    store=ObservedStore()
    result=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-rollback"),fiscal_ports(upload,store))
    assert store.failures==[("23505","sdk_test_fiscal_audit")]
    assert result=={"kind":"manual_review"}
    assert await fiscal_state("fiscal-rollback")=="prepared" and calls==0
    assert (await query("SELECT count(*) AS n FROM sdk_test_fiscal_audit WHERE submission_id=%s AND event_type='call_started'",("fiscal-rollback",)))["n"]==1
    replay=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-rollback"),fiscal_ports(upload,store))
    assert replay=={"kind":"already_recorded","state":"prepared"}
    assert calls==0 and store.failures==[("23505","sdk_test_fiscal_audit")]

async def fiscal_route():
    calls=0
    async def upload(_):
        nonlocal calls
        calls+=1
        return {"kind":"accepted","uploadIndex":"126"}
    assert (await Fiscal.submit_fiscal_document(fiscal_input("fiscal-route"),fiscal_ports(upload)))["kind"]=="accepted"
    assert (await Fiscal.submit_fiscal_document(fiscal_input("fiscal-route",b2c=True),fiscal_ports(upload)))["kind"]=="manual_review"
    assert calls==1

async def fiscal_process_crash():
    proc=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).resolve()),"--simulate-fiscal-crash")
    try:
        assert await asyncio.wait_for(proc.wait(),30)==93
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    async def forbidden(_): raise AssertionError("Second POST not authorized")
    result=await Fiscal.submit_fiscal_document(fiscal_input("fiscal-crash"),fiscal_ports(forbidden))
    assert result=={"kind":"already_recorded","state":"call_started"}
    assert (await query("SELECT count(*) AS n FROM sdk_test_fiscal_audit WHERE submission_id=%s AND event_type='synthetic_provider_received'",("fiscal-crash",)))["n"]==1

async def oauth_concurrent():
    await seed_rotation("rotation-one")
    calls=0
    async def exchange(_):
        nonlocal calls
        calls+=1
        await asyncio.sleep(.08)
        return {"accessToken":"fixture-access","refreshToken":"fixture-next","expiresAt":now()+timedelta(hours=1)}
    # A barrier ensures both workers read the same initial version before claiming.
    ready=asyncio.Event()
    reads=0
    class SharedVersion(RotationStore):
        async def current(self):
            nonlocal reads
            row=await super().current()
            reads+=1
            if reads==2: ready.set()
            await asyncio.wait_for(ready.wait(),5)
            return row
    results=await asyncio.gather(*(Rotation.rotate_refresh_token(store=SharedVersion("rotation-one"),sealer=Sealer(),exchange=exchange,holder=h) for h in ("worker-a","worker-b")))
    assert calls==1 and sorted(r["kind"] for r in results)==["busy","rotated"]
    assert (await RotationStore("rotation-one").current())["version"]==2

async def oauth_uncertain():
    await seed_rotation("rotation-unknown")
    store=RotationStore("rotation-unknown")
    calls=0
    async def exchange(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    assert (await Rotation.rotate_refresh_token(store=store,sealer=Sealer(),exchange=exchange,holder="worker-a"))["kind"]=="reauthorization_required"
    await execute("UPDATE sdk_test_oauth_rotation SET lease_until=clock_timestamp()-interval '1 second' WHERE scope_id=%s",("rotation-unknown",))
    assert (await Rotation.rotate_refresh_token(store=store,sealer=Sealer(),exchange=exchange,holder="worker-b"))["kind"]=="reauthorization_required"
    assert calls==1

async def oauth_expired_fence():
    await seed_rotation("rotation-fence")
    store=RotationStore("rotation-fence")
    assert await store.acquire(1,"owner",60)=="acquired"
    data=Sealer().seal("fixture-next",2)
    assert not await store.persist({"expectedVersion":1,"holder":"foreign","ciphertext":data})
    await execute("UPDATE sdk_test_oauth_rotation SET lease_until=clock_timestamp()-interval '1 second' WHERE scope_id=%s",("rotation-fence",))
    assert not await store.persist({"expectedVersion":1,"holder":"owner","ciphertext":data})
    assert (await store.current())["version"]==1

async def oauth_verified_refusal():
    await seed_rotation("rotation-refusal")
    store=RotationStore("rotation-refusal")
    async def reject(_): raise Rotation.VerifiedRefreshRejection()
    assert (await Rotation.rotate_refresh_token(store=store,sealer=Sealer(),exchange=reject,holder="worker-a"))["kind"]=="verified_rejection"
    assert await store.acquire(1,"worker-b",60)=="acquired"
    await seed_rotation("rotation-uncommitted")
    class Uncommitted(RotationStore):
        async def persist(self,input): return False
    async def success(_): return {"accessToken":"fixture-access","refreshToken":"fixture-next","expiresAt":now()+timedelta(hours=1)}
    uncommitted=Uncommitted("rotation-uncommitted")
    assert (await Rotation.rotate_refresh_token(store=uncommitted,sealer=Sealer(),exchange=success,holder="worker-a"))["kind"]=="reauthorization_required"
    assert await uncommitted.acquire(1,"worker-b",60)=="busy"

async def renewal_concurrent():
    await execute("INSERT INTO sdk_test_subscriptions(account_scope,subscription_id,consent_version,amount_minor,currency) VALUES('acct','sub','v1',1000,'RON')")
    req={"accountScope":"acct","subscriptionId":"sub","periodStart":"2026-01-01","periodEnd":"2026-02-01","amountMinor":1000,"currency":"RON","consentVersion":"v1"}
    results=await asyncio.gather(*(Renewal.reserve_recurring_period(RenewalStore(),req) for _ in range(2)))
    assert {r["kind"] for r in results}=={"claimed","existing"}
    assert results[0]["reservationId"]==results[1]["reservationId"]

async def refund_concurrent():
    await execute("INSERT INTO sdk_test_captured_payments VALUES('paid-one',1000,'RON')")
    calls=0
    async def refund(_):
        nonlocal calls
        calls+=1
        return {"confirmedReference":"confirmed"}
    def req(rid): return {"refundId":rid,"providerOrderId":"paid-one","amountMinor":700,"currency":"RON","reason":"synthetic refund"}
    store=ObservedRefundStore()
    ids=("refund-a","refund-b")
    results=await asyncio.gather(*(Refund.execute_authorized_refund(req(rid),authorize=yes,store=store,transport=SimpleNamespace(refund=refund)) for rid in ids))
    assert calls==1 and results.count({"kind":"manual_review"})==1 and results.count({"kind":"succeeded"})==1
    denied=ids[results.index({"kind":"manual_review"})]
    assert store.capacity_denials==[denied]
    assert await query("SELECT refund_id FROM sdk_test_refunds WHERE refund_id=%s",(denied,)) is None
    assert await query("SELECT count(*) AS n,sum(amount_minor) AS total FROM sdk_test_refunds WHERE provider_order_id='paid-one' AND state='succeeded'")=={"n":1,"total":700}

async def refund_unknown():
    await execute("INSERT INTO sdk_test_captured_payments VALUES('paid-unknown',1000,'RON')")
    req={"refundId":"refund-unknown","providerOrderId":"paid-unknown","amountMinor":800,"currency":"RON","reason":"synthetic refund"}
    calls=0
    async def refund(_):
        nonlocal calls
        calls+=1
        raise TimeoutError()
    store=ObservedRefundStore()
    async def dispatch(request): return await Refund.execute_authorized_refund(request,authorize=yes,store=store,transport=SimpleNamespace(refund=refund))
    assert (await dispatch(req))["kind"]=="manual_review"
    assert (await dispatch(req))["kind"]=="already_recorded"
    assert await dispatch({**req,"refundId":"refund-other","amountMinor":300})=={"kind":"manual_review"}
    assert store.capacity_denials==["refund-other"]
    assert calls==1
    assert await query("SELECT refund_id FROM sdk_test_refunds WHERE refund_id='refund-other'") is None
    assert await query("SELECT count(*) AS n,sum(amount_minor) AS total FROM sdk_test_refunds WHERE provider_order_id='paid-unknown' AND state='manual_review'")=={"n":1,"total":800}

async def numbering_concurrent():
    a=await asyncio.gather(*(Numbering.allocate_fiscal_number(NumberingStore("issuer-one"),"INV",2026) for _ in range(20)))
    assert len(set(a))==20 and set(a)=={f"INV-2026-{i:06d}" for i in range(1,21)}
    assert await Numbering.allocate_fiscal_number(NumberingStore("issuer-two"),"INV",2026)=="INV-2026-000001"
    assert await Numbering.allocate_fiscal_number(NumberingStore("issuer-one"),"INV",2027)=="INV-2027-000001"
    assert await Numbering.allocate_fiscal_number(NumberingStore("issuer-one"),"CN",2026)=="CN-2026-000001"

async def credit_concurrent():
    address={"street":"Synthetic","number":"1","city":"Synthetic","countrySubentity":"RO-IF","countryCode":"RO"}
    party={"partyType":"company","name":"Synthetic","taxId":"12345674","address":address}
    original={"invoiceNumber":"INV-1","issueDate":"2026-01-01","currency":"RON","issuer":party,"customer":party,"lines":[{"id":"1","description":"Synthetic","quantity":1,"unitCode":"EA","unitNetAmountMinor":1000,"vatRateBasisPoints":0}]}
    digest=UBL.sha256_fiscal_artifact(UBL.create_invoice_ubl(original))
    await execute("INSERT INTO sdk_test_original_credits VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",("acct","12345674","doc-credit",digest,1000,"RON","INV-1","2026-01-01"))
    req={"accountScope":"acct","originalDocumentId":"doc-credit","originalInvoice":original,"reversalIssueDate":"2026-01-02","reason":"customer_refund","partialAmountMinor":700}
    results=await asyncio.gather(*(Credit.reserve_fiscal_credit_note({**req,"creditNoteNumber":num},authorize=yes,store=CreditStore()) for num in ("CN-1","CN-2")))
    assert {r["kind"] for r in results}=={"reserved","limit_exceeded"}
    note=next(r["identity"]["creditNoteNumber"] for r in results if r["kind"]=="reserved")
    assert (await Credit.reserve_fiscal_credit_note({**req,"creditNoteNumber":note},authorize=yes,store=CreditStore()))["kind"]=="existing"

async def bank_admission():
    class Objects:
        def __init__(self): self.objects={}
        async def put_if_absent(self,oid,value):
            if oid in self.objects: return "existing"
            self.objects[oid]=value
            return "created"
        async def get(self,oid): return self.objects.get(oid)
    objects=Objects()
    archive=Bank.create_bank_evidence_archive(key_id="fixture",encryption_key=b"\x01"*32,index_key=b"\x02"*32,store=objects)
    store=BankManifestStore()
    data=b"synthetic,statement\n"
    c={"commandId":"command","accountScope":"account","actorSubject":"operator","source":{"kind":"bank_statement","format":"csv"},"sha256":hashlib.sha256(data).hexdigest(),"byteLength":len(data)}
    async def admit(candidate,manifest=store): return await Bank.admit_bank_evidence(candidate,data,authorize=yes,archive=archive,manifest=manifest)
    results=await asyncio.gather(admit(c),admit(c))
    assert results[0]==results[1] and results[0]["kind"]=="quarantined_unverified"
    assert (await admit({**c,"commandId":"duplicate"}))["kind"]=="conflict"
    class Lost:
        async def register(self,candidate):
            await store.register(candidate)
            raise ConnectionError()
    other={**c,"accountScope":"other"}
    assert (await admit(other,Lost()))["kind"]=="outcome_unknown"
    assert (await admit(other))["kind"]=="quarantined_unverified"
    assert (await query("SELECT count(*) AS n FROM sdk_test_bank_manifests"))["n"]==2 and len(objects.objects)==3

SCENARIOS=[
    payment_concurrent,payment_timeout,payment_economics,fiscal_concurrent,fiscal_timeout,
    fiscal_lost_receipt,fiscal_rollback,fiscal_route,fiscal_process_crash,oauth_concurrent,
    oauth_uncertain,oauth_expired_fence,oauth_verified_refusal,renewal_concurrent,
    refund_concurrent,refund_unknown,numbering_concurrent,credit_concurrent,bank_admission,
]

from scenarios import SCENARIOS as REMAINING,crash_hook
SCENARIOS.extend(REMAINING)

async def main():
    if not __debug__: raise RuntimeError("Assertions must be enabled")
    guard()
    if sys.argv[1:]==["--simulate-fiscal-crash"]:
        async def crash(_):
            await execute("INSERT INTO sdk_test_fiscal_audit(submission_id,event_type) VALUES(%s,'synthetic_provider_received')",("fiscal-crash",))
            os._exit(93)
        await Fiscal.submit_fiscal_document(fiscal_input("fiscal-crash"),fiscal_ports(crash))
        raise AssertionError("Crash hook not reached")
    if len(sys.argv)==2 and sys.argv[1] in ("--simulate-oauth-crash","--simulate-refund-crash","--simulate-recurring-crash"):
        await crash_hook(sys.argv[1])
        return
    if sys.argv[1:]: raise RuntimeError("Unsupported runner arguments")
    if len(SCENARIOS)!=35 or len({s.__name__ for s in SCENARIOS})!=35:
        raise RuntimeError("Unexpected PostgreSQL scenario inventory")
    await reset_schema()
    for scenario in SCENARIOS:
        await scenario()
        print("PASS",scenario.__name__,flush=True)
    print(f"PostgreSQL fixture acceptance: {len(SCENARIOS)} scenarios")

if __name__=="__main__":
    asyncio.run(main())
