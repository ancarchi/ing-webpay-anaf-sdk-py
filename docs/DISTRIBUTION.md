# SDK distribution and public release

The Python package is experimental, independently maintained and not published to PyPI. The reusable library and its provider activation are separate. Source availability is not package-release acceptance.

## Required offline distribution verification

After explicit authorization to execute local checks:

1. Freeze the exact reviewed source commit, enumerate included paths, and inspect source ownership and privacy. Reject unreviewed files, unsafe paths, symlinks and credentials. Run the repository privacy gate.
2. Resolve and lock the runtime/build/verification dependency sets for each supported Python/platform combination. Review hashes, origin, license and advisories before installation.
3. Build wheel and sdist in clean isolated environments from reviewed source and preapproved build dependencies. Use no production credentials. Check both archives against an explicit reviewed file inventory, including LICENSE and NOTICE.
4. Repeat independent builds with fixed interpreter, dependency versions and SOURCE_DATE_EPOCH. Record raw archive hashes and normalized member manifests. Any non-reproducibility must be investigated, not hidden.
5. Install the wheel into a fresh consumer environment with the reviewed dependencies; verify root imports, 39 public namespace aliases, asynchronous transport injection and synthetic examples without using the checkout or PYTHONPATH. Inspect sdist build/install separately.
6. Collect package metadata, dependency SBOMs, license/notice texts, advisory results, complete local acceptance reports and a provenance manifest. Review them before distributing artifacts.

Distribution acceptance requires artifact inspection, independent reproducible builds and installed-consumer verification. No PyPI publication automation or credentials are provided. Never distribute private evidence, credentials, personal data or proprietary application logic.

## License and deployment

Review Apache-2.0 source notices and actual dependency license obligations. An automated license inventory does not constitute legal clearance. Provider activation, trust material, merchant permissions and consuming application persistence remain deployment responsibilities.


## Explicit distribution inventory and inspection

MANIFEST.in limits the source distribution to reusable source and packaging
materials; verification fixtures, scripts, reports and documentation remain
in the reviewed source repository, not the distributable package.
The build backend requirement includes setuptools support for PEP 639
license metadata and license-file placement. Resolve exact versions before
building; do not assume this lower bound is a lock.

After two independently prepared builds, use:

    python scripts/verify_distribution.py --wheel-a BUILD_A.whl --sdist-a BUILD_A.tar.gz --wheel-b BUILD_B.whl --sdist-b BUILD_B.tar.gz --output artifacts/distribution.json

The verifier checks an explicit reviewed package-source inventory, bounds
archive inputs, rejects unsafe entries, compares exact source and license
bytes, checks wheel RECORD, metadata and package root, and compares raw
archive and normalized member hashes. It never extracts or executes files.
The generated-metadata allowlist targets the declared setuptools layout;
unexpected layout changes require review, not automatic allowlisting.
Distinct paths alone do not prove independent builds. Preserve independent
build provenance, lockfiles, SOURCE_DATE_EPOCH, installed-consumer evidence
and exact metadata comparison evidence.

Run the inspection against the actual artifacts intended for distribution.

## Clean independent build and installed-consumer gate

scripts/clean_build.py exports only the explicit package inventory from a pinned clean Git commit, creates independent temporary build environments, installs reviewed hash-locked build wheels offline, runs two builds, verifies their raw and member integrity, and installs both wheels in separate runtime-locked virtual environments. It runs a synthetic installed-consumer probe covering all 39 aliases and selected callable symbols and payment/fiscal response behavior. Use the exact reviewed wheelhouse containing both build and runtime lock artifacts, a fresh output path outside the checkout, and OS-level network isolation. The build lock includes the build frontend and wheel in addition to the backend. The interpreter-bundled pip bootstrap is not hash-locked by this script; review it separately. The runner installs each sdist directly in a fresh environment containing reviewed build and runtime locks, and runs the same installed-consumer probe. The artifact inspector compares parsed PEP 508 requirement names, extras, specifiers and markers with the currently unconditional pyproject roots and explicit extra markers. It also verifies license metadata. Build tools remain installed in the sdist consumer; wheel consumers remain runtime-only apart from bootstrap. The gate rejects shared dependency conflicts and incompatible target locks. The inspection interpreter must contain the reviewed packaging dependency from the build lock. 

    python scripts/clean_build.py --commit FULL_SHA --build-lock BUILD_LOCK --runtime-lock RUNTIME_LOCK --wheelhouse WHEELHOUSE --output NEW_OUTPUT
