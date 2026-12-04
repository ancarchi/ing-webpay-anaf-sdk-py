"""Diagnostic replay of survivors from a complete canonical mutation run.

This is not a release gate. It never credits unexecuted mutants and does not
modify the canonical runner, population or acceptance threshold.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

import mutation_runner as canonical


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(canonical.PACKAGE.glob("*.py"))}


def test_hashes():
    return {str(p.relative_to(canonical.ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((canonical.ROOT / "tests").rglob("*.py"))}


def validate_previous(previous, population, source_hashes):
    expected = {item[3]: (item[0].stem, item[4]) for item in population}
    if (previous.get("fullScope") is not True or previous.get("complete") is not True
            or previous.get("pattern") != "test_*.py"
            or previous.get("sourceSha256") != source_hashes
            or previous.get("inventory") != len(expected)
            or previous.get("selected") != len(expected)
            or previous.get("notRun") != 0
            or (previous.get("baseline") or {}).get("status") != "passed"):
        raise ValueError("Previous complete canonical campaign or source hashes do not match")
    rows = previous.get("results")
    if type(rows) is not list or len(rows) != len(expected):
        raise ValueError("Incomplete prior population")
    seen = set()
    residual = set()
    for row in rows:
        identity = row["id"]
        if (identity in seen or expected.get(identity) != (row["module"], row["operator"])
                or row["status"] not in ("killed", "survived", "invalid", "timeout")):
            raise ValueError("Invalid prior mutation identity or status")
        seen.add(identity)
        if row["status"] != "killed":
            residual.add(identity)
    if seen != set(expected):
        raise ValueError("Prior population mismatch")
    if dict(Counter(row["status"] for row in rows)) != previous.get("counts"):
        raise ValueError("Prior count mismatch")
    return residual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--module", action="append", default=[])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    if not __debug__ or not 1 <= args.workers <= 16 or not 1 <= args.timeout <= 3600:
        parser.error("Invalid execution bounds")
    target = args.report.resolve()
    if target.exists() or any(target.is_relative_to(canonical.ROOT / name) for name in ("src", "tests")):
        parser.error("Use a fresh report outside source and tests")
    source = hashes()
    tests = test_hashes()
    population = canonical.inventory(set())
    previous_bytes = args.previous.read_bytes()
    try:
        residual = validate_previous(json.loads(previous_bytes), population, source)
    except (ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    known = {item[0].stem for item in population}
    if set(args.module) - known:
        parser.error("Unknown module")
    selected = [item for item in population if item[3] in residual
                and (not args.module or item[0].stem in args.module)]
    if not selected:
        parser.error("No residual mutations selected")
    report = {
        "diagnosticOnly": True, "releaseAccepted": False, "fullScope": False,
        "previousReportSha256": hashlib.sha256(previous_bytes).hexdigest(),
        "sourceSha256": source, "testSourceSha256": tests,
        "previousResidual": len(residual), "selected": len(selected),
        "modules": sorted(args.module), "baseline": None, "results": [],
        "complete": False, "passed": False, "inputsUnchanged": False,
        "python": sys.version, "parallelWorkers": args.workers,
        "timeoutSeconds": args.timeout, "pattern": "test_*.py",
    }

    def save():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".partial")
        tmp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(target)

    def copy_inputs(slot):
        for name in ("src", "tests"):
            shutil.copytree(canonical.ROOT / name, slot / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    with tempfile.TemporaryDirectory(prefix="sdk-residual-") as directory:
        work = Path(directory)
        copy_inputs(work)
        baseline = canonical.run_worker(work, "test_*.py", args.timeout)
        report["baseline"] = baseline
        save()
        if (baseline.get("status") != "passed" or not baseline.get("tests")
                or not baseline.get("testIdsSha256")
                or any(baseline.get(k) != 0 for k in ("skipped", "expectedFailures", "unexpectedSuccesses"))):
            print("Baseline invalid; replay aborted", flush=True)
            return 2
        slots = threading.local()

        def initialize():
            slot = Path(tempfile.mkdtemp(prefix="worker-", dir=work))
            copy_inputs(slot)
            slots.root = slot

        def evaluate(item):
            path, tree, spec, identity, operator = item
            destination = slots.root / "src" / "ing_anaf_sdk" / path.name
            original = destination.read_bytes()
            started = time.monotonic()
            try:
                import ast
                try:
                    generated = ast.unparse(canonical.mutate(tree, spec)) + "\n"
                    compile(generated, path.name, "exec")
                except (ValueError, TypeError, SyntaxError):
                    outcome = {"status": "invalid"}
                else:
                    destination.write_text(generated, encoding="utf-8")
                    outcome = canonical.run_worker(slots.root, "test_*.py", args.timeout)
            finally:
                destination.write_bytes(original)
            status = {"passed": "survived", "failed": "killed",
                      "invalid": "invalid", "timeout": "timeout"}[outcome["status"]]
            if status in ("killed", "survived"):
                if (outcome.get("tests") != baseline["tests"]
                        or outcome.get("testIdsSha256") != baseline["testIdsSha256"]
                        or any(outcome.get(k) != 0 for k in ("skipped", "expectedFailures", "unexpectedSuccesses"))):
                    status = "invalid"
            return {"id": identity, "module": path.stem, "operator": operator,
                    "status": status, "seconds": round(time.monotonic() - started, 3),
                    "worker": outcome}

        with ThreadPoolExecutor(max_workers=args.workers, initializer=initialize) as pool:
            for offset in range(0, len(selected), args.workers):
                for row in pool.map(evaluate, selected[offset:offset + args.workers]):
                    report["results"].append(row)
                    report["counts"] = dict(Counter(x["status"] for x in report["results"]))
                    save()
                    print(row["status"], row["id"], flush=True)
    report["complete"] = len(report["results"]) == len(selected)
    report["inputsUnchanged"] = hashes() == source and test_hashes() == tests
    save()
    # Exit zero means diagnostic execution completed, NOT mutation acceptance.
    return 0 if report["complete"] and report["inputsUnchanged"] and not any(
        report["counts"].get(k, 0) for k in ("invalid", "timeout")) else 1


if __name__ == "__main__":
    sys.exit(main())
