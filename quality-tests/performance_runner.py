"""Isolated synthetic SDK load/stress/24-hour endurance; Linux verifier only."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import hashlib
import io
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SCOPE={"bindingId":"binding-1","intentId":"intent-1","provider":"ing_webpay","environment":"uat","accountScope":"fixture-account","externalOrderId":"fixture-order","providerOrderNumber":"FIXTURE-1","amountMinor":1210,"currency":"RON"}
RESPONSE={"ErrorCode":0,"OrderStatus":2,"OrderNumber":"FIXTURE-1","Amount":1210,"depositAmount":1210,"currency":946}
PARTY={"partyType":"company","name":"Synthetic Company","taxId":"12345674","address":{"street":"Example Street","number":"1","city":"Cluj","countrySubentity":"RO-CJ","countryCode":"RO"}}
DOC={"invoiceNumber":"INV-TEST","issueDate":"2026-11-25","currency":"RON","issuer":PARTY,"customer":{**PARTY,"name":"Synthetic Customer"},"lines":[{"id":"1","description":"Synthetic service","quantity":1,"unitCode":"C62","unitNetAmountMinor":1000,"vatRateBasisPoints":2100}]}
# Upper bounds in ms, plus overflow bucket. Histograms remain bounded for 24h.
BUCKETS=(0.1,0.25,0.5,1,2,5,10,20,50,100,250,500,1000,2000,5000)
PROFILES={"load":{"seconds":300,"workers":4,"rate":100},"stress":{"seconds":300,"workers":4,"rate":0},"endurance":{"seconds":86400,"workers":2,"rate":25}}

def atomic_json(path,value):
    temp=path.with_suffix(".partial")
    temp.write_text(json.dumps(value,sort_keys=True,indent=2)+"\n",encoding="utf-8")
    os.replace(temp,path)

def rss_bytes():
    # Current RSS, not peak RSS: necessary for retention comparisons.
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])*1024
    raise RuntimeError("Cannot read current RSS")

def percentile(hist,n,p):
    if n==0:return None
    need=math.ceil(n*p)
    count=0
    for index,bucket in enumerate(hist):
        count+=bucket
        if count>=need:return BUCKETS[index] if index<len(BUCKETS) else None
    raise RuntimeError("Incomplete histogram")

class Metrics:
    def __init__(self):
        self.count=0;self.errors=0;self.kinds=Counter();self.hist=[0]*(len(BUCKETS)+1)
    def observe(self,kind,ms,ok):
        self.count+=1;self.errors+=int(not ok);self.kinds[kind]+=1
        index=next((i for i,x in enumerate(BUCKETS) if ms<=x),len(BUCKETS))
        self.hist[index]+=1
    def summary(self):
        return {"operations":self.count,"errors":self.errors,"kinds":dict(self.kinds),"histogram":self.hist,
                "p50UpperMs":percentile(self.hist,self.count,.5),"p95UpperMs":percentile(self.hist,self.count,.95),
                "p99UpperMs":percentile(self.hist,self.count,.99),"overflow":self.hist[-1]}

def disable_network():
    import socket
    def denied(*args,**kwargs):raise RuntimeError("Network disabled in performance worker")
    socket.socket.connect=denied;socket.socket.connect_ex=denied;socket.create_connection=denied

class Workload:
    def __init__(self):
        from ing_anaf_sdk.vat_ubl import create_invoice_ubl,calculate_fiscal_totals
        from ing_anaf_sdk.archive_evidence import inspect_fiscal_zip
        from ing_anaf_sdk.strict_json import parse_strict_provider_json
        from ing_anaf_sdk.secret_vault import create_secret_vault,SecretVaultConfig
        from ing_anaf_sdk.financial_audit_chain import create_financial_audit_chain,AUDIT_GENESIS_DIGEST
        from ing_anaf_sdk.verify_provider_payment import PaymentVerificationDependencies,create_provider_payment_verifier
        from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
        from ing_anaf_sdk.fiscal_submission import FiscalSubmissionPorts,submit_fiscal_document
        self.invoice=create_invoice_ubl;self.totals=calculate_fiscal_totals;self.inspect=inspect_fiscal_zip;self.parse=parse_strict_provider_json
        self.vault=create_secret_vault(SecretVaultConfig("v1",{"v1":bytes([17])*32},bytes([18])*32,"fixture"))
        self.chain=create_financial_audit_chain(bytes([19])*32);self.genesis=AUDIT_GENESIS_DIGEST
        self.dep=PaymentVerificationDependencies;self.verifier=create_provider_payment_verifier;self.matcher=create_ing_webpay_status_matcher()
        self.ports=FiscalSubmissionPorts;self.submit=submit_fiscal_document
        self.xml=self.invoice(DOC)
        archive=io.BytesIO()
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_STORED) as z:z.writestr("invoice.xml",self.xml)
        self.zip=archive.getvalue();self.zip_sha=hashlib.sha256(self.zip).hexdigest()
        self.raw=json.dumps(RESPONSE)
    async def payment(self,unknown=False):
        commits=0
        async def binding(id):
            assert id==SCOPE["bindingId"]
            return {"status":"found","binding":dict(SCOPE)}
        async def read(scope):
            await asyncio.sleep(0)
            assert scope=={k:SCOPE[k] for k in ("environment","accountScope","externalOrderId")}
            return {"status":"received","requestedExternalOrderId":SCOPE["externalOrderId"],"response":{**RESPONSE,"depositAmount":1209 if unknown else 1210}}
        async def record(value):
            nonlocal commits
            assert value=={**SCOPE,"providerStatus":2,"depositedAmountMinor":1210}
            commits+=1
            return {"status":"recorded"}
        v=self.verifier(self.dep(SimpleNamespace(read=binding),SimpleNamespace(read=read),self.matcher,SimpleNamespace(record=record)))
        result=await v.verify(SCOPE["bindingId"])
        assert result=={"status":"review_required" if unknown else "verified"} and commits==int(not unknown)
    async def fiscal(self,unknown=False):
        row=None;contents={};calls=0
        async def prepare(i):
            nonlocal row
            if row is not None:return {"kind":"existing","attempt":dict(row)}
            row=dict(i);return {"kind":"prepared","attempt":dict(row)}
        async def start(id):
            assert row["submissionId"]==id and row["state"]=="prepared"
            row["state"]="call_started";return True
        async def accepted(id,index):
            assert row["submissionId"]==id and row["state"]=="call_started"
            row.update(state="accepted",uploadIndex=index);return True
        async def uncertain(id,reason):
            assert row["submissionId"]==id
            row["state"]="uncertain"
        async def put(key,data):contents[key]=bytes(data)
        async def get(key):return contents[key]
        async def upload(doc):
            nonlocal calls
            calls+=1
            assert row["state"]=="call_started" and doc["xml"]==self.xml
            await asyncio.sleep(0)
            if unknown:raise TimeoutError("synthetic uncertain outcome")
            return {"kind":"accepted","uploadIndex":"123"}
        p=self.ports(SimpleNamespace(prepare=prepare,mark_call_started=start,mark_accepted=accepted,mark_uncertain=uncertain),
                     SimpleNamespace(put=put,get=get),SimpleNamespace(upload=upload))
        i={"submissionId":"INV-TEST","issuerCui":"12345674","xml":self.xml,"standard":"UBL","b2c":False}
        a=await self.submit(i,p);b=await self.submit(i,p)
        assert a==({"kind":"manual_review"} if unknown else {"kind":"accepted","uploadIndex":"123"})
        assert b=={"kind":"already_recorded","state":"uncertain" if unknown else "accepted"} and calls==1
    async def run(self,index):
        kind=index%8
        if kind==0:
            await self.payment()
        elif kind==1:
            await self.payment(True)
        elif kind==2:
            await self.fiscal()
        elif kind==3:
            await self.fiscal(True)
        elif kind==4:
            assert self.totals(DOC)=={"netAmountMinor":1000,"vatAmountMinor":210,"grossAmountMinor":1210}
            assert self.invoice(DOC)==self.xml
        elif kind==5:
            assert self.inspect(self.zip)["sha256"]==self.zip_sha
            assert self.parse(self.raw)==RESPONSE
        elif kind==6:
            record=self.vault.encrypt("synthetic-reference","fixture-account")
            assert self.vault.decrypt(record,"fixture-account")=="synthetic-reference"
        else:
            event={"sequence":1,"operationId":"operation","actorId":"actor","kind":"payment","ledgerKinds":["payment"],"details":{"amount":1210}}
            signed=self.chain.sign(event,self.genesis)
            assert self.chain.verify_complete_chain([signed],{"sequence":1,"digest":signed["digest"]})
        return kind

async def worker(spec):
    sys.path.insert(0,str(ROOT/"src"))
    disable_network()
    workload=Workload()
    path=Path(spec["path"])
    duration=spec["seconds"];rate=spec["rate"];interval=spec["interval"]
    start=time.monotonic();end=start+duration;last=start;next_report=start+interval
    cumulative=Metrics();window=Metrics();first_rss=rss_bytes();peak=first_rss;warm_rss=None;windows=0
    warm_threshold=min(300,duration/4)
    min_late_rss=None;max_late_rss=None;first_late=None;last_late=None
    expected_index=0;failed=False;failure=None
    while time.monotonic()<end:
        scheduled=start+expected_index/rate if rate else time.monotonic()
        if scheduled>=end:break
        if rate:
            await asyncio.sleep(max(0,scheduled-time.monotonic()))
        begin=time.monotonic()
        try:
            kind=await workload.run(expected_index)
            ok=True
        except Exception as exc:
            kind=expected_index%8;ok=False;failed=True
            failure={"operationIndex":expected_index,"workload":kind,"exceptionType":type(exc).__name__}
        # For paced workloads report queue/scheduling delay as well as operation time.
        ms=(time.monotonic()-scheduled if rate else time.monotonic()-begin)*1000
        cumulative.observe(str(kind),ms,ok);window.observe(str(kind),ms,ok)
        expected_index+=1
        now=time.monotonic()
        if now>=next_report or failed or now>=end:
            rss=rss_bytes();peak=max(peak,rss);windows+=1
            elapsed=now-start
            if elapsed>=warm_threshold:
                if warm_rss is None:warm_rss=rss
                min_late_rss=rss if min_late_rss is None else min(min_late_rss,rss)
                max_late_rss=rss if max_late_rss is None else max(max_late_rss,rss)
                if now-last>=interval and last-start>=warm_threshold and window.count>=100:
                    sample={**window.summary(),"seconds":now-last,"windowIndex":windows}
                    if first_late is None:first_late=sample
                    last_late=sample
            snapshot={"complete":False,"elapsedSeconds":elapsed,"rssBytes":rss,"peakSampledRssBytes":peak,
                "warmRssBytes":warm_rss,"minPostWarmRssBytes":min_late_rss,"maxPostWarmRssBytes":max_late_rss,
                "firstPostWarmWindow":first_late,"lastPostWarmWindow":last_late,"windows":windows,
                "lastWindow":{**window.summary(),"seconds":now-last},"total":cumulative.summary()}
            atomic_json(path,snapshot)
            last=now;next_report=now+interval;window=Metrics()
        if failed:break
    # Always include final partial window, including runs shorter than report interval.
    now=time.monotonic();rss=rss_bytes();peak=max(peak,rss)
    if window.count:
        if now-start>=warm_threshold:
            if warm_rss is None:warm_rss=rss
            min_late_rss=rss if min_late_rss is None else min(min_late_rss,rss)
            max_late_rss=rss if max_late_rss is None else max(max_late_rss,rss)
            # A short tail must not replace the last comparable full window.
        windows+=1
    if now<end and not failed:await asyncio.sleep(end-now)
    atomic_json(path,{"complete":not failed and time.monotonic()-start>=duration,"elapsedSeconds":time.monotonic()-start,
        "rssBytes":rss,"peakSampledRssBytes":peak,"warmRssBytes":warm_rss,
        "minPostWarmRssBytes":min_late_rss,"maxPostWarmRssBytes":max_late_rss,
        "firstPostWarmWindow":first_late,"lastPostWarmWindow":last_late,"windows":windows,"total":cumulative.summary(),"failure":failure})
    return int(failed)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--profile",choices=PROFILES,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--seconds",type=int)
    p.add_argument("--workers",type=int)
    p.add_argument("--rate",type=float,help="aggregate operations/s; 0 = closed-loop saturation")
    p.add_argument("--interval",type=int,default=10)
    p.add_argument("--p99-ms",type=float,default=100)
    p.add_argument("--max-rss-growth-mib",type=int,default=64)
    p.add_argument("--rss-limit-mib",type=int,default=512)
    p.add_argument("--max-p99-degradation",type=float,default=2.0)
    a=p.parse_args()
    if not __debug__ or sys.platform!="linux":p.error("Linux verifier and assertions required")
    defaults=PROFILES[a.profile]
    duration=defaults["seconds"] if a.seconds is None else a.seconds
    workers=defaults["workers"] if a.workers is None else a.workers
    rate=defaults["rate"] if a.rate is None else a.rate
    if not 1<=duration<=86400 or not 1<=workers<=64 or not math.isfinite(rate) or not 0<=rate<=100000 or not 1<=a.interval<=300 or not 0<a.p99_ms<=5000 or not 1<=a.max_rss_growth_mib<=4096 or not 32<=a.rss_limit_mib<=8192 or not 1<=a.max_p99_degradation<=10:
        p.error("Invalid resource bounds")
    if a.profile=="endurance" and (rate<=0 or duration!=86400):p.error("Endurance requires a continuous 24-hour run; use load for smoke probes")
    output=a.output.resolve()
    if output.exists():p.error("Use a fresh output directory")
    output.mkdir(parents=True)
    env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL","LD_LIBRARY_PATH") if k in os.environ}
    env.update(HOME=str(output),PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1")
    children=[];started=time.monotonic();reason=None;rows=[]
    manifest={"profile":a.profile,"seconds":duration,"workers":workers,"aggregateRate":rate,
              "sourceSha256":{x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in sorted((ROOT/"src"/"ing_anaf_sdk").glob("*.py"))},
              "thresholds":{"p99UpperMs":a.p99_ms,"maxPostWarmRssGrowthMiB":a.max_rss_growth_mib,"rssLimitMiB":a.rss_limit_mib,"maxP99Degradation":a.max_p99_degradation,"minimumPacedRateFraction":0.99,"windowSeconds":a.interval,"minimumWindowOperations":100},
              "python":sys.version,"scope":"synthetic in-memory ports; no live provider or database","passed":False,"complete":False}
    atomic_json(output/"report.json",manifest)
    try:
        for index in range(workers):
            path=output/f"worker-{index}.json"
            spec={"path":str(path),"seconds":duration,"rate":rate/workers,"interval":a.interval}
            child=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),"--worker",json.dumps(spec)],cwd=output,env=env,start_new_session=True)
            children.append((child,path))
        while True:
            rows=[json.loads(path.read_text()) for _,path in children if path.exists()]
            if any(c.poll() not in (None,0) for c,_ in children):reason="worker_failed";break
            if any(row["peakSampledRssBytes"]>a.rss_limit_mib*1024*1024 for row in rows):reason="rss_limit";break
            if all(c.poll() is not None for c,_ in children):break
            if time.monotonic()-started>duration+max(60,2*a.interval):reason="watchdog";break
            manifest.update(elapsedSeconds=time.monotonic()-started,workersReported=len(rows),partialOperations=sum(row["total"]["operations"] for row in rows))
            atomic_json(output/"report.json",manifest)
            time.sleep(min(1,a.interval))
    except KeyboardInterrupt:
        reason="interrupted"
    finally:
        for c,_ in children:
            if c.poll() is None:
                try:os.killpg(c.pid,signal.SIGTERM)
                except ProcessLookupError:pass
        for c,_ in children:
            try:c.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:os.killpg(c.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                c.wait()
    rows=[json.loads(path.read_text()) for _,path in children if path.exists()]
    hist=[sum(row["total"]["histogram"][i] for row in rows) for i in range(len(BUCKETS)+1)]
    n=sum(hist);errors=sum(row["total"]["errors"] for row in rows);p99=percentile(hist,n,.99)
    complete=reason is None and len(rows)==workers and all(row["complete"] for row in rows) and all(c.returncode==0 for c,_ in children)
    growth=[max(0,row["maxPostWarmRssBytes"]-row["warmRssBytes"]) for row in rows if row["warmRssBytes"] is not None]
    rss_ok=len(growth)==workers and all(x<=a.max_rss_growth_mib*1024*1024 for x in growth)
    rate_ok=not rate or n>=math.floor(rate*duration*.99)
    comparisons=[]
    for row in rows:
        first,last=row["firstPostWarmWindow"],row["lastPostWarmWindow"]
        if not first or not last or first["windowIndex"]==last["windowIndex"]:
            comparisons.append(None)
            continue
        base,final=first["p99UpperMs"],last["p99UpperMs"]
        comparisons.append(final/base if base is not None and final is not None else None)
    # Full endurance requires comparable post-warm windows in every worker.
    degradation_ok=all(v is not None and v<=a.max_p99_degradation for v in comparisons) and len(comparisons)==workers
    passed=complete and n>0 and errors==0 and p99 is not None and p99<=a.p99_ms and rss_ok and rate_ok and (a.profile!="endurance" or degradation_ok)
    manifest.update(complete=complete,passed=passed,reason=reason,operations=n,errors=errors,
        achievedOperationsPerSecond=n/duration,p99UpperMs=p99,latencyHistogram=hist,postWarmRssGrowthBytes=growth,
        rateGate=rate_ok,memoryGate=rss_ok,postWarmP99Ratios=comparisons,degradationGate=degradation_ok,workersFinal=rows)
    atomic_json(output/"report.json",manifest)
    print(json.dumps({k:manifest[k] for k in ("complete","passed","operations","errors","p99UpperMs","reason")},sort_keys=True))
    return 0 if passed else 1

if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--worker":sys.exit(asyncio.run(worker(json.loads(sys.argv[2]))))
    sys.exit(main())
