# Security and functional verification

**Experimental SDK — offline verification available; not production-certified.** Verification is scoped to the tested source, environment and fixtures.

## Acceptance boundaries

| Boundary | Required invariant |
| --- | --- |
| Direct transport | Fixed provider origin; explicit merchant permissions; HTTPS; no redirects, ambient credentials or unbounded response; late replies discarded |
| Payments | Authenticated original order identity, exact amount, currency and deposit; durable evidence before entitlement |
| Checkout | Atomic live key reservation, exact durable returned URL and provider identifier; unknown registration cannot be replayed blindly |
| Capture, recurring and refund | Authorized one-use markers, valid consent and lease, cumulative cap; acceptance not settlement; independent recovery |
| Fiscal submission | Immutable issuer/route/XML digest, exact archive readback and call-start before POST; uncertain state cannot be treated as unsent |
| OAuth | Browser-bound one-use state, protected tenant/issuer token custody, rotation lease and conditional commit; unresolved exchange remains held |
| Fiscal identity | Exact returned CUI, explicit VAT/inactivity flags, no invented EUID; authenticated buyer binding and order/pricing revision |
| Fiscal recovery | Exact original receipt binding, fenced states, distinct operators and single-use risk approval |
| Archive and audit | Bounded ZIP inspection, encryption and authenticated readback; independent official trust/claims ports; trusted external audit checkpoint |
| Distribution | No credentials, proprietary application code, production fixtures, unreviewed dependencies or unauthorized registry publication |

## Offline evidence gates

| Gate | Required evidence |
| --- | --- |
| Unit tests | Complete test inventory and identities; no hidden skips |
| Coverage | At least 95% lines and branches per applicable module |
| Property and fuzz | Reproducible inputs; no unresolved invariant failures |
| Mutation | Full enumerated population, at least 95% kills, zero invalid/timeouts |
| PostgreSQL | 35 synthetic transaction and recovery scenario families |
| Load, stress, endurance | Calibrated isolated workloads; continuous 24h endurance; no invariant failure |
| Distribution | Reviewed locks, advisories, licenses, SBOM, reproducible builds and installed-consumer evidence |
| Independent security | Authorized independent review and remediation evidence |

## Offline verification summary

| Measurement | Result |
| --- | --- |
| Full mutation campaign | 5,138/5,349 killed (96.06%); 211 survivors; zero invalid/timeouts; PASS |
| Continuous endurance | 86,400.39 seconds; 2,160,000 synthetic operations; 25 ops/s; zero errors; PASS |
| Endurance P99 upper bound | 2 ms |
| Post-warmup RSS growth | 0 bytes per worker (sampled) |
| Post-warmup P99 ratios | 1.0 per worker |

The mutation and endurance measurements describe the tested v0.1.0 implementation. They are maintainer-reported offline results, not independent attestations or live provider benchmarks. Other gate evidence and distribution acceptance must be evaluated for the intended release artifact. Independent penetration testing is not certified.

## Independent review mandate

The reviewer must inventory exported functions and test authorization, scope isolation, monetary evidence, duplicate dispatch, stale leases, unknown outcomes, malformed runtime types, arithmetic, canonicalization, redirects, strict JSON/XML, ZIP contents, key custody, replay, archive integrity and signed audit evidence. Use isolated synthetic fixtures and local services; do not probe live providers. Require reproducible regressions and retain TDD, adversarial, QA, use-case, edge-case, evaluation and end-to-end evidence. Resolve critical and high findings before offline acceptance.

## Application-launch responsibilities (not offline blockers)

Do not activate ING or enroll ANAF, request live tokens, issue actual invoices, move money or publish to PyPI during offline verification. At authorized application launch, the consumer supplies merchant rights, actual certificate/OAuth configuration, durable application-specific database adapters, official signature trust profile and verified signed-claims extraction, and applicable fiscal policy. The SDK is not a payment processor or a legal tax certification service. No unsupported provider refund endpoint or official signature implementation is invented.


## Unified local acceptance procedure

scripts/local_acceptance.py coordinates explicit selected stages and preserves
commit-bound logs and gate status in a fresh external evidence directory.
Without --execute it emits a plan only (read-only Git checks).
A selected stage failure stops the campaign; omitted stages remain not_run.
A passing subset cannot set allAutomatedPassed. Even a full automated pass
cannot set releaseAccepted: independent evidence and reviewer sign-off remain.

Example, plan-only:

    python scripts/local_acceptance.py --commit FULL_SHA --output NEW_OUTPUT --stage privacy --stage unit --stage coverage

Add --execute only after authorizing execution and preparing the reviewed
local interpreter/dependencies. PostgreSQL requires --allow-disposable-postgres
and explicit disposable database settings with a local Unix socket. The
endurance stage requires --allow-24h-endurance. Distribution requires reviewed
build/runtime locks and wheelhouse paths. Run under OS-level isolation with
no production credentials; subprocess scripts are not a security sandbox.
Use separate output directories for follow-up campaigns, preserving the
exact same reviewed commit and environment. The coordinator does not merge
or accept evidence from different commits, and does not automatically certify
external security, advisory, legal or production-provider evidence.

Fuzz campaigns require valid positive controls before mutation; ZIP seed timestamps are fixed for replay. Endurance requires comparable post-warm full windows with at least 100 observations per window in each worker, and a last/first p99 upper-bound ratio no greater than the configured default 2.0. Short final windows are excluded. These thresholds are engineering gates, not measured performance. PostgreSQL fixture reset is restricted to a local Unix socket and refuses unexpected public relations.

Unit acceptance uses `scripts/strict_unit.py` and validates a complete nonempty unique discovered/executed test-ID inventory, matching test source hashes, zero skipped/expected-failure/unexpected-success cases and literal pass. Coverage also rejects expected failures. PostgreSQL fixture reset uses RESTRICT rather than CASCADE, so unexpected dependencies fail instead of being dropped.
