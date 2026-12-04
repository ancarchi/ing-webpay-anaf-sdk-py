"""Explicit, local-only acceptance campaign coordinator. No CI or publication.

A partial run cannot certify the SDK. The operator separately reviews
dependency evidence, independent security review and
distribution evidence. Never use a production database or provider account.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
GATES=("privacy","unit","coverage","deterministic-fuzz","coverage-fuzz","mutation",
       "postgres","load","stress","endurance","distribution")
EXTERNAL=("dependency-lock-and-advisory-evidence","license-review",
          "independent-security-review","consumer-database-acceptance")

def git(*args):
    return subprocess.check_output(["git","-C",str(ROOT),*args],timeout=30).decode().strip()

def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda:handle.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def atomic_json(path,obj):
    temp=path.with_suffix(".partial")
    temp.write_text(json.dumps(obj,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    os.replace(temp,path)

def read_json(path,limit=32*1024*1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>limit:
        raise ValueError("Missing, unsafe or oversized evidence")
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:raise ValueError("Duplicate JSON key")
            result[k]=v
        return result
    def invalid_constant(_):raise ValueError("Non-finite JSON constant")
    return json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=unique,parse_constant=invalid_constant)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--commit",required=True,help="Full reviewed source commit")
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--stage",action="append",choices=GATES,required=True)
    p.add_argument("--execute",action="store_true",help="Explicitly authorize selected local commands")
    p.add_argument("--allow-disposable-postgres",action="store_true")
    p.add_argument("--allow-24h-endurance",action="store_true")
    p.add_argument("--build-lock",type=Path)
    p.add_argument("--runtime-lock",type=Path)
    p.add_argument("--wheelhouse",type=Path)
    args=p.parse_args()
    if sys.platform!="linux" or not __debug__:p.error("Linux and assertions required")
    selected=set(args.stage)
    if len(selected)!=len(args.stage):p.error("Duplicate stage")
    if "postgres" in selected and not args.allow_disposable_postgres:p.error("Explicit disposable database authorization required")
    if "endurance" in selected and not args.allow_24h_endurance:p.error("Explicit continuous 24h run authorization required")
    if "distribution" in selected and not all((args.build_lock,args.runtime_lock,args.wheelhouse)):
        p.error("Distribution stage requires reviewed locks and wheelhouse")
    commit=git("rev-parse","--verify",args.commit+"^{commit}")
    if args.commit!=commit or git("rev-parse","HEAD")!=commit or git("status","--porcelain","--untracked-files=all"):
        p.error("Use a clean checkout of the exact full commit")
    output=args.output.resolve()
    if output.exists() or output.is_relative_to(ROOT):p.error("Use fresh external evidence directory")
    py=sys.executable
    q=ROOT/"quality-tests";s=ROOT/"scripts"
    commands={
        "privacy":[py,s/"check_public_content.py"],
        "unit":[py,s/"strict_unit.py","--output",output/"unit.json","--execute"],
        "coverage":[py,q/"coverage_runner.py","--output",output/"coverage","--include-properties"],
        "deterministic-fuzz":[py,q/"fuzz_parsers.py","--cases","400000","--seed","20261125"],
        "mutation":[py,q/"mutation_runner.py","--report",output/"mutation.json"],
        "postgres":[py,ROOT/"integration-tests/postgres/run.py"],
        "load":[py,q/"performance_runner.py","--profile","load","--output",output/"load"],
        "stress":[py,q/"performance_runner.py","--profile","stress","--output",output/"stress"],
        "endurance":[py,q/"performance_runner.py","--profile","endurance","--output",output/"endurance"],
    }
    coverage_commands=[
        [py,q/"fuzz_corpus.py",output/"fuzz-corpus"],
        [py,q/"fuzz_coverage.py",output/"fuzz-corpus","-max_len=4097","-max_total_time=3600","-timeout=5","-rss_limit_mb=1024",f"-artifact_prefix={output/'fuzz-crashes'}/"]
    ]
    plans={name:[commands[name]] for name in commands}
    plans["coverage-fuzz"]=coverage_commands
    if "distribution" in selected:
        plans["distribution"]=[[py,s/"clean_build.py","--commit",commit,
          "--build-lock",args.build_lock.resolve(),"--runtime-lock",args.runtime_lock.resolve(),
          "--wheelhouse",args.wheelhouse.resolve(),"--output",output/"distribution"]]
    manifest={"commit":commit,"python":sys.version,"selected":[g for g in GATES if g in selected],
        "sourceSha256":{str(x.relative_to(ROOT)):sha(x) for x in sorted((ROOT/"src/ing_anaf_sdk").glob("*.py"))},
        "gates":{g:{"status":"not_run"} for g in GATES},
        "externalAcceptance":{g:"not_evaluated" for g in EXTERNAL},
        "selectedPassed":False,"allAutomatedPassed":False,"releaseAccepted":False}
    if not args.execute:
        # No directory creation or process execution beyond read-only Git inspection.
        print(json.dumps({"mode":"plan-only","commit":commit,"commands":{g:[[str(x) for x in c] for c in plans[g]] for g in GATES if g in selected}},indent=2))
        return 0
    output.mkdir(mode=0o700,parents=True,exist_ok=False)
    atomic_json(output/"acceptance.json",manifest)
    env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL","LD_LIBRARY_PATH") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT/"src"),PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1",PYTHONHASHSEED="0",
               HOME=str(output),PIP_NO_INDEX="1",PIP_CONFIG_FILE=os.devnull,TZ="UTC")
    if "postgres" in selected:
        if os.environ.get("PGDATABASE")!="sdk_integration_test" or os.environ.get("SDK_TEST_DB_CONFIRM")!="synthetic-disposable":
            p.error("Missing disposable database identity")
        # Require an explicit Unix socket directory; no remote DB host is accepted by coordinator.
        host=os.environ.get("PGHOST","")
        if not host.startswith("/") or not os.environ.get("PGUSER"):
            p.error("PostgreSQL coordinator requires local Unix socket and explicit test role")
    try:
        for gate in GATES:
            if gate not in selected:continue
            record=manifest["gates"][gate]
            record.update(status="running",commands=[[str(x) for x in c] for c in plans[gate]],steps=[])
            atomic_json(output/"acceptance.json",manifest)
            started=time.monotonic()
            if gate=="coverage-fuzz":(output/"fuzz-crashes").mkdir()
            stage_env=dict(env)
            if gate=="postgres":
                for key in ("PGHOST","PGPORT","PGUSER","PGDATABASE","SDK_TEST_DB_CONFIRM"):
                    if key in os.environ:stage_env[key]=os.environ[key]
            for i,command in enumerate(plans[gate]):
                log=output/f"{gate}-{i}.log"
                # Long-running tools have their own limits and watchdogs. Use an
                # OS cgroup/supervisor for a hard wall-clock and descendant limit.
                with log.open("xb") as handle:
                    result=subprocess.run([str(x) for x in command],cwd=ROOT,env=stage_env,stdout=handle,stderr=subprocess.STDOUT,check=False)
                record["steps"].append({"exitCode":result.returncode,"log":log.name,"sha256":sha(log)})
                atomic_json(output/"acceptance.json",manifest)
                if result.returncode!=0:break
            passed=bool(record["steps"]) and len(record["steps"])==len(plans[gate]) and all(step["exitCode"]==0 for step in record["steps"])
            if gate=="unit" and passed:
                evidence=read_json(output/"unit.json")
                ids=evidence.get("testIds")
                expected={str(x.relative_to(ROOT)):sha(x) for x in sorted((ROOT/"tests").rglob("*.py"))}
                passed=(evidence.get("passed") is True and type(ids) is list and bool(ids) and all(type(x) is str for x in ids) and len(set(ids))==len(ids) and evidence.get("startedIds")==ids and evidence.get("executed")==evidence.get("discovered")==len(ids) and all(evidence.get(k)==0 for k in ("failures","errors","skipped","expectedFailures","unexpectedSuccesses")) and evidence.get("testSourceSha256")==expected)
                record["report"]={"path":"unit.json","sha256":sha(output/"unit.json")}
            if gate=="mutation" and passed:
                evidence=read_json(output/"mutation.json")
                rows=evidence.get("results")
                baseline=evidence.get("baseline") or {}
                source={x.name:sha(x) for x in sorted((ROOT/"src/ing_anaf_sdk").glob("*.py"))}
                tests={str(x.relative_to(ROOT)):sha(x) for x in sorted((ROOT/"tests").rglob("*.py"))}
                passed=(evidence.get("passed") is True and evidence.get("fullScope") is True and evidence.get("complete") is True
                    and evidence.get("modules")=="all" and evidence.get("pattern")=="test_*.py"
                    and evidence.get("sourceSha256")==source and evidence.get("testSourceSha256")==tests
                    and baseline.get("status")=="passed" and type(baseline.get("tests")) is int and baseline["tests"]>0
                    and type(baseline.get("testIdsSha256")) is str and len(baseline["testIdsSha256"])==64
                    and all(baseline.get(k)==0 for k in ("failures","errors","skipped","expectedFailures","unexpectedSuccesses"))
                    and type(rows) is list and bool(rows) and type(evidence.get("inventory")) is int
                    and evidence["inventory"]==evidence.get("selected")==len(rows) and evidence.get("notRun")==0
                    and all(type(x) is dict and type(x.get("id")) is str and x.get("status") in ("killed","survived") for x in rows))
                if passed:
                    ids=[x["id"] for x in rows]
                    # Reconstruct the canonical AST population independently of
                    # the report's self-declared selected/inventory counts.
                    spec=importlib.util.spec_from_file_location("_sdk_mutation_inventory",q/"mutation_runner.py")
                    if spec is None or spec.loader is None:
                        raise ValueError("Mutation inventory implementation unavailable")
                    inventory_module=importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(inventory_module)
                    canonical=[(identity,path.stem,operator)
                               for path,_,_,identity,operator in inventory_module.inventory(set())]
                    reported=[(row["id"],row.get("module"),row.get("operator")) for row in rows]
                    passed=bool(canonical) and canonical==reported
                    killed=sum(x["status"]=="killed" for x in rows)
                    survived=len(rows)-killed
                    passed=(passed and len(set(ids))==len(ids) and killed*100>=95*len(rows)
                        and evidence.get("minimumMutationScore")==0.95 and evidence.get("acceptanceScore")==killed/len(rows)
                        and evidence.get("observedMutationScore")==killed/len(rows)
                        and all(evidence.get("counts",{}).get(k,0)==v for k,v in (("killed",killed),("survived",survived),("invalid",0),("timeout",0))))
                    for row in rows:
                        worker=row.get("worker") or {}
                        errors=worker.get("errors")
                        failures=worker.get("failures")
                        passed=(passed and type(errors) is int and errors>=0
                            and type(failures) is int and failures>=0
                            and ((errors+failures>0) if row["status"]=="killed" else (errors+failures==0)))
                        passed=passed and worker.get("tests")==baseline["tests"] and worker.get("testIdsSha256")==baseline["testIdsSha256"] and all(worker.get(k)==0 for k in ("skipped","expectedFailures","unexpectedSuccesses")) and worker.get("status")==("failed" if row["status"]=="killed" else "passed")
                record["report"]={"path":"mutation.json","sha256":sha(output/"mutation.json")}
            if gate=="postgres" and passed:
                lines=(output/"postgres-0.log").read_text(encoding="utf-8",errors="replace").splitlines()
                names=[line.removeprefix("PASS ") for line in lines if line.startswith("PASS ")]
                passed=len(names)==35 and len(set(names))==35 and "PostgreSQL fixture acceptance: 35 scenarios" in lines
            record.update(status="passed" if passed else "failed",elapsedSeconds=round(time.monotonic()-started,3))
            atomic_json(output/"acceptance.json",manifest)
            print(gate,record["status"],flush=True)
            if not passed:break
    except (KeyboardInterrupt,Exception) as exc:
        for record in manifest["gates"].values():
            if record["status"]=="running":record.update(status="interrupted",failureType=type(exc).__name__)
        atomic_json(output/"acceptance.json",manifest)
        raise
    unchanged=git("rev-parse","HEAD")==commit and not git("status","--porcelain","--untracked-files=all")
    manifest["checkoutUnchanged"]=unchanged
    manifest["selectedPassed"]=unchanged and all(manifest["gates"][g]["status"]=="passed" for g in selected)
    manifest["allAutomatedPassed"]=unchanged and all(manifest["gates"][g]["status"]=="passed" for g in GATES)
    # No automatic release acceptance: independent review and external evidence remain.
    atomic_json(output/"acceptance.json",manifest)
    return 0 if manifest["selectedPassed"] else 1

if __name__=="__main__":
    sys.exit(main())
