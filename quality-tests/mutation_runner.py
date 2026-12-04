"""Local, isolated, first-order AST mutation campaign. Never edits the checkout."""
from __future__ import annotations
import argparse
import ast
import collections
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]
PACKAGE=ROOT/"src"/"ing_anaf_sdk"
PREFIX="MUTATION_RESULT:"
COMPARE={ast.Eq:ast.NotEq,ast.NotEq:ast.Eq,ast.Lt:ast.LtE,ast.LtE:ast.Lt,
         ast.Gt:ast.GtE,ast.GtE:ast.Gt,ast.Is:ast.IsNot,ast.IsNot:ast.Is,
         ast.In:ast.NotIn,ast.NotIn:ast.In}
ARITHMETIC={ast.Add:ast.Sub,ast.Sub:ast.Add,ast.Mult:ast.FloorDiv,ast.FloorDiv:ast.Mult}
# Default campaign includes the entire package. Select modules explicitly for short probes.
def candidates(tree):
    for index,node in enumerate(ast.walk(tree)):
        if isinstance(node,ast.Compare):
            for i,op in enumerate(node.ops):
                if type(op) in COMPARE:
                    yield index,"comparison",i,type(op).__name__+"->"+COMPARE[type(op)].__name__
        elif isinstance(node,ast.BoolOp):
            yield index,"boolean",0,"And->Or" if isinstance(node.op,ast.And) else "Or->And"
        elif isinstance(node,ast.If):
            yield index,"condition_false",0,"condition->False"
            yield index,"condition_true",0,"condition->True"
        elif isinstance(node,ast.BinOp) and type(node.op) in ARITHMETIC:
            yield index,"arithmetic",0,type(node.op).__name__+"->"+ARITHMETIC[type(node.op)].__name__
        elif isinstance(node,ast.Constant) and type(node.value) is bool:
            yield index,"literal",0,str(node.value)+"->"+str(not node.value)
        elif isinstance(node,ast.Constant) and type(node.value) is int and 0<=node.value<=9007199254740991:
            yield index,"increment",0,"integer+1"
            if node.value>0: yield index,"decrement",0,"integer-1"

def mutate(tree,spec):
    tree=copy.deepcopy(tree)
    index,kind,position,_=spec
    node=list(ast.walk(tree))[index]
    if kind=="comparison":
        node.ops[position]=COMPARE[type(node.ops[position])]()
    elif kind=="boolean":
        node.op=ast.Or() if isinstance(node.op,ast.And) else ast.And()
    elif kind in ("condition_false","condition_true"):
        node.test=ast.copy_location(ast.Constant(kind=="condition_true"),node.test)
    elif kind=="arithmetic":
        node.op=ARITHMETIC[type(node.op)]()
    elif kind=="literal":
        node.value=not node.value
    elif kind=="increment":
        node.value+=1
    elif kind=="decrement":
        node.value-=1
    else:
        raise ValueError("Unsupported mutation")
    return ast.fix_missing_locations(tree)

def inventory(modules):
    result=[]
    for path in sorted(PACKAGE.glob("*.py")):
        if modules and path.stem not in modules:continue
        tree=ast.parse(path.read_text(encoding="utf-8"),filename=path.name)
        nodes=list(ast.walk(tree))
        for spec in candidates(tree):
            node=nodes[spec[0]]
            identity=f"{path.name}:{node.lineno}:{node.col_offset}:{spec[0]}:{spec[1]}:{spec[2]}"
            result.append((path,tree,spec,identity,spec[3]))
    return result

def flatten(suite):
    for test in suite:
        if isinstance(test,unittest.TestSuite):yield from flatten(test)
        else:yield test

