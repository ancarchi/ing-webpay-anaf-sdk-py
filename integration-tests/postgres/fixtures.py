"""Synthetic PostgreSQL acceptance ports, never production persistence.

Requires the optional psycopg dependency. All operations target an explicitly
confirmed disposable database. No provider network operation is implemented.
"""
from __future__ import annotations
from contextlib import asynccontextmanager
from datetime import date
import hashlib
import os
import re
from pathlib import Path
from uuid import uuid4
from collections.abc import Mapping
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

def guard():
    if os.environ.get("SDK_TEST_DB_CONFIRM")!="synthetic-disposable" or os.environ.get("PGDATABASE")!="sdk_integration_test" or not all(os.environ.get(k) for k in ("PGHOST","PGUSER")):
        raise RuntimeError("Explicit disposable SDK test database required")
    host=os.environ["PGHOST"];port=os.environ.get("PGPORT","5432")
    if not host.startswith("/") or "," in host or not Path(host).is_dir() or not re.fullmatch(r"[0-9]{1,5}",port) or not 1<=int(port)<=65535:
        raise RuntimeError("Use one local PostgreSQL Unix socket and explicit port")
    # Explicit connection fields override libpq service/default settings.
    return {"dbname":"sdk_integration_test","host":host,"user":os.environ["PGUSER"],"port":port,"connect_timeout":5,"options":"-c statement_timeout=15000 -c lock_timeout=10000 -c idle_in_transaction_session_timeout=20000 -c search_path=public,pg_catalog"}

@asynccontextmanager
async def connection():
    args=guard()
    async with await psycopg.AsyncConnection.connect(**args,row_factory=dict_row) as conn:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            check=await one(conn,"SELECT current_database() AS db, current_setting('server_version_num')::int AS version")
            if check["db"]!="sdk_integration_test" or not 180000<=check["version"]<190000:
                raise RuntimeError("Expected isolated PostgreSQL 18 test database")
            yield conn

async def one(conn,sql,params=()):
    cursor=await conn.execute(sql,params)
    return await cursor.fetchone()

async def execute(sql,params=()):
    async with connection() as conn:
        cursor=await conn.execute(sql,params)
        return cursor.rowcount

async def query(sql,params=()):
    async with connection() as conn:
        return await one(conn,sql,params)

async def reset_schema():
    schema=Path(__file__).with_name("schema.sql").read_text()
    allowed=set(re.findall(r"^CREATE TABLE (sdk_test_[a-z0-9_]+)\s*\(",schema,re.M))
    if not allowed:raise RuntimeError("Missing synthetic table inventory")
    async with connection() as conn:
        cursor=await conn.execute("SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=\'public\' AND c.relkind IN (\'r\',\'p\',\'v\',\'m\',\'f\')")
        existing={row["relname"] for row in await cursor.fetchall()}
        if existing-allowed:raise RuntimeError("Nonfixture relations in disposable database public schema")
        await conn.execute(schema,prepare=False)

def payment_projection(row):
    return {"attemptId":row["attempt_id"],"liveKey":row["live_key"],"orderId":row["order_id"],"provider":row["provider"],"attemptRef":row["attempt_ref"],"amountMinor":row["amount_minor"],"currency":row["currency"],"status":row["status"],"providerOrderId":row["provider_order_id"],"checkoutUrl":row["checkout_url"],"createdAt":row["created_at"]}

class PaymentStore:
    async def reserve(self,input):
        async with connection() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("payment:"+input["liveKey"],))
            row=await one(conn,"SELECT * FROM sdk_test_payment_sessions WHERE live_key=%s AND status<>'closed'",(input["liveKey"],))
            if row:
                return {"kind":"existing","session":payment_projection(row)}
            row=await one(conn,"INSERT INTO sdk_test_payment_sessions(attempt_id,live_key,order_id,provider,attempt_ref,amount_minor,currency) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *",(input["attemptRef"],input["liveKey"],input["orderId"],input["provider"],input["attemptRef"],input["amountMinor"],input["currency"]))
            return {"kind":"reserved","session":payment_projection(row)}
    async def complete(self,input):
        return await execute("UPDATE sdk_test_payment_sessions SET provider_order_id=%s,checkout_url=%s WHERE attempt_id=%s AND status='awaiting_payment' AND provider_order_id IS NULL AND checkout_url IS NULL",(input["providerOrderId"],input["checkoutUrl"],input["attemptId"]))==1
    async def close(self,input):
        return await execute("UPDATE sdk_test_payment_sessions SET status='closed' WHERE attempt_id=%s AND status='awaiting_payment' AND (NOT %s OR provider_order_id IS NULL)",(input["attemptId"],input.get("unpersistedOnly") is True))==1
    async def mark_manual_review(self,input):
        await execute("UPDATE sdk_test_payment_sessions SET status='manual_review' WHERE attempt_id=%s AND status='awaiting_payment'",(input["attemptId"],))

