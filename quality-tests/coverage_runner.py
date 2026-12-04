"""Opt-in exhaustive SDK line/branch inventory and local coverage reporting."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys
import unittest
import coverage

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/"src"/"ing_anaf_sdk"
CRITICAL={"ing_client.py","ing_webpay_status_matcher.py","ing_webpay_status_transport.py",
    "verify_provider_payment.py","payment_initiation.py","recurring_charges.py",
    "combined_evidence.py","refund_lifecycle.py","refund_settlement.py","fiscal_submission.py",
    "fiscal_late_response.py","fiscal_retry_approval.py","oauth_rotation.py","issuer_credentials.py",
    "archive_evidence.py","bank_evidence_archive.py","official_read_only_evidence.py"}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--include-properties",action="store_true")
    p.add_argument("--min-lines",type=float,default=95)
    p.add_argument("--min-branches",type=float,default=95)
    p.add_argument("--critical-min-branches",type=float,default=95)
    args=p.parse_args()
    if not __debug__:p.error("Assertions must be enabled")
    if any(not 0<=x<=100 for x in (args.min_lines,args.min_branches,args.critical_min_branches)):
        p.error("Invalid threshold")
    output=args.output.resolve()
    if output.exists():p.error("Use a new output directory")
    output.mkdir(parents=True,exist_ok=False)
    # Coverage starts before importing any SDK module.
    sys.path.insert(0,str(ROOT/"src"))
    cov=coverage.Coverage(branch=True,source=[str(SOURCE)],data_file=str(output/".coverage"),config_file=False)
    cov.start()
    result=None
    try:
        import ing_anaf_sdk
        if not Path(ing_anaf_sdk.__file__).resolve().is_relative_to(SOURCE):
            raise RuntimeError("Imported SDK is outside the checkout")
        loader=unittest.TestLoader()
        suite=loader.discover(str(ROOT/"tests"),pattern="test_*.py")
        if args.include_properties:
            # Different discovery roots require independent loaders.
            suite.addTests(unittest.TestLoader().discover(str(ROOT/"quality-tests"),pattern="test_properties.py"))
        result=unittest.TextTestRunner(verbosity=1).run(suite)
    finally:
        cov.stop()
        cov.save()
    cov.json_report(outfile=str(output/"coverage.json"),pretty_print=True)
    cov.html_report(directory=str(output/"html"))
    raw=json.loads((output/"coverage.json").read_text(encoding="utf-8"))
    expected={p.name:p for p in SOURCE.glob("*.py")}
    seen={}
    rows=[]
    for path,entry in raw["files"].items():
        file=Path(path)
        if not file.is_absolute():file=ROOT/file
        file=file.resolve()
        if file.parent!=SOURCE or file.name not in expected:continue
        if file.name in seen:raise RuntimeError("Duplicate module in coverage report")
        seen[file.name]=entry
        s=entry["summary"]
        statements=s["num_statements"];branches=s["num_branches"]
        line=100*s["covered_lines"]/statements if statements else None
        branch=100*s["covered_branches"]/branches if branches else None
        threshold=args.critical_min_branches if file.name in CRITICAL else args.min_branches
        passes=(line is None or line>=args.min_lines) and (branch is None or branch>=threshold)
        rows.append({"module":file.name,"statements":statements,"branches":branches,
                     "linePercent":line,"branchPercent":branch,"critical":file.name in CRITICAL,
                     "lineThreshold":args.min_lines,"branchThreshold":threshold,
                     "missingLines":entry["missing_lines"],"missingBranches":entry["missing_branches"],
                     "passes":passes})
    missing=sorted(set(expected)-set(seen))
    missing_critical=sorted(CRITICAL-set(expected))
    totals={"statements":sum(x["summary"]["num_statements"] for x in seen.values()),
            "coveredLines":sum(x["summary"]["covered_lines"] for x in seen.values()),
            "branches":sum(x["summary"]["num_branches"] for x in seen.values()),
            "coveredBranches":sum(x["summary"]["covered_branches"] for x in seen.values())}
    passed=bool(result and result.testsRun>0 and result.wasSuccessful() and not result.skipped and not result.expectedFailures and not result.unexpectedSuccesses and not missing and not missing_critical and all(row["passes"] for row in rows))
    report={"passed":passed,"testsRun":result.testsRun if result else 0,
            "failures":len(result.failures) if result else None,"errors":len(result.errors) if result else None,
            "skipped":len(result.skipped) if result else None,"propertiesIncluded":args.include_properties,
            "missingModules":missing,"missingCriticalModules":missing_critical,
            "sourceSha256":{name:hashlib.sha256(file.read_bytes()).hexdigest() for name,file in sorted(expected.items())},
            "totals":totals,"modules":sorted(rows,key=lambda x:x["module"]),
            "scope":"in-process unit tests and optional property suite; subprocess/native/PG coverage not measured"}
    (output/"gate.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps({"passed":passed,"missingModules":missing,"totals":totals},sort_keys=True))
    return 0 if passed else 1

if __name__=="__main__":
    os.chdir(ROOT)
    sys.exit(main())
