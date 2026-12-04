"""Additional disposable PostgreSQL acceptance fixtures, not production adapters."""
from __future__ import annotations
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from psycopg.types.json import Jsonb
from fixtures import connection,one,execute,query
from ing_anaf_sdk import FinancialAudit,ANAFManualReconciliation

class FiscalJobStore:
    async def claim_prepared(self,i):
        async with connection() as conn:
            cur=await conn.execute("""WITH picked AS (
              SELECT j.job_id FROM sdk_test_fiscal_jobs j JOIN sdk_test_fiscal_attempts a USING(submission_id)
              WHERE j.state='prepared' AND a.state='prepared' AND (j.lease_until IS NULL OR j.lease_until<=clock_timestamp())
              ORDER BY j.job_id FOR UPDATE OF j SKIP LOCKED LIMIT %s)
              UPDATE sdk_test_fiscal_jobs j SET claim_id=%s,lease_until=%s FROM picked p
              WHERE j.job_id=p.job_id RETURNING j.job_id,j.submission_id,j.issuer_cui""",(i["maxCount"],i["claimId"],i["leaseUntil"]))
            return [{"jobId":r["job_id"],"submissionId":r["submission_id"],"issuerCui":r["issuer_cui"],"state":"prepared"} for r in await cur.fetchall()]
    async def authorized_to_dispatch(self,job,claim):
        r=await query("""SELECT EXISTS(SELECT 1 FROM sdk_test_fiscal_jobs j JOIN sdk_test_fiscal_attempts a USING(submission_id)
            WHERE j.job_id=%s AND j.claim_id=%s AND j.lease_until>clock_timestamp() AND j.state='prepared' AND a.state='prepared') AS ok""",(job,claim))
        return r["ok"]
    async def require_review(self,job,claim,reason):
        await execute("UPDATE sdk_test_fiscal_jobs SET state='manual_review' WHERE job_id=%s AND claim_id=%s AND state='prepared' AND lease_until>clock_timestamp()",(job,claim))

class RecurringStore:
    def __init__(self,charge): self.charge=charge
    async def claim_due(self,i):
        r=await query("""UPDATE sdk_test_recurring_charges SET holder=%s,lease_until=%s
          WHERE charge_id=%s AND state IN ('reserved','provider_pending')
          AND (holder IS NULL OR lease_until<=clock_timestamp()) RETURNING *""",(i["holder"],i["leaseExpiresAt"],self.charge))
        if not r: return []
        return [{"chargeId":r["charge_id"],"agreementId":"fixture-agreement","status":r["state"],"providerOrderNumber":r["charge_id"],"providerOrderId":r["provider_order_id"],"bindingId":"fixture-binding","recurrenceId":"fixture-recurrence","amountMinor":1200,"currency":"RON","consentVersion":r["consent_version"]}]
    async def may_charge(self,c,version,h):
        return await execute("""UPDATE sdk_test_recurring_charges SET state='call_started'
          WHERE charge_id=%s AND consent_version=%s AND holder=%s AND lease_until>clock_timestamp() AND consent_active AND state='reserved'""",(c,version,h))==1
    async def record_provider_pending(self,c,order,check,h):
        return await execute("""UPDATE sdk_test_recurring_charges SET state='provider_pending',provider_order_id=%s,holder=NULL,lease_until=NULL
          WHERE charge_id=%s AND holder=%s AND lease_until>clock_timestamp() AND state='call_started'""",(order,c,h))==1
    async def record_paid(self,c,order,h):
        return await execute("""UPDATE sdk_test_recurring_charges SET state='settled',holder=NULL,lease_until=NULL
          WHERE charge_id=%s AND provider_order_id=%s AND holder=%s AND lease_until>clock_timestamp() AND state='provider_pending'""",(c,order,h))==1
    async def schedule_status_check(self,c,check,reason,h):
        await execute("""UPDATE sdk_test_recurring_charges SET lease_until=%s
          WHERE charge_id=%s AND holder=%s AND lease_until>clock_timestamp() AND state='provider_pending'""",(check,c,h))
    async def require_manual_review(self,c,reason,h):
        await execute("""UPDATE sdk_test_recurring_charges SET state='manual_review'
          WHERE charge_id=%s AND holder=%s AND state IN ('reserved','call_started','provider_pending')
          AND lease_until>clock_timestamp()""",(c,h))

