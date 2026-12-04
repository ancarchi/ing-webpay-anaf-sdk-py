# Architecture and production-safety boundaries

This is a **library**, not a payment processor, accounting application or invoicing intermediary.

## Responsibilities

| SDK supplies | Integrating host supplies |
| --- | --- |
| ING/ANAF HTTP clients and conservative response interpretation | Licensed merchant permissions, authorized provider credentials and network policies |
| Write-ahead and replay-safe orchestrator contracts | ACID transactions, durable archiving, lease fencing and uniqueness across processes |
| Crypto primitives and ciphertext envelopes | KMS/secret rotation, tenant authorization, secret expiry and access logging |
| Evidence reconciliation and official signature-verifier interface | Independent cryptographic trust-chain verifier and exact signed XML claim extraction |
| Fiscal identity, UBL, numbering, deadline and credit-note helpers | Authenticated order/buyer/tax inputs, applicable tax policy and atomic counters/reservations |
| Refund recovery, recurring orchestration and encrypted local archives | Merchant permissions, independently authenticated settlement data, consent, transactional stores and protected filesystem |
| HMAC audit calculations | Append-only transactional audit sink and incident operations |

## Data flow

~~~mermaid
flowchart TD
    A["Host authorized request"] --> B["Host ACID reservation, immutable facts and audit"]
    B --> C["SDK orchestrator"]
    C --> P["ING WebPay / ANAF SPV authorized transport"]
    P --> R["SDK checks and evidence reconciliation"]
    R --> B
    B --> D{"Verified and committed?"}
    D -->|Yes| E["Host applies domain-specific decision"]
    D -->|No or uncertain| F["Hold / reconcile / manual review"]
~~~

**Do not couple payments and invoices into an implicit workflow.** Whether or when an invoice follows a payment depends on the consuming application's legal and commercial rules.

## Fail-closed invariants

1. No bank return URL grants payment authority. Use original order/amount/currency and authenticated settlement evidence; absence of deposits is not proof of settlement.
2. Reserve an outgoing fiscal operation, archive exact XML and commit before posting. Timeout is uncertain, not definitively unsent.
3. Reclaimed worker lease must never repeat an unknown fiscal POST.
4. Re-sending an uncertain fiscal document requires the explicit supported risk-accepted workflow and an independently authenticated second approver.
5. An ANAF ZIP digest is integrity evidence, **not** a verified official signature. Production authenticity needs a separately audited trust chain and signed document identity.
6. Store credentials, raw fiscal personal data and payment bindings only on trusted servers with relevant segregation and encryption.
7. A returned checkout URL and provider order must be exactly the validated, durably committed receipt. Reconciliation must never register a second order or downgrade prior verified payment evidence.
8. Refund acceptance is distinct from settlement. Recover lost responses only from an original durable dispatch and independent evidence; never resend merely because a receipt is missing.
9. Credit-note and refund reservations consume cumulative available balance, including unresolved reservations. Fiscal preflight produces a candidate, not legal issuance approval.
10. A bank archive or manual fiscal decision is not independent proof of settlement or official signature authenticity.

## Verification levels

- **Offline:** synthetic provider responses, regression, generated, fuzz, coverage, mutation and performance checks.
- **Packaged consumer:** wheel and sdist integrity, installed imports and dependency review.
- **PostgreSQL:** disposable transaction and concurrency fixtures; not a production adapter certification.
- **Provider:** separately authorized interoperability, official signature trust and consuming-application acceptance.

See [Feature reference](FEATURES.md), [Integration](INTEGRATION.md) and [Security & verification](SECURITY-AND-VERIFICATION.md).

## Python transport

Public functions use snake_case and wire records retain their provider field names. The asynchronous `HttpTransport` protocol supplies bounded bytes and fixed-origin clients. The concrete httpx transport requests identity encoding, rejects redirects and checks response size before processing. Deadlines use a monotonic bounded await; a cancellation-resistant injected adapter can still complete external work, but its late result cannot resume the initial workflow. The host must reconcile uncertain operations.