class RecordedResult(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.started=[]
    def startTest(self,test):
        self.started.append(test.id())
        super().startTest(test)

def child(test_dir,source,pattern):
    # Do not permit the isolated unit worker to contact a real provider.
    import socket
    def denied(*args,**kwargs):
        raise RuntimeError("Network disabled for mutation verification")
    socket.socket.connect=denied
    socket.socket.connect_ex=denied
    socket.create_connection=denied
    sys.path.insert(0,str(source))
    try:
        import ing_anaf_sdk
        if not Path(ing_anaf_sdk.__file__).resolve().is_relative_to(source.resolve()):
            raise RuntimeError("Worker did not import the isolated source")
        loader=unittest.TestLoader()
        suite=loader.discover(str(test_dir),pattern=pattern)
        ids=[test.id() for test in flatten(suite)]
        if loader.errors or not ids or len(set(ids))!=len(ids):
            raise RuntimeError("Invalid mutation test discovery")
        result=unittest.TextTestRunner(stream=sys.stderr,verbosity=0,resultclass=RecordedResult).run(suite)
        failed_import=any(type(test).__name__=="_FailedTest" for test,_ in result.errors)
        invalid=failed_import or result.testsRun!=len(ids) or result.started!=ids or bool(result.skipped or result.expectedFailures or result.unexpectedSuccesses)
        status="invalid" if invalid else "passed" if result.wasSuccessful() else "failed"
        report={"status":status,"tests":result.testsRun,"testIdsSha256":hashlib.sha256(json.dumps(ids,separators=(",",":")).encode()).hexdigest(),"failures":len(result.failures),"errors":len(result.errors),"skipped":len(result.skipped),"expectedFailures":len(result.expectedFailures),"unexpectedSuccesses":len(result.unexpectedSuccesses)}
    except Exception:
        report={"status":"invalid","tests":0,"failures":0,"errors":0,"skipped":0}
    print(PREFIX+json.dumps(report,sort_keys=True),flush=True)
    return 0 if report["status"]=="passed" else 1

def run_worker(work,pattern,timeout):
    # Do not inherit tokens, database URLs, proxy settings or project PYTHONPATH.
    env={k:os.environ[k] for k in ("PATH","SYSTEMROOT","WINDIR","LD_LIBRARY_PATH","LANG","LC_ALL") if k in os.environ}
    env.update(HOME=str(work),USERPROFILE=str(work),PYTHONDONTWRITEBYTECODE="1",PYTHONNOUSERSITE="1",PYTHONHASHSEED="0",PYTHONPATH=str(work/"src"))
    command=[sys.executable,"-B",str(Path(__file__).resolve()),"--worker",str(work/"tests"),str(work/"src"),pattern]
    try:
        proc=subprocess.run(command,cwd=work,env=env,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"status":"timeout"}
    lines=[line[len(PREFIX):] for line in proc.stdout.splitlines() if line.startswith(PREFIX)]
    if len(lines)!=1:return {"status":"invalid","exit":proc.returncode}
    try:report=json.loads(lines[0])
    except ValueError:return {"status":"invalid","exit":proc.returncode}
    if report.get("status") not in ("passed","failed","invalid") or proc.returncode!=(0 if report["status"]=="passed" else 1):
        return {"status":"invalid","exit":proc.returncode}
    return report

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--module",action="append",default=[],help="Python module stem; repeat to narrow campaign")
    parser.add_argument("--pattern",default="test_*.py",help="unittest discovery pattern; default full suite")
    parser.add_argument("--timeout",type=float,default=120,help="per isolated worker seconds")
    parser.add_argument("--limit",type=int,default=0,help="0 means all selected mutants; positive means partial campaign")
    parser.add_argument("--workers",type=int,default=min(4,len(os.sched_getaffinity(0)) if hasattr(os,"sched_getaffinity") else (os.cpu_count() or 1)),help="isolated parallel workers (1–16)")
    parser.add_argument("--report",type=Path,required=True,help="new JSON report path")
    args=parser.parse_args()
    if not __debug__:parser.error("Assertions must be enabled")
    if not 1<=args.timeout<=3600 or args.limit<0 or not 1<=args.workers<=16:parser.error("Invalid campaign bounds")
    known={p.stem for p in PACKAGE.glob("*.py")}
    if set(args.module)-known:parser.error("Unknown module")
    if args.report.exists():parser.error("Report already exists; use a fresh path")
    report_path=args.report.resolve()
    if report_path.is_relative_to(ROOT/"src") or report_path.is_relative_to(ROOT/"tests"):
        parser.error("Do not write reports inside source or test directories")
    all_mutants=inventory(set(args.module))
    full_scope=not args.module and args.pattern=="test_*.py" and args.limit==0
    if not all_mutants:parser.error("No mutation candidates")
    selected=all_mutants[:args.limit] if args.limit else all_mutants
    manifest={"python":sys.version,"pattern":args.pattern,"modules":sorted(args.module) or "all",
              "timeoutSeconds":args.timeout,"parallelWorkers":args.workers,"inventory":len(all_mutants),"selected":len(selected),
              "sourceSha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(PACKAGE.glob("*.py"))},
              "testSourceSha256":{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/"tests").rglob("*.py"))},
              "minimumMutationScore":0.95,"fullScope":full_scope,"passed":False,
              "baseline":None,"results":[]}
    def save():
        report_path.parent.mkdir(parents=True,exist_ok=True)
        # Checkpoint after each mutant; interrupted runs remain visibly incomplete.
        temp=report_path.with_name(report_path.name+".partial")
        temp.write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        os.replace(temp,report_path)
    with tempfile.TemporaryDirectory(prefix="sdk-mutation-") as directory:
        work=Path(directory)
        shutil.copytree(ROOT/"src",work/"src",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        shutil.copytree(ROOT/"tests",work/"tests",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        baseline=run_worker(work,args.pattern,args.timeout)
        manifest["baseline"]=baseline
        manifest["complete"]=False
        save()
        if baseline["status"]!="passed" or baseline.get("skipped")!=0:
            print("Baseline did not pass; no mutation score is valid",file=sys.stderr)
            return 2
        # A separate source/test copy belongs to each worker thread. Child processes
        # are still freshly spawned for every mutant. Only the coordinator writes
        # the report, in canonical inventory order, regardless of completion order.
        slots=threading.local()
        def initialize():
            slot=Path(tempfile.mkdtemp(prefix="worker-",dir=work))
            shutil.copytree(ROOT/"src",slot/"src",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
            shutil.copytree(ROOT/"tests",slot/"tests",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
            slots.root=slot
        def evaluate(item):
            path,tree,spec,identity,operator=item
            destination=slots.root/"src"/"ing_anaf_sdk"/path.name
            original=destination.read_bytes()
            started=time.monotonic()
            try:
                try:
                    generated=ast.unparse(mutate(tree,spec))+"\n"
                    compile(generated,path.name,"exec")
                except (ValueError,TypeError,SyntaxError):
                    outcome={"status":"invalid"}
                else:
                    destination.write_text(generated,encoding="utf-8")
                    outcome=run_worker(slots.root,args.pattern,args.timeout)
            finally:
                destination.write_bytes(original)
            status={"passed":"survived","failed":"killed","timeout":"timeout","invalid":"invalid"}[outcome["status"]]
            if outcome.get("tests") is not None and (outcome["tests"]!=baseline["tests"] or outcome.get("testIdsSha256")!=baseline.get("testIdsSha256") or any(outcome.get(k)!=0 for k in ("skipped","expectedFailures","unexpectedSuccesses"))):
                status="invalid"
            return {"id":identity,"module":path.stem,"operator":operator,"status":status,
                    "seconds":round(time.monotonic()-started,3),"worker":outcome}
        with ThreadPoolExecutor(max_workers=args.workers,initializer=initialize) as pool:
            # Bound submitted work so an interrupted campaign does not queue
            # thousands of additional child processes during executor shutdown.
            for offset in range(0,len(selected),args.workers):
                for row in pool.map(evaluate,selected[offset:offset+args.workers]):
                    manifest["results"].append(row)
                    save()
                    print(row["status"],row["id"],flush=True)
    counts=collections.Counter(row["status"] for row in manifest["results"])
    manifest["counts"]=dict(counts)
    manifest["notRun"]=len(all_mutants)-len(selected)
    manifest["complete"]=manifest["notRun"]==0
    valid=counts["killed"]+counts["survived"]
    manifest["observedMutationScore"]=counts["killed"]/valid if valid else None
    # All selected mutants count toward the gate; invalid/timeouts always block.
    manifest["acceptanceScore"]=counts["killed"]/len(all_mutants)
    manifest["passed"]=full_scope and manifest["complete"] and not (counts["invalid"] or counts["timeout"]) and counts["killed"]*100>=95*len(all_mutants)
    save()
    return 0 if manifest["passed"] else 1

if __name__=="__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--worker":
        sys.exit(child(Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4]))
    sys.exit(main())
