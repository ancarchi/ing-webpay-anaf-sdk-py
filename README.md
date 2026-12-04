# ING WebPay & ANAF e-Factura SDK for Python

[![Version: 0.1.0](https://img.shields.io/badge/version-0.1.0-blue)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue)](LICENSE)
[![Python >=3.11](https://img.shields.io/badge/Python-%3E%3D3.11-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Status: Experimental](https://img.shields.io/badge/status-experimental-yellow)](docs/SECURITY-AND-VERIFICATION.md)

An independent, server-side Python SDK for direct **ING WebPay** online card payments and **Romania's ANAF e-Factura / SPV** electronic invoicing. Integrate checkout, recurring billing, invoice and credit-note workflows, and durable financial reconciliation without adopting a web framework, ORM or database schema.

> **Experimental v0.1.0.** Available from source; not published to PyPI or production-certified. API compatibility may change. The SDK is independent of ING Bank and ANAF. Production use requires independently reviewed integration, provider authorization and applicable fiscal validation.

**Documentation:** [Feature reference](docs/FEATURES.md) · [Integration](docs/INTEGRATION.md) · [Architecture](docs/ARCHITECTURE.md) · [ACID ports](docs/ACID-PORTS.md) · [Security & verification](docs/SECURITY-AND-VERIFICATION.md) · [Supply chain](docs/SUPPLY-CHAIN.md) · [Distribution](docs/DISTRIBUTION.md)

## Why use this SDK?

- **Bank payment evidence is not a redirect:** ING results are matched against the original order, amount and currency; unknown results require reconciliation before fulfillment.
- **An ANAF HTTP response is not invoice evidence:** submission IDs, official SPV messages, immutable XML, archive integrity and separately trusted signature checks have distinct roles.
- **Concurrent workers need durable decisions:** reusable orchestration contracts cover write-ahead attempts, lease ownership, conditional updates, token refresh rotation and risk-accepted retries.
- **Recover uncertain operations without blind retries:** read-only registration recovery, full-capture reconciliation, independent refund settlement (including lost acknowledgements), fiscal late receipts and two-operator manual reconciliation.
- **Fiscal identity and money are explicit:** CUI validation, company lookup, ONRC registration-number parsing, explicit EUID, buyer snapshots, decimal line rounding for non-VAT UBL, VAT-aware UBL, cumulative credit reservations, numbering and policy-driven deadlines.
- **Sensitive references stay server-side:** account-scoped encryption, independent keyed fingerprints, issuer-scoped token custody and authenticated audit checkpoints are reusable primitives; the application must provide keys, persistent stores and operational controls.

These are safeguards **when correctly integrated with transactional host persistence and authorized provider transport**, not unconditional guarantees against duplicate payments or invoice submissions.

## Installation

Python 3.11 or later. Install from source:

~~~bash
git clone https://github.com/ancarchi/ing-webpay-anaf-sdk-py.git
cd ing-webpay-anaf-sdk-py
~~~

~~~bash
python -m venv .venv
source .venv/bin/activate
python -m pip install .
~~~

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. For contributor installations use `python -m pip install -e '.[quality-test]'`. For reproducible deployments resolve and review the exact dependency lock first; see [Supply chain](docs/SUPPLY-CHAIN.md).

## Quick start — offline

~~~python
from ing_anaf_sdk import ANAFIdentity, IngStates

print(ANAFIdentity.normalize_cui("RO12345674"))
print(IngStates.classify_payment_outcome(42))  # pending
~~~

These pure functions do not contact providers. A status classification is not settlement authority.

### Configure an ING client (no payment initiated)

~~~python
from ing_anaf_sdk import IngWebPay
import os

client = IngWebPay.create_ing_webpay_client(
    IngWebPay.IngConfig(
        os.environ["ING_API_USER"],
        os.environ["ING_API_PASSWORD"],
    )
)
~~~

Keep configuration on the server and use authorized merchant credentials. See [Integration](docs/INTEGRATION.md) for a runnable synthetic transport example and provider capability requirements.

### Build a synthetic non-VAT UBL invoice (no submission)

~~~python
from ing_anaf_sdk import ANAFUBL

document = ANAFUBL.build_cius_xml({
    "kind": "invoice",
    "number": "INV-0001",
    "issueDate": "2026-11-23",
    "dueDate": "2026-12-07",
    "supplier": {
        "name": "Synthetic Supplier SRL", "taxId": "12345674",
        "tradeRegister": "J12/345/2026",
        "street": "Example Street 1", "city": "Cluj-Napoca",
        "county": "CJ", "country": "RO",
    },
    "client": {
        "name": "Synthetic Buyer SRL", "taxId": "87654329",
        "street": "Example Street 2", "city": "Sector 1",
        "county": "B", "country": "RO",
    },
    "lines": [{"name": "Example service", "quantity": 1, "unitPrice": 100}],
    "currency": "RON",
    "vatExemptionNote": "Illustrative only; verify the applicable legal basis.",
})

print(document["standard"], len(document["xml"]))
~~~

Use `ANAFUBL.build_cius_xml` for the non-VAT profile and `ANAFVatUBL.create_invoice_ubl` for VAT-aware documents. These fictional invoice fields are not suitable for actual fiscal issuance. Validate the applicable fiscal profile, source facts and exact XML before submission. See the [function catalog](docs/FEATURES.md#detailed-function-and-method-catalog).

## Architecture & production safety

~~~mermaid
flowchart TD
    A["Authorized host application"] --> D["Host ACID store and append-only audit"]
    D --> P["SDK payment / fiscal orchestrators"]
    P --> I["ING WebPay client"]
    P --> F["ANAF SPV client"]
    I --> E["Authenticated evidence and reconciliation"]
    F --> E
    E --> D
    D --> G["Host decides paid / fiscal document verified"]
~~~

The payment and fiscal submission lifecycles are **independent**: no automatic bank-payment-to-invoice workflow, accounting ledger or database schema is bundled. The host is responsible for multi-process uniqueness, atomic transitions, lease enforcement, access control, incident review and correct tax treatment.

Official fiscal signature verification requires a separate trusted verifier; a ZIP hash or HTTP `200` response is insufficient. Unknown POST outcomes must **not** be retried blindly. See [Architecture](docs/ARCHITECTURE.md), [Integrator responsibilities](docs/INTEGRATION.md) and [ACID ports guide](docs/ACID-PORTS.md).

## Capability summary

| Area | Implemented primitives | What the host still supplies |
| --- | --- | --- |
| ING checkout and settlement | Hosted checkout, preauthorization, capture, reversal gating, exact order/economic matching, stale sessions and read-only recovery | Merchant permissions, transactional claims, independent evidence, fulfillment |
| Recurring billing | Card binding/unbinding, consent-gated charges, encrypted references, unique renewal periods and lease fencing | Consent lifecycle, account keys, scheduler and durable stores |
| Refunds and bank evidence | Authorized cumulative reservations, independent settlement, lost-response recovery, encrypted bank-source admission and inventory | Supported refund transport, authenticated settlement source and ACID ledger |
| ANAF e-Factura / SPV | OAuth authorization and rotation, issuer custody, B2B/B2C upload, status/messages/download, validation-before-upload, workers and reconciliation | Qualified authorization, production stores, operator permissions |
| Fiscal data and documents | CUI/CNP helpers, strict company address parsing, ONRC/EUID parsing, buyer preflight, decimal-rounded non-VAT and minor-unit VAT UBL, credit-note reservation, numbering, deadlines | Authenticated source records, fiscal policies, accounting and tax decisions |
| Security & audit | Bounded strict transports, encrypted write-once archive, ZIP inspection, signature/claims ports, HMAC audit chain and readback | KMS, transactional audit store, official trust-chain verifier, monitoring |

## API overview

| Export | Purpose |
| --- | --- |
| `IngWebPay` | Checkout, preauthorization, capture, reversal, and recurring card operations |
| `IngStates` | Conservative bank order-state classification |
| `PaymentSafety` | Fixed-host basic status transport, economic matcher, durable payment verification, stale sessions and read-only registration recovery |
| `IngExtendedStatus` | Extended bank status, deposited-amount and recurring-binding checks |
| `IngCombinedEvidence` | Independent basic/extended bank evidence and authorized full-capture orchestration with read-only recovery |
| `IngPaymentInitiation` | Write-ahead, idempotent checkout session orchestration |
| `IngRecurringCharges` | Consent-gated, persistent recurring-charge worker |
| `IngRenewalPeriod` | Exactly-one subscription period reservation and economic fingerprinting |
| `IngSecretVault` | Versioned AES-256-GCM payment binding encryption |
| `IngBankEvidenceArchive` | Encrypted bank-source quarantine, exact manifest admission/deduplication and read-only recovery inventory; never payment authority |
| `IngRefundLifecycle` | Authorized refund reservation and single-dispatch lifecycle; supported transport supplied by caller |
| `IngRefundSettlement` | Separates acceptance from independently verified settlement; recovers uncertain dispatches without resending |
| `ANAFEfactura` | Direct SPV upload, status, messages and archive download |
| `ANAFOAuth` | OAuth refresh token exchange |
| `ANAFOAuthAuthorization` | One-use, browser-bound Authorization Code flow |
| `ANAFOAuthRotation` | Durable refresh-token rotation with lease and compare-and-set semantics |
| `ANAFIssuerCredentials` | Tenant/issuer-scoped AES-256-GCM OAuth credential storage with key versions and CAS |
| `ANAFUBL` | Invoice/CreditNote XML generation for non-VAT issuers |
| `ANAFVatUBL` | VAT-aware invoice/credit-note XML and artifact hashing |
| `ANAFReversal` | Full/partial fiscal credit-note drafts and atomic cumulative credit reservations with explicit VAT constraints |
| `ANAFSubmission` | Immutable, content-addressed write-ahead upload ledger and validation-before-submission composition |
| `ANAFRetryApproval` | Two-operator authorization for risk-accepted fiscal resubmissions |
| `ANAFReaper` | Bounded, prevalidated batch reconciliation of expired fiscal attempts |
| `ANAFBuyer` | Fiscal buyer validation, encrypted personal identifiers, masked UI summaries |
| `ANAFSourcePreflight` | Compares confirmed order, buyer account binding, version, pricing and approved VAT profiles before emission |
| `ANAFUploadResponse` | Strict upload receipt interpretation |
| `ANAFStatusEvidence` | Upload-status and SPV message correlation |
| `ANAFArchiveEvidence` | Bounded response archive inspection, integrity and signature-verifier ports |
| `ANAFOfficialEvidence` | Read-only status, official SPV message, signature, signed document identity and audited evidence |
| `ANAFLateResponse` | Late authenticated upload receipts, fenced reconciliation, duplicate-risk incident handling |
| `ANAFSubmissionWorker` | Lease-bounded, explicitly enabled worker for prepared submissions |
| `FinancialAudit` | Deterministic HMAC-SHA256 event chain, verification and tamper detection |
| `ANAFValidation` | Official ANAF public XML validator |
| `ANAFNumbering` | Transactional invoice-number allocator |
| `ANAFIdentity` | Fiscal identifier normalization and validation |
| `ANAFCompany` | ANAF public company lookup; CUI matching, VAT/inactivity, registered office, ONRC number and explicit EUID |
| `ANAFDeadline` | Policy-driven calendar/business-day deadlines with explicit holiday data |
| `ANAFLocalArchive` | Encrypted create-only local fiscal artifact custody, directory identity checks and exact readback |
| `ANAFManualReconciliation` | Evidence-bound two-operator manual reconciliation, without resending or asserting official signature authenticity |

For the complete callable feature catalog, including factory methods, identity utilities, cryptography, status interpretation and reconciliation, see [Feature Reference — detailed function and method catalog](docs/FEATURES.md#detailed-function-and-method-catalog). For signatures, consult the Python type annotations and docstrings under `src/ing_anaf_sdk/`.

## Offline verification

~~~bash
python scripts/check_public_content.py
python -m unittest discover -s tests -v
~~~

The offline mutation gate passed with **5,138 of 5,349 mutants killed (96.06%)**, with zero invalid outcomes and timeouts. A continuous 24-hour synthetic endurance run completed 2,160,000 operations at 25 operations/s, zero errors, P99 upper bound 2 ms and no sampled post-warmup RSS growth. These are isolated results for the tested v0.1.0 candidate, not bank transactions, provider certification or production throughput guarantees. Independent security and distribution acceptance remain separate.

See [Security & verification](docs/SECURITY-AND-VERIFICATION.md), [Quality tests](quality-tests/README.md) and [PostgreSQL fixtures](integration-tests/postgres/README.md).

## Project layout

~~~text
src/ing_anaf_sdk/   Library and public namespaces
tests/              Offline unit and regression tests
quality-tests/      Property, fuzz, coverage, mutation and performance harnesses
integration-tests/  Synthetic PostgreSQL fixtures
scripts/            Verification and packaging tools
docs/               Integration and reference documentation
~~~

## Security, contribution and licensing

See [Changelog](CHANGELOG.md), [Security policy](SECURITY.md), [Contributing](CONTRIBUTING.md), [Support](SUPPORT.md) and [Code of conduct](CODE_OF_CONDUCT.md).

Licensed under [Apache-2.0](LICENSE); see [NOTICE](NOTICE). This project is not affiliated with, endorsed by, or operated by ING Bank or ANAF. The SDK is not a payment processor, accounting system or fiscal certification service.
