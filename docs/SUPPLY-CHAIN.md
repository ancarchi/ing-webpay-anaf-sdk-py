# Python supply chain controls

The current pyproject declares httpx and cryptography runtime requirements, setuptools build requirements, and opt-in PostgreSQL, quality and Atheris testing extras. These are version ranges, not a reproducible dependency lock. Do not claim zero vulnerabilities or verified license compliance before measuring the exact resolved environments.

## Required engineering controls

- Separate runtime, build and optional test dependency sets. Resolve for the supported Python versions and deployment platform. Record exact versions, hashes and source origin; avoid unreviewed indexes, VCS URLs and direct artifact downloads.
- Install reviewed hash-locked wheels where possible. Build dependencies and native libraries are part of the trust boundary; source builds need separate review. Use a clean isolated verifier without live provider credentials.
- Produce runtime-only and complete-development dependency advisory reports and CycloneDX SBOMs from exact resolved trees. Scan build tools and native dependency inventory where supported. Advisory database/network errors or absent evidence must not be interpreted as zero findings.
- Inventory license metadata, actual license/notice files and artifact provenance. Record missing texts and platform-specific packages explicitly; obtain reviewed original artifacts rather than assuming compliance.
- Compare independent clean wheel/sdist builds, inspect archive member inventories and install a clean consumer without repository imports.
- Pin verification tooling and review workflow actions. Run verification using reviewed tools in an isolated environment.

## Status

Verify dependency locks, advisories, SBOM, licenses, reproducible builds and independent security evidence before registry release. Optional Atheris wheels are platform/interpreter dependent. Dependency evidence must be verified for the intended distribution.


## Local tooling

scripts/lock_dependencies.py converts a pip resolution report into a
target-specific exact-version SHA-256 wheel lock. The resolver must run in
the intended clean interpreter/platform, with all dependencies included
(--ignore-installed), only wheels (--only-binary=:all:) and official PyPI.
Use --print-roots for each profile (runtime, build, postgres, quality, fuzz,
full); pass those requirements to pip's dry-run resolver with --report.
Review the report and then run the converter with --profile, --report and
a fresh --output directory. The converter rejects direct/yanked dependencies,
unapproved artifact origins, missing hashes and mismatched direct roots.
It is not a dependency resolver; review resolver evidence and root constraints.
The build profile covers the declared backend requirements, not every build
frontend or verification tool. Lock those separately.

Install only the reviewed lock using pip --require-hashes --no-deps from
an independently verified wheelhouse in a clean isolated target environment.
The lock is target-specific, not a universal multi-platform lock.
Run pip check and record the exact installation commands and wheel hashes.

scripts/dependency_evidence.py compares the lock with installed versions,
requires a complete matching pip-audit JSON report and exit status, inventories
license texts, and writes a CycloneDX component inventory. Supply explicit
bootstrap exclusions as exact name==version values; audit them separately.
The JSON report must contain the same distribution set and versions as the
lock. Missing/skipped results cannot pass. A zero-finding report is not a
security guarantee. The SBOM is an inventory, not a complete dependency graph.
License text hashes are inventory evidence, not legal clearance.

Dependency locking, advisory review and artifact acceptance must be performed for the intended distribution environment.
