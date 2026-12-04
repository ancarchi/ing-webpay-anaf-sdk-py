# Explicit offline quality verification

These suites are separate from ordinary unit tests and GitHub Actions. Use an isolated environment with no live ING/ANAF credentials or production database. Install the SDK and optional quality dependency only when execution is authorized.

## Property-based checks

    python -m pip install -e '.[quality-test]'
    python -m unittest discover -s quality-tests -p 'test_properties.py' -v

Hypothesis generates and shrinks failing inputs; each property has a deterministic profile and a bounded maximum example count. The tests assert economic invariants, exact data correlation and independent arithmetic/integrity checks. Passing these checks does not establish exhaustive correctness.

## Fuzz campaign

    python quality-tests/fuzz_parsers.py --cases 20000 --seed 20261125

This standard-library harness uses synthetic seed inputs, random bytes and reproducible mutations. It exercises strict JSON, ANAF headers, ZIP parsing, basic payment matching and commercial fiscal preflight. No data is extracted to disk and no provider is contacted. Use a disposable process with CPU, memory and wall-time limits in addition to the input bound. This is deterministic mutation fuzzing, not a coverage-guided native fuzzer or an independent pentest.

On an unexpected exception, the campaign exits nonzero and records the target, seed, index and digest. To reproduce, use the same seed, target selection and case count, adding --replay-index INDEX. Always preserve the exact source commit and Python version. A rejection of malformed input is expected; an unexpected exception or violated invariant is a failure, not a successful rejection.


## First-order mutation testing

    python quality-tests/mutation_runner.py --report artifacts/mutation-full.json

Optional narrow campaign: `--module extended_status --module ing_webpay_status_matcher --limit 100`. Use a fresh report path and a disposable verifier. The runner mutates one AST node at a time in a temporary copy, checks the original unit baseline first, uses isolated subprocesses and records outcomes after every mutant. Import/discovery failures and timeouts are distinct from killed mutants. The observed score excludes invalid/timeout mutants and is not a release pass when the campaign is partial or contains unresolved cases. The full-scope acceptance gate requires at least 95% kills over the entire enumerated population, zero invalid/timeouts, exact baseline test identity and no skipped/expected-failure tests. Partial runs cannot pass even when all selected mutants are killed. All survivors remain visible and require review. Network denial inside the worker is defense in depth, not a sandbox; isolate the verifier from production credentials and network access, including child processes. 


## Coverage-guided fuzzing (Atheris / libFuzzer)

The optional native engine is separate from deterministic mutation fuzzing.
Use an isolated Linux verifier and a Python version for which the selected
Atheris release supplies a compatible wheel; verify installation compatibility
before execution. No wheel is installed automatically.

    python -m pip install -e '.[fuzz-test]'
    python quality-tests/fuzz_corpus.py artifacts/fuzz-corpus
    mkdir -p artifacts/fuzz-crashes
    python quality-tests/fuzz_coverage.py artifacts/fuzz-corpus -max_len=4097 -max_total_time=3600 -timeout=5 -rss_limit_mb=1024 -artifact_prefix=artifacts/fuzz-crashes/

The first byte selects JSON, ANAF header, ZIP, payment evidence or fiscal
preflight; the remaining bytes are the payload. Atheris instruments Python
imports and the target and feeds coverage information back to libFuzzer.
All targets use the same semantic invariants as the deterministic campaign.
The engine can grow the corpus. Preserve engine version, exact SDK commit,
Python version, corpus and crash artifacts. Replay a crash with:

    python quality-tests/fuzz_coverage.py artifacts/fuzz-crashes/crash-REPLACE_WITH_ACTUAL_DIGEST

A finite time budget is an execution limit, not a claim of complete coverage.
The engine's per-input timeout and RSS limit complement, but do not replace,
OS-level process and resource isolation. Do not run against live provider
endpoints or production data. Verify Atheris installation and preserve instrumentation and crash replay evidence.

## Line and branch coverage

    python -m pip install -e '.[quality-test]'
    python quality-tests/coverage_runner.py --output artifacts/coverage-full --include-properties

The local acceptance gate is 95% line coverage per module, 95% branch coverage per module and 95% branch coverage for designated financial/security-critical modules. These are engineering targets, not measured results. The report inventories every Python source module, missing lines and branch arcs, source hashes and test status. Empty, skipped, failed or missing-module runs cannot pass. The HTML and JSON reports are written to a fresh output directory. Subprocess-only and PostgreSQL fixture coverage require separate collection; this gate measures in-process Python source only, not native dependencies or provider systems.

## Local synthetic performance campaigns (Linux)

    python quality-tests/performance_runner.py --profile load --output artifacts/load
    python quality-tests/performance_runner.py --profile stress --output artifacts/stress
    python quality-tests/performance_runner.py --profile endurance --output artifacts/endurance-24h

Load defaults to 300 seconds, 4 worker processes, 100 aggregate operations/s. Stress defaults to 300 seconds, 4 closed-loop workers at saturation; repeat with different worker counts and retain each report separately to build a capacity curve. Endurance defaults to a continuous 86400 seconds, 2 workers and 25 aggregate operations/s. All are synthetic workload profiles; calibrate against the verifier and business SLOs. Every operation checks a semantic invariant: exact payment evidence, wrong deposit hold, accepted fiscal submission, uncertain fiscal POST without repeat, UBL economics, archive/JSON integrity, scoped encryption or audit chain. Fixed-size latency histograms, per-worker RSS samples, first/last post-warmup windows, source hashes, watchdog and checkpointed reports are included. The default gate uses a p99 upper bucket <=100 ms, zero invariant failures, at least 99% of requested paced throughput and <=64 MiB sampled post-warmup RSS growth per worker. These are acceptance gates, not measured performance. Use OS-level CPU/memory/network isolation; in-process socket denial and sampled RSS watchdog are not hard resource containment. No real network or PostgreSQL transactions are exercised by these campaigns. PostgreSQL contention, sustained database load and external-provider latency require separately scoped tests.