class FiscalArchive:
    async def put(self,key,value):
        digest=hashlib.sha256(value).hexdigest()
        async with connection() as conn:
            await conn.execute("INSERT INTO sdk_test_fiscal_artifacts(artifact_key,content,digest) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(key,value,digest))
            row=await one(conn,"SELECT content,digest FROM sdk_test_fiscal_artifacts WHERE artifact_key=%s",(key,))
            if not row or bytes(row["content"])!=value or row["digest"]!=digest:
                raise ValueError("Archive write-once conflict")
    async def get(self,key):
        row=await query("SELECT content,digest FROM sdk_test_fiscal_artifacts WHERE artifact_key=%s",(key,))
        if not row or hashlib.sha256(row["content"]).hexdigest()!=row["digest"]: raise ValueError("Archive missing or corrupt")
        return bytes(row["content"])

class FiscalStore:
    async def prepare(self,input):
        async with connection() as conn:
            sid=input["submissionId"]
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("fiscal:"+sid,))
            row=await one(conn,"SELECT * FROM sdk_test_fiscal_attempts WHERE submission_id=%s",(sid,))
            kind="existing"
            if not row:
                row=await one(conn,"INSERT INTO sdk_test_fiscal_attempts(submission_id,issuer_cui,xml_sha256,artifact_key,standard,b2c,state) VALUES(%s,%s,%s,%s,%s,%s,'prepared') RETURNING *",(sid,input["issuerCui"],input["xmlSha256"],input["artifactKey"],input["standard"],input["b2c"]))
                kind="prepared"
            a={"submissionId":row["submission_id"],"issuerCui":row["issuer_cui"],"xmlSha256":row["xml_sha256"],"standard":row["standard"],"b2c":row["b2c"],"state":row["state"]}
            if row["upload_index"] is not None: a["uploadIndex"]=row["upload_index"]
            return {"kind":kind,"attempt":a}
    async def _transition(self,sid,old,new,index=None):
        async with connection() as conn:
            row=await one(conn,"UPDATE sdk_test_fiscal_attempts SET state=%s,upload_index=COALESCE(%s,upload_index) WHERE submission_id=%s AND state=%s RETURNING submission_id",(new,index,sid,old))
            if not row: return False
            await conn.execute("INSERT INTO sdk_test_fiscal_audit(submission_id,event_type) VALUES(%s,%s)",(sid,new))
            return True
    async def mark_call_started(self,sid): return await self._transition(sid,"prepared","call_started")
    async def mark_accepted(self,sid,index): return await self._transition(sid,"call_started","accepted",index)
    async def mark_verified_rejection(self,sid,reason): return await self._transition(sid,"call_started","verified_rejection")
    async def mark_uncertain(self,sid,reason): await self._transition(sid,"call_started","uncertain")