AUDIT=FinancialAudit.create_financial_audit_chain(b"\x25"*32)
async def append_audited_operation(op,amount,*,fail=False):
    async with connection() as conn:
        head=await one(conn,"SELECT sequence,digest FROM sdk_test_audit_head WHERE id=1 FOR UPDATE")
        event={"sequence":head["sequence"]+1,"operationId":op,"actorId":"fixture-operator","kind":"payment","ledgerKinds":["operation"],"details":{"amount":amount}}
        signed=AUDIT.sign(event,head["digest"])
        await conn.execute("INSERT INTO sdk_test_audited_operations VALUES(%s,%s)",(op,amount))
        await conn.execute("INSERT INTO sdk_test_signed_audit(sequence,operation_id,payload,previous_digest,digest) VALUES(%s,%s,%s,%s,%s)",(event["sequence"],op,Jsonb(event),signed["previousDigest"],"invalid" if fail else signed["digest"]))
        await conn.execute("UPDATE sdk_test_audit_head SET sequence=%s,digest=%s WHERE id=1",(event["sequence"],signed["digest"]))
        return signed
async def read_audit():
    async with connection() as conn:
        cur=await conn.execute("SELECT payload,previous_digest,digest FROM sdk_test_signed_audit ORDER BY sequence")
        return [{"event":r["payload"],"previousDigest":r["previous_digest"],"digest":r["digest"]} for r in await cur.fetchall()]

class CaptureStore:
    async def begin(self,i):
        return "started" if await execute("UPDATE sdk_test_capture_orders SET state='started' WHERE id=%s AND identity=%s AND state='authorized'",(i["externalOrderId"],Jsonb(dict(i))))==1 else "existing"
    async def record_verified(self,i,e):
        async with connection() as conn:
            r=await one(conn,"UPDATE sdk_test_capture_orders SET state='verified',evidence=%s WHERE id=%s AND identity=%s AND state IN ('started','unknown') RETURNING id",(Jsonb(dict(e)),i["externalOrderId"],Jsonb(dict(i))))
            if not r: return False
            await conn.execute("INSERT INTO sdk_test_capture_audit(id) VALUES(%s)",(r["id"],))
            return True
    async def mark_unknown(self,i):
        await execute("UPDATE sdk_test_capture_orders SET state='unknown' WHERE id=%s AND identity=%s AND state='started'",(i["externalOrderId"],Jsonb(dict(i))))

