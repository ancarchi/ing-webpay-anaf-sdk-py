"""Opt-in strict local unit-test discovery with complete test-ID evidence."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/"src"/"ing_anaf_sdk"
TESTS=ROOT/"tests"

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

def deny(*args,**kwargs):
    raise RuntimeError("External network prohibited during unit acceptance")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--execute",action="store_true")
    a=p.parse_args()
    if not a.execute or not __debug__:p.error("Explicit execution and assertions required")
    out=a.output.resolve()
    if out.exists() or out.is_relative_to(ROOT):p.error("Fresh external output required")
    out.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    sys.path.insert(0,str(ROOT/"src"))
    socket.socket.connect=deny
    socket.socket.connect_ex=deny
    socket.create_connection=deny
    import ing_anaf_sdk
    if not Path(ing_anaf_sdk.__file__).resolve().is_relative_to(SOURCE):
        raise RuntimeError("SDK import outside reviewed checkout")
    loader=unittest.TestLoader()
    suite=loader.discover(str(TESTS),pattern="test_*.py")
    ids=[test.id() for test in flatten(suite)]
    if loader.errors or not ids or len(set(ids))!=len(ids):
        raise RuntimeError("Invalid test discovery")
    result=unittest.TextTestRunner(verbosity=2,resultclass=RecordedResult).run(suite)
    passed=result.wasSuccessful() and not result.skipped and not result.expectedFailures and not result.unexpectedSuccesses and result.testsRun==len(ids) and result.started==ids
    report={"passed":passed,"discovered":len(ids),"executed":result.testsRun,
        "testIds":ids,"startedIds":result.started,"failures":len(result.failures),
        "errors":len(result.errors),"skipped":len(result.skipped),
        "expectedFailures":len(result.expectedFailures),"unexpectedSuccesses":len(result.unexpectedSuccesses),
        "testSourceSha256":{str(x.relative_to(ROOT)):hashlib.sha256(x.read_bytes()).hexdigest() for x in sorted(TESTS.rglob("*.py"))}}
    with out.open("x",encoding="utf-8") as handle:json.dump(report,handle,indent=2,sort_keys=True);handle.write("\n")
    print(json.dumps({k:v for k,v in report.items() if k not in ("testIds","startedIds","testSourceSha256")}))
    return 0 if passed else 1

if __name__=="__main__":sys.exit(main())