class RotationStore:
    def __init__(self,scope): self.scope=scope
    async def current(self):
        row=await query("SELECT version,ciphertext,state FROM sdk_test_oauth_rotation WHERE scope_id=%s",(self.scope,))
        return row
    async def acquire(self,expected_version,holder,lease_seconds):
        async with connection() as conn:
            row=await one(conn,"SELECT scope_id FROM sdk_test_oauth_rotation WHERE scope_id=%s FOR UPDATE",(self.scope,))
            if not row: return "reauthorization_required"
            await conn.execute("UPDATE sdk_test_oauth_rotation SET state='reauthorization_required' WHERE scope_id=%s AND state='current' AND holder IS NOT NULL AND lease_until<=clock_timestamp()",(self.scope,))
            row=await one(conn,"SELECT version,state,holder FROM sdk_test_oauth_rotation WHERE scope_id=%s",(self.scope,))
            if row["state"]!="current": return "reauthorization_required"
            if row["version"]!=expected_version or row["holder"] is not None: return "busy"
            await conn.execute("UPDATE sdk_test_oauth_rotation SET holder=%s,lease_until=clock_timestamp()+make_interval(secs=>%s) WHERE scope_id=%s",(holder,lease_seconds,self.scope))
            return "acquired"
    async def persist(self,input):
        return await execute("UPDATE sdk_test_oauth_rotation SET version=version+1,ciphertext=%s,holder=NULL,lease_until=NULL WHERE scope_id=%s AND version=%s AND holder=%s AND state='current' AND lease_until>clock_timestamp()",(input["ciphertext"],self.scope,input["expectedVersion"],input["holder"]))==1
    async def release_verified_failure(self,expected_version,holder):
        if await execute("UPDATE sdk_test_oauth_rotation SET holder=NULL,lease_until=NULL WHERE scope_id=%s AND version=%s AND holder=%s AND state='current' AND lease_until>clock_timestamp()",(self.scope,expected_version,holder))!=1:
            raise RuntimeError("Rotation release fence lost")

class NumberingStore:
    def __init__(self,issuer): self.issuer=issuer
    async def next(self,request):
        # Counter is allocated by the DB, not from a read/modify/write in Python.
        row=await query("INSERT INTO sdk_test_invoice_sequences(issuer,series,tax_year,next_value) VALUES(%s,%s,%s,2) ON CONFLICT(issuer,series,tax_year) DO UPDATE SET next_value=sdk_test_invoice_sequences.next_value+1 RETURNING next_value-1 AS allocated",(self.issuer,request["series"],request["year"]))
        return row["allocated"]

class RenewalStore:
    async def claim(self,input):
        async with connection() as conn:
            scope,sub=input["accountScope"],input["subscriptionId"]
            row=await one(conn,"SELECT * FROM sdk_test_subscriptions WHERE account_scope=%s AND subscription_id=%s FOR UPDATE",(scope,sub))
            if not row or not row["active"] or row["consent_version"]!=input["consentVersion"] or row["amount_minor"]!=input["amountMinor"] or row["currency"]!=input["currency"]:
                return {"kind":"ineligible","reason":"consent_or_economic_mismatch"}
            keys=(scope,sub,date.fromisoformat(input["periodStart"]),date.fromisoformat(input["periodEnd"]))
            row=await one(conn,"SELECT * FROM sdk_test_renewals WHERE account_scope=%s AND subscription_id=%s AND period_start=%s AND period_end=%s",keys)
            kind="existing"
            if not row:
                row=await one(conn,"INSERT INTO sdk_test_renewals(reservation_id,account_scope,subscription_id,period_start,period_end,fingerprint) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *",(uuid4().hex,*keys,input["fingerprint"]))
                kind="claimed"
            return {"kind":kind,"reservation":{"reservationId":row["reservation_id"],"fingerprint":row["fingerprint"],"status":row["status"]}}
    async def mark_unknown(self,reservation_id,reason):
        await execute("UPDATE sdk_test_renewals SET status='manual_review' WHERE reservation_id=%s AND status IN ('reserved','provider_pending')",(reservation_id,))

