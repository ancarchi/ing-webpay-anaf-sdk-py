# Host ACID persistence: integration guide

**Scope:** this guide describes how to implement the SDK's persistence ports. It does not bundle production migrations or a consuming application's schema. Optional PostgreSQL test dependencies and isolated synthetic fixtures are included. Namespace and method references below follow the Python API.

## Why host storage is mandatory

Python locks and in-memory dictionaries cannot protect retries across multiple processes or server restarts. Calls involving money or fiscal documents require atomic persistence, durability and access control enforced by the application's database.

## Suggested integration mapping

| Port / operation | Required host guarantee | Adversarial acceptance example |
| --- | --- | --- |
| `IngPaymentInitiation.PaymentInitiationStore.reserve` | One live payable claim per logical order key, enforced by database unique index | Two concurrent workers cannot both create a payable bank order |
| `PaymentInitiationStore.complete/close` | Compare-and-set on attempt, expected state and immutable monetary facts | Stale callback cannot close the new attempt |
| `IngRenewalPeriod` | Unique tenant/subscription/period reservation, immutable economic fingerprint | Two renewal requests cannot debit the same period twice |
| `IngRecurringCharges` | Exclusive due-job claims, consent recheck before POST, lease ownership | Revoked consent blocks new charge |
| `PaymentSafety.PaymentVerifier` | Exact merchant/environment/economic binding and monotonic payment evidence | Foreign binding and contradictory status cannot downgrade verified evidence |
| `IngCombinedEvidence` | Durable single-use capture marker and exact independent deposit evidence | Lost receipt cannot trigger another capture |
| `IngRefundLifecycle` / `IngRefundSettlement` | Cumulative reservation, immutable dispatch and unique independent settlement reference | Concurrent refund cap and lost-response recovery without redispatch |
| `IngBankEvidenceArchive` | Create-only exact manifest and independent content uniqueness | Different command cannot admit same bytes twice |
| `ANAFSubmission.FiscalSubmissionStore` | Immutable XML digest and write-ahead `PREPARED` → `CALL_STARTED` state committed before HTTP POST | Crash after POST remains uncertain and is not retried |
| `ANAFOAuthRotation` / `ANAFIssuerCredentials` | Tenant/issuer isolation, encrypted token custody, transactional CAS and refresh lease | Two refresh workers do not overwrite a newer refresh token |
| `ANAFRetryApproval` | Distinct authenticated actors, expiry and single-use approval | Requesting operator cannot approve own risky retry |
| `FinancialAudit` | Append-only ordered events committed with the operation they describe | Rolled-back operation cannot leave an apparently committed audit event |
| `ANAFSubmissionWorker` | Lease claim and dispatch fence correlated with fiscal submission state | Expired worker cannot dispatch a second POST |
| `ANAFNumbering` / `ANAFReversal` | Atomic issuer/series/year counter and cumulative original-invoice credit cap | Concurrent credit reservations cannot exceed original gross |
| `ANAFManualReconciliation` / `ANAFOfficialEvidence` | Independent authority, exact revision and committed observation readback | Conflicting evidence or self-approval cannot finalize |

## Transaction pattern (illustrative, not executable migration)

1. Begin database transaction and authenticate actor/tenant.
2. Lock the relevant operation identity or use an application-owned uniqueness constraint.
3. Validate the immutable amount, invoice hash, issuer, version and source references.
4. Insert or conditionally update exactly one operation, then append audit evidence **in the same transaction**.
5. Commit before any external non-idempotent POST.
6. Make the network call once; persist authenticated receipts using fenced compare-and-set updates.
7. On a timeout or crash after call-start, leave the state uncertain and enter read-only reconciliation or explicit manual risk review.

The interface methods alone do **not** guarantee correct transactions; application implementers must demonstrate the required constraints, atomicity and crash behavior in their own stores.

## PostgreSQL 18 reference fixtures

The isolated [PostgreSQL suite](../integration-tests/postgres/README.md) covers 35 synthetic transaction and recovery scenario families. It is not a production migration or a universal persistence library.

## Additional test matrix for consuming applications

- Same operation requested concurrently by separate Python processes.
- Worker crash before reservation commit, after commit/before POST, and after POST/before receipt persistence.
- Stale lease and out-of-order callback interleavings.
- Bank uncertain outcomes, missing deposit amount, status replay and conflicting original order.
- Fiscal late receipts, retry approvals, duplicated upload indices and audit-write failures.
- OAuth token refresh races and tenant/issuer crossing.
- Verification with the exact database version used by the integrator.

**The integration fixture suite tests selected contracts only; the consuming application's actual schema, deployment, credentials and recovery logic must still pass separate tests.** See [INTEGRATION.md](INTEGRATION.md).

## Audit checkpoints and serialization compatibility

The complete-chain verifier requires a separately trusted checkpoint containing the final sequence and digest. Reading both the event list and its checkpoint from the same potentially compromised database does not establish completeness. Store or attest the checkpoint independently, scope the audit key to the intended ledger, and verify its provenance before use. A linked-prefix verifier alone cannot detect deletion of the suffix.

The audit codec sorts ASCII field names by code-unit order rather than locale collation. Existing experimental digests containing differently ordered field names may not verify under this codec. Preserve original audit commitments; use the matching codec for verification or an explicitly versioned new ledger.

Checkout reservation adapters must return `BoundPaymentSession` including the durable live key, amount and currency. The SDK independently validates the reservation identity before dispatch or reuse; do not derive those values from a new caller request. Stale cancellation requires a subsequent authenticated closed-state read before release.