class SettlementStore:
    """Selected identity/CAS acceptance fixture; cumulative caps tested separately."""
    fields=("refundId","providerOrderId","accountScope","environment","amountMinor","currency","reason")
    def identity(self,i): return {k:i[k] for k in self.fields}
    async def reserve(self,i):
        identity=self.identity(i)
        async with connection() as conn:
            r=await one(conn,"INSERT INTO sdk_test_refund_settlement(id,identity) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING id",(i["refundId"],Jsonb(identity)))
            if r: return "reserved"
            r=await one(conn,"SELECT identity FROM sdk_test_refund_settlement WHERE id=%s",(i["refundId"],))
            return "existing" if r and r["identity"]==identity else "conflict"
    async def mark_executing(self,i):
        return await execute("UPDATE sdk_test_refund_settlement SET state='executing',dispatch_attempt_id=%s WHERE id=%s AND identity=%s AND state='reserved'",(uuid4().hex,i["refundId"],Jsonb(self.identity(i))))==1
    async def record_accepted(self,i,ref):
        return await execute("UPDATE sdk_test_refund_settlement SET state='accepted',provider_ref=%s,revision=revision+1 WHERE id=%s AND identity=%s AND state='executing'",(ref,i["refundId"],Jsonb(self.identity(i))))==1
    async def mark_unknown(self,i):
        await execute("UPDATE sdk_test_refund_settlement SET state='unknown',revision=revision+1 WHERE id=%s AND identity=%s AND state='executing'",(i["refundId"],Jsonb(self.identity(i))))
    async def read_accepted(self,rid,account):
        r=await query("SELECT * FROM sdk_test_refund_settlement WHERE id=%s AND identity->>'accountScope'=%s AND state='accepted'",(rid,account))
        return {**r["identity"],"providerReference":r["provider_ref"],"revision":r["revision"]} if r else None
    async def read_unknown_dispatch(self,rid,account):
        r=await query("SELECT * FROM sdk_test_refund_settlement WHERE id=%s AND identity->>'accountScope'=%s AND state='unknown' AND dispatch_attempt_id IS NOT NULL",(rid,account))
        return {**r["identity"],"state":"outcome_unknown","dispatchAttemptId":r["dispatch_attempt_id"],"providerReference":r["provider_ref"],"revision":r["revision"]} if r else None
    async def _record(self,i,e,digest,unknown):
        async with connection() as conn:
            row=await one(conn,"SELECT * FROM sdk_test_refund_settlement WHERE id=%s FOR UPDATE",(i["refundId"],))
            if not row or row["identity"]!=self.identity(i) or row["revision"]!=i["revision"] or row["state"]!=("unknown" if unknown else "accepted") or row["provider_ref"]!=i["providerReference"]: return False
            if unknown and row["dispatch_attempt_id"]!=i["dispatchAttemptId"]: return False
            await conn.execute("UPDATE sdk_test_refund_settlement SET state='settled',provider_ref=%s,settlement_ref=%s,digest=%s,revision=revision+1 WHERE id=%s",(e["providerReference"],e["settlementReference"],digest,i["refundId"]))
            await conn.execute("INSERT INTO sdk_test_refund_settlement_audit(id,digest) VALUES(%s,%s)",(i["refundId"],digest))
            return True
    async def record_settlement(self,i,e,digest): return await self._record(i,e,digest,False)
    async def record_unknown_settlement(self,i,e,digest): return await self._record(i,e,digest,True)

class LateStore:
    def __init__(self,attempt,content=b"synthetic XML"):
        import hashlib
        self.attempt=attempt
        self.content=content
        self.digest=hashlib.sha256(content).hexdigest()
    async def seed(self):
        async with connection() as conn:
            await conn.execute("INSERT INTO sdk_test_late_attempts(attempt_id,xml_sha256) VALUES(%s,%s)",(self.attempt,self.digest))
            await conn.execute("INSERT INTO sdk_test_late_decisions(decision_id,attempt_id) VALUES(%s,%s)",("decision-"+self.attempt,self.attempt))
    async def read_attempt(self,attempt):
        r=await query("SELECT * FROM sdk_test_late_attempts WHERE attempt_id=%s",(attempt,))
        return {"attemptId":attempt,"issuerCui":"12345674","xmlSha256":r["xml_sha256"],"state":r["state"],"uploadIndex":r["upload_index"]} if r else None
    async def reconcile(self,i):
        async with connection() as conn:
            r=await one(conn,"UPDATE sdk_test_late_attempts SET state='reconciled',upload_index=%s WHERE attempt_id=%s AND xml_sha256=%s AND state=%s RETURNING attempt_id",(i["uploadIndex"],i["attemptId"],i["xmlSha256"],i["expectedState"]))
            if not r: return False
            await conn.execute("INSERT INTO sdk_test_late_events VALUES(%s,'reconciled')",(i["attemptId"],))
            return True
    async def record_incident(self,i):
        async with connection() as conn:
            r=await one(conn,"SELECT * FROM sdk_test_late_attempts WHERE attempt_id=%s FOR UPDATE",(i["attemptId"],))
            if not r or r["xml_sha256"]!=i["xmlSha256"] or (i["reason"]=="late_after_retry" and r["state"]!="retry_authorized_with_risk") or (i["reason"]=="conflicting_receipt" and (r["state"] not in ("reconciled","accepted") or r["upload_index"]==i["uploadIndex"])): return False
            await conn.execute("INSERT INTO sdk_test_late_events VALUES(%s,%s) ON CONFLICT DO NOTHING",(i["attemptId"],i["reason"]))
            return True
    async def consume(self,decision,operator):
        async with connection() as conn:
            a=await one(conn,"SELECT * FROM sdk_test_late_attempts WHERE attempt_id=%s FOR UPDATE",(self.attempt,))
            d=await one(conn,"SELECT * FROM sdk_test_late_decisions WHERE decision_id=%s AND attempt_id=%s FOR UPDATE",(decision,self.attempt))
            if not a or a["state"]!="uncertain" or not d or d["state"]!="approved": return None
            new="retry-"+self.attempt
            await conn.execute("UPDATE sdk_test_late_attempts SET state='retry_authorized_with_risk' WHERE attempt_id=%s",(self.attempt,))
            await conn.execute("UPDATE sdk_test_late_decisions SET state='consumed' WHERE decision_id=%s",(decision,))
            await conn.execute("INSERT INTO sdk_test_late_retries VALUES(%s,%s,%s)",(new,self.attempt,a["xml_sha256"]))
            await conn.execute("INSERT INTO sdk_test_late_events VALUES(%s,'retry_consumed')",(self.attempt,))
            return {"newAttemptId":new,"issuerCui":"12345674","archiveKey":"synthetic/"+self.attempt,"xmlSha256":a["xml_sha256"]}
    async def read_archive(self,key):
        if key!="synthetic/"+self.attempt: raise ValueError("Unexpected fixture archive")
        return self.content
    async def original_receipt(self,attempt):
        return {"kind":"observed","receipt":{"attemptId":attempt,"xmlSha256":self.digest,"uploadIndex":"456","origin":"original_authenticated_post"}}