class CreditStore:
    async def reserve(self,identity):
        i=dict(identity)
        keys=(i["accountScope"],i["issuerCui"],i["originalDocumentId"])
        async with connection() as conn:
            original=await one(conn,"SELECT * FROM sdk_test_original_credits WHERE scope=%s AND issuer=%s AND document_id=%s FOR UPDATE",keys)
            if not original or (original["xml_hash"],original["gross_minor"],original["currency"],original["invoice_number"],original["invoice_date"].isoformat())!=(i["originalXmlSha256"],i["originalGrossMinor"],i["currency"],i["originalInvoiceNumber"],i["originalInvoiceDate"]):
                return {"kind":"conflict"}
            previous=await one(conn,"SELECT identity FROM sdk_test_credit_reservations WHERE scope=%s AND issuer=%s AND note_number=%s",(*keys[:2],i["creditNoteNumber"]))
            if previous:
                return {"kind":"existing","identity":previous["identity"]} if previous["identity"]==i else {"kind":"conflict"}
            total=await one(conn,"SELECT COALESCE(sum(gross_minor),0) AS total FROM sdk_test_credit_reservations WHERE scope=%s AND issuer=%s AND document_id=%s",keys)
            if i["creditGrossMinor"]<=0 or total["total"]+i["creditGrossMinor"]>original["gross_minor"]:
                return {"kind":"limit_exceeded"}
            row=await one(conn,"INSERT INTO sdk_test_credit_reservations(scope,issuer,document_id,note_number,gross_minor,identity) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING identity",(*keys,i["creditNoteNumber"],i["creditGrossMinor"],Jsonb(i)))
            return {"kind":"reserved","identity":row["identity"]} if row else {"kind":"conflict"}

class RefundStore:
    async def reserve(self,input):
        async with connection() as conn:
            oid=input["providerOrderId"]
            payment=await one(conn,"SELECT * FROM sdk_test_captured_payments WHERE provider_order_id=%s FOR UPDATE",(oid,))
            if not payment or payment["currency"]!=input["currency"]: raise ValueError("Unknown captured payment")
            previous=await one(conn,"SELECT * FROM sdk_test_refunds WHERE refund_id=%s",(input["refundId"],))
            if previous:
                if any(previous[a]!=input[b] for a,b in (("provider_order_id","providerOrderId"),("amount_minor","amountMinor"),("currency","currency"),("reason","reason"))): raise ValueError("Refund identity conflict")
                return {"kind":"existing","state":{"succeeded":"succeeded","manual_review":"manual_review"}.get(previous["state"],"processing")}
            total=await one(conn,"SELECT COALESCE(sum(amount_minor),0) AS total FROM sdk_test_refunds WHERE provider_order_id=%s",(oid,))
            if input["amountMinor"]<=0 or total["total"]+input["amountMinor"]>payment["captured_minor"]: raise ValueError("Cumulative refund cap")
            await conn.execute("INSERT INTO sdk_test_refunds(refund_id,provider_order_id,amount_minor,currency,reason) VALUES(%s,%s,%s,%s,%s)",(input["refundId"],oid,input["amountMinor"],input["currency"],input["reason"]))
            return {"kind":"reserved"}
    async def mark_executing(self,refund_id):
        return await execute("UPDATE sdk_test_refunds SET state='executing' WHERE refund_id=%s AND state='reserved'",(refund_id,))==1
    async def mark_succeeded(self,refund_id,external_reference):
        return await execute("UPDATE sdk_test_refunds SET state='succeeded',reference=%s WHERE refund_id=%s AND state='executing'",(external_reference,refund_id))==1
    async def mark_review(self,refund_id,reason):
        await execute("UPDATE sdk_test_refunds SET state='manual_review' WHERE refund_id=%s AND state='executing'",(refund_id,))

class ObservedRefundStore(RefundStore):
    """Observe capacity refusal at the real transactional port boundary."""
    def __init__(self):
        self.capacity_denials=[]

    async def reserve(self,input):
        try:
            return await super().reserve(input)
        except ValueError as exc:
            if str(exc)=="Cumulative refund cap":
                self.capacity_denials.append(input["refundId"])
            raise

class BankManifestStore:
    async def register(self,candidate):
        c=dict(candidate)
        async with connection() as conn:
            row=await one(conn,"INSERT INTO sdk_test_bank_manifests(scope,command_id,source_kind,digest,candidate) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING candidate",(c["accountScope"],c["commandId"],c["source"]["kind"],c["sha256"],Jsonb(c)))
            if row: return {"kind":"recorded","candidate":row["candidate"]}
            row=await one(conn,"SELECT candidate FROM sdk_test_bank_manifests WHERE scope=%s AND command_id=%s",(c["accountScope"],c["commandId"]))
            return {"kind":"replayed","candidate":row["candidate"]} if row and row["candidate"]==c else {"kind":"conflict"}