The bank archive recovery catalog and ledger must provide complete inventories with monotonic revisions; the diagnostic checks both before and after inspection, not a global ACID snapshot. Bank archive candidates use canonical field ordering; existing experimental envelopes written with noncanonical metadata order must retain their original decoder during migration. Payment registration recovery must bind and record against the exact durable attempt revision and preserve prior verified evidence; operator authorization and ledger CAS belong to the host.

Recurring charge mutations carry the unique, non-reused holder for each batch invocation. Host stores must fence status settlement, rescheduling and review by the live lease and exact provider identity. A call-start receipt may attach after the original lease time only if the immutable attempt still belongs to that holder and has not been superseded; never reclaim an unresolved debit as reserved. Stale workers cannot overwrite a successor claim.

Fiscal submission adapters must persist and return both `standard` and `b2c` as immutable identity fields alongside the issuer and XML digest. Do not infer these from a replayed caller request. For any existing experimental records without these fields, migrate only from authenticated original request metadata; otherwise hold for review. OAuth pending-state hashes bind the registered client and redirect URI; expire old pending states and initiate a fresh authorization when authorized at launch.

`IngCombinedEvidence.ensure_authorized_capture` requires an atomic, permanently single-use call-start marker keyed to the original account, bank order and full economics, plus current authorization. Its read-only reconciliation may verify a previously captured order; do not infer capture from acknowledgement or repeat an unresolved POST. The host atomically binds authenticated evidence to its original immutable order and appends audit. Partial captures are not supported by this full-capture composition.

## Cumulative fiscal credit reservations

Use `ANAFReversal.reserve_fiscal_credit_note` before issuing a credit note. The caller supplies an authenticated immutable original invoice snapshot; the port compares its regenerated XML digest and all original facts with the authoritative stored source. The reservation must atomically enforce unique issuer/note number and the remaining gross balance across all issued and outstanding credits. Include preexisting credits before enabling this workflow. Do not release uncertain reservations on expiry; exact replays return the same identity, conflicting replays fail closed. The returned XML is only a reserved candidate, not an issued invoice or ANAF acknowledgement. The consuming application must issue idempotently against that identity and separately enforce applicable line-level and VAT allocation constraints. No bank refund is implied.

### Bank evidence admission

`IngBankEvidenceArchive.admit_bank_evidence` requires an authenticated actor/account intake authorization, verifies encrypted original custody and then registers the exact manifest. Implement `BankEvidenceManifestStore.register` as atomic create-only or exact replay, unique by account scope and command, comparing every candidate field. Also enforce uniqueness of account scope, source kind and original byte digest; a different command for the same source content is a conflict. Return the committed candidate, not the request blindly. Never replace a conflicting row. Archive and DB are separate durability systems: an interrupted acknowledgement may leave an unlinked encrypted original, which must be preserved and audited via the existing recovery inventory. No result authorizes settlement, authenticity or deletion.

For cumulative reservations, acquire the relevant lock before reading the current aggregate. In PostgreSQL, use READ COMMITTED with a separate post-lock query, or a demonstrably equivalent serialization strategy with transaction retry before external dispatch. A fixed stale snapshot behind a lock does not by itself protect a balance. Never retry an external call on a database serialization error.

The fixed-host ING status transport snapshots its environment, account scope and credential resolver at creation, and each request identity before awaiting credentials. Construct a new transport for a different account or environment; do not retarget an existing instance. Credential resolvers must remain scoped to that configured account.

`PaymentSafety.PaymentVerifier` passes provider, environment and account scope explicitly to `evidence.record` alongside the complete economic binding. The host writer must compare all of those fields atomically against the original durable binding before returning recorded/replayed; a scope or environment conflict must not be acknowledged. Existing writers must enforce this check rather than ignoring the additional fields.

`ANAFOfficialEvidence.VerifiedFiscalEvidenceStore.read` is mandatory after a recorded/replayed acknowledgement. Retrieve the committed immutable observation by original issuer, upload index and document identity, with exact download ID and archive digest. Never synthesize a readback from request parameters. Missing, unavailable or contradictory evidence remains HOLD, even after a successful trusted signature check.

`IngRefundLifecycle.execute_authorized_refund` snapshots the authorized refund identity and economics before the first asynchronous call. Its refund IDs and original order IDs must be actual strings. If review persistence fails after dispatch, the already committed execution marker must continue to prohibit another dispatch. A `manual_review` result is not authorization to retry. This lifecycle is only for a transport with a contractually supported completed-refund receipt; acceptance-only transports use `IngRefundSettlement`.

`IngRefundSettlement.reconcile_unknown_refund_settlement` is an independent read-only recovery path for a durably dispatched refund with a lost/unknown response, not a retry. The host must supply the original immutable dispatch attempt ID and revision (never merely a reserved refund), and the authenticated source must independently correlate the exact attempt, account, environment, order, amount, currency and settlement reference. A newly recovered provider reference is permitted only if the prior one was absent. A conflicting prior reference is rejected. The transactional writer must compare all original identity fields, fence the attempt/revision, enforce settlement-reference uniqueness, retain the original execution marker and append audit atomically. Unknown or uncommitted evidence stays in manual review. No live bank settlement source is bundled.

`IngPaymentInitiation.initiate_payment_session` captures the original request and the provider checkout receipt before asynchronous persistence. A returned checkout ID and URL must be the same values that passed URL validation and were committed. Host callback closures must still bind the actual bank request to the original immutable order and economics; a callback that reads mutable application state is not a valid transport binding.