class ManualStore:
    def __init__(self,facts,now): self.facts=dict(facts);self.now=now
    async def read_source(self,attempt):
        r=await query("SELECT * FROM sdk_test_manual_reconciliation WHERE id=%s",(attempt,))
        return {"attemptId":attempt,"xmlSha256":r["xml_hash"],"state":r["state"],"facts":dict(self.facts)} if r else None
    async def current_evidence_digest(self,attempt):
        r=await query("SELECT evidence_hash FROM sdk_test_manual_reconciliation WHERE id=%s",(attempt,))
        return r["evidence_hash"] if r else None
    def decode(self,d):
        return {**d,"requestedAt":datetime.fromisoformat(d["requestedAt"]),"expiresAt":datetime.fromisoformat(d["expiresAt"])} if d else None
    async def request(self,i):
        d={k:v for k,v in i.items() if k!="justification"}
        d.update(id="decision-"+i["attemptId"],revision=1,state="pending",requestedAt=self.now.isoformat(),expiresAt=(self.now+timedelta(minutes=1)).isoformat())
        r=await query("UPDATE sdk_test_manual_reconciliation SET decision=%s WHERE id=%s AND decision IS NULL AND state='uncertain' AND xml_hash=%s AND evidence_hash=%s RETURNING decision",(Jsonb(d),i["attemptId"],i["xmlSha256"],i["evidenceSha256"]))
        return self.decode(r["decision"]) if r else None
    async def read_decision(self,id):
        r=await query("SELECT decision FROM sdk_test_manual_reconciliation WHERE decision->>'id'=%s",(id,))
        return self.decode(r["decision"]) if r else None
    async def approve_and_reconcile(self,i):
        async with connection() as conn:
            r=await one(conn,"SELECT * FROM sdk_test_manual_reconciliation WHERE id=%s FOR UPDATE",(i["attemptId"],))
            if not r or r["state"]!="uncertain" or r["invoice_state"]!="uncertain" or r["xml_hash"]!=i["xmlSha256"] or r["evidence_hash"]!=i["evidenceSha256"]: return False
            d=self.decode(r["decision"])
            if not d or d["state"]!="pending" or d["requestedBy"]==i["approverId"] or d["revision"]!=i["expectedRevision"] or not d["requestedAt"]<=i["now"]<d["expiresAt"] or any(d[k]!=i[k] for k in ("id","attemptId","uploadIndex","xmlSha256","factsSha256","evidenceSha256")) or ANAFManualReconciliation._facts_digest(self.facts)!=i["factsSha256"]: return False
            await conn.execute("UPDATE sdk_test_manual_reconciliation SET state='reconciled',invoice_state='in_progress',upload_index=%s,decision=jsonb_set(decision,'{state}','\"approved\"'::jsonb) WHERE id=%s",(i["uploadIndex"],i["attemptId"]))
            await conn.execute("INSERT INTO sdk_test_manual_audit VALUES(%s,%s)",(i["attemptId"],i["approverId"]))
            return True
