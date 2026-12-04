# Feature Reference

This is the feature inventory of the Python SDK. It documents **implemented source and public contracts** rather than a proposed product. Use the capability tables for discovery and the detailed function and method catalog for API-level coverage. See [README](../README.md) for installation and basic examples.

## Support levels

- **Client — implemented:** HTTP client or pure function is implemented with synthetic test coverage. No certification or live production result is implied.
- **Orchestrator — implemented:** business process is implemented against host interfaces. You **must** supply durable and transactionally correct persistence, authorization and provider transport adapters.
- **Contract / gated:** an API boundary exists but the underlying external verification, permissions or supporting implementation is not supplied; success must remain blocked without it.

Python 3.11+ is supported. APIs remain experimental; actual financial or fiscal operations require independent integration acceptance.

## ING WebPay

| Functionality | Public export | Support level | Notes |
| --- | --- | --- | --- |
| Register hosted card checkout | `IngWebPay.create_ing_webpay_client().initiate` | Client — implemented | Merchant credentials; HTTPS callback and allowlisted hosted checkout |
| Preauthorize | `IngWebPay.create_ing_webpay_client().preauthorize` | Client — implemented | Merchant bank agreement controls eligibility |
| Capture a preauthorization | `IngWebPay.create_ing_webpay_client().capture` | Client — implemented | Do not blindly retry unknown bank results |
| Reverse a bank order | `IngWebPay.create_ing_webpay_client().reverse` | Client — implemented | **Not** a guarantee of unrestricted post-settlement refund |
| Read extended payment status | `IngWebPay.create_ing_webpay_client().status` | Client — implemented | Includes order, amount, currency and recurring IDs where provided |
| Check status codes | `IngStates` | Client — implemented | Unknown codes are not proof of payment |
| Match original payment amount and currency | `PaymentSafety` | Orchestrator — implemented | Raw authenticated status, evidence persistence |
| Verify additional recurring identifiers | `IngExtendedStatus` | Client — implemented | Binding ID, recurrence ID and client ID when expected |
| Reconcile deposited funds from two status endpoints | `IngCombinedEvidence` | Client — implemented | Extended status alone can omit deposited amount |
| Initiate exactly one payable checkout | `IngPaymentInitiation` | Orchestrator — implemented | Atomic reservations, no payable URL before durable completion |
| Reconcile stale sessions | `PaymentSafety` | Orchestrator — implemented | Never close an uncertain payment based on elapsed time alone |
| Bind a card / initiate recurring mandate | `IngWebPay.create_ing_webpay_client().initiate` | Client — implemented | Recurrence details supplied at registration |
| Charge a stored card | `IngWebPay.create_ing_webpay_client().charge_with_binding` | Client — implemented | Explicit merchant rights and prior customer consent required |
| Unbind a card | `IngWebPay.create_ing_webpay_client().unbind_card` | Client — implemented | Does not erase separate merchant records |
| Execute consent-gated recurring batches | `IngRecurringCharges` | Orchestrator — implemented | Claimed due jobs, status polling, uncertain charge review |
| Reserve one subscription renewal period | `IngRenewalPeriod` | Orchestrator — implemented | Uniqueness must be enforced by an ACID store across workers |
| Encrypt stored recurring binding references | `IngSecretVault` | Client — implemented | AES-256-GCM, scoped associated data, key-version rotation |
| Quarantine bank account statements and merchant reports | `IngBankEvidenceArchive` | Orchestrator — implemented | AES-256-GCM, independent HMAC index, authorized manifest admission; never payment proof |
| Track authorized refunds | `IngRefundLifecycle.execute_authorized_refund` | Orchestrator — implemented | Cumulative reservation, immutable identity, one-use execution marker; supported completed-refund transport required |
| Verify independent refund settlement | `IngRefundSettlement.dispatch_refund` / `reconcileRefundSettlement` | Orchestrator — implemented | Acceptance is not settlement; independent source and ACID store required |
| Recover lost refund response | `IngRefundSettlement.reconcile_unknown_refund_settlement` | Orchestrator — implemented | Durable original dispatch attempt, revision and independent exact correlation; no provider write or redispatch |
| Authorize and verify full capture | `IngCombinedEvidence.ensure_authorized_capture` | Orchestrator — implemented | One-use durable marker, exact preauthorization economics and independent deposit verification; no partial capture composition |
| Recover payment registration | `PaymentSafety.PaymentVerifier.reconcile_payment_registration` | Orchestrator — implemented | Durable receipt binding, read-only bank check, prior verified evidence preserved on contradiction |
| Admit bank evidence manifest | `IngBankEvidenceArchive.admit_bank_evidence` | Orchestrator — implemented | Exact archive readback, authorization, create-only manifest and content deduplication |
| Audit bank archive recovery | `IngBankEvidenceArchive.audit_bank_evidence_recovery` | Orchestrator — implemented | Versioned inventory of missing, corrupt, unlinked and temporary artifacts; no deletion |

## ANAF e-Factura / SPV

| Functionality | Public export | Support level | Notes |
| --- | --- | --- | --- |
| OAuth Authorization Code login | `ANAFOAuthAuthorization` | Orchestrator — implemented | One-use browser-bound state; qualified certificate flow depends on ANAF |
| Refresh OAuth tokens | `ANAFOAuth` | Client — implemented | Server-side credential handling |
| Rotate and persist refresh tokens | `ANAFOAuthRotation` | Orchestrator — implemented | Durable lease, CAS and encrypted credential storage |
| Store credentials for multiple issuers | `ANAFIssuerCredentials` | Orchestrator — implemented | AES-256-GCM, tenant/issuer binding, key versions and CAS storage port |
| Generate UBL Invoice / CreditNote (non-VAT issuer) | `ANAFUBL` | Client — implemented | Specific modeled fiscal profile, not universal |
| Generate VAT-aware UBL Invoice / CreditNote | `ANAFVatUBL` | Client — implemented | Mixed rates; validate against current official Schematron |
| Generate full or partial credit-note drafts | `ANAFReversal` | Client — implemented | Mixed-rate partial allocation is deliberately blocked |
| Reserve cumulative credit amount | `ANAFReversal.reserve_fiscal_credit_note` | Orchestrator — implemented | Original XML digest, issuer, exact economics, atomic cap over issued and unresolved credits; not issuance |
| Validate XML with ANAF public validator | `ANAFValidation` | Client — implemented | Different routes for Invoice and CreditNote |
| Upload Invoice / CreditNote to SPV | `ANAFEfactura` | Client — implemented | B2B and B2C; XML type determines standard |
| Classify upload acknowledgements | `ANAFUploadResponse` | Client — implemented | No accepted state without a valid root and upload index |
| Persist write-ahead outbound invoice attempt | `ANAFSubmission` | Orchestrator — implemented | Exact XML bytes, issuer, standard and B2B/B2C route archived before external POST |
| Validate exact XML before submission | `ANAFSubmission.validate_and_submit_fiscal_document` | Orchestrator — implemented | Trusted validator port, immutable XML and matching document standard |
| Compose OAuth exchange with durable rotation | `ANAFOAuthRotation.rotate_anaf_credentials` | Orchestrator — implemented | Actual refresh exchange behind lease and CAS; unknown outcome blocks replay |
| Check upload processing status | `ANAFEfactura` / `ANAFStatusEvidence` | Client — implemented | Read-only operation |
| Read / correlate official SPV message list | `ANAFEfactura` / `ANAFStatusEvidence` | Client — implemented | Exact upload index correlation |
| Download and archive ANAF response ZIP | `ANAFArchiveEvidence` | Orchestrator — implemented | Bounded inspection, CRC, expanded-size and local/central header checks, SHA-256 readback |
| Verify Ministry signature and trust chain | `ANAFArchiveEvidence.OfficialPackageVerifier` | Contract / gated | **No official signature-verifier implementation is bundled** |
| Request risk-accepted retry after uncertain POST | `ANAFRetryApproval` | Orchestrator — implemented | Never automatic; risk explicitly acknowledged |
| Require independent second operator approval | `ANAFRetryApproval` | Orchestrator — implemented | ACID store must enforce operator identity, expiry and single use |
| Reap expired fiscal attempts | `ANAFReaper` | Orchestrator — implemented | CALL_STARTED becomes uncertain; no blind retry |
| Reconcile authenticated late upload receipts | `ANAFLateResponse` | Orchestrator — implemented | Fenced same-XML reconciliation; closed attempts become incidents |
| Run bounded fiscal submission jobs | `ANAFSubmissionWorker` | Orchestrator — implemented | Kill switch; claims only prepared jobs with leases |
| Verify official fiscal document evidence | `ANAFOfficialEvidence` | Contract / gated | Exact SPV message, archive, official signature and signed XML claims required |
| Create and inspect HMAC audit chains | `FinancialAudit` | Client — implemented | Database must provide transactional, append-only commit guarantee |
| Allocate sequential invoice numbers | `ANAFNumbering` | Orchestrator — implemented | Unique atomic persistent counter required |
| Validate pre-payment fiscal buyer identity | `ANAFBuyer` | Client — implemented | Corporate CUI, optional individual CNP and structured address |
| Reconcile confirmed order, buyer account binding, prices, VAT profiles and totals | `ANAFSourcePreflight` | Client — implemented | Candidate and deterministic fingerprint only, NOT issuance approval |
| Encrypt sensitive buyer snapshots | `ANAFBuyer` | Client — implemented | AES-256-GCM scoped by account and document |
| Normalize CUI, CNP, national ID card, county and locality | `ANAFIdentity` | Client — implemented | Romanian identifier and structural validation, not identity authentication |
| Calculate fiscal deadlines | `ANAFDeadline.calculate_fiscal_due_date` | Client — implemented | Explicit calendar/business-day policy and holidays; no inferred statutory rule |
| Encrypt and archive fiscal artifacts locally | `ANAFLocalArchive.create_local_fiscal_archive` | Client — implemented | AES-256-GCM, private POSIX directory, atomic no-overwrite, readback |
| Manual fiscal reconciliation | `ANAFManualReconciliation` | Orchestrator — implemented | Independent operators, evidence-bound revision/expiry, atomic decision and audit; no resend or signature assertion |
| Public company-information lookup | `ANAFCompany` | Client — implemented | ANAF v9 `nrRegCom` retained as-is; structurally parsed legacy/new RC and explicitly provided EUID exposed separately; registered-office fields may be incomplete; no inferred EUID or ONRC legal identity certification; ANAF rate limits apply |

## Detailed function and method catalog

The capability tables above are a quick reference. This catalog maps the callable package surface to concrete behavior, including methods returned by factory functions. Symbols are relative to the package root; `().method` denotes a method on the factory result. Type-only interfaces define required consumer ports, not bundled implementations. Provider-facing functions require authorization; orchestration depends on the host guarantees in [INTEGRATION.md](INTEGRATION.md) and [ACID-PORTS.md](ACID-PORTS.md). The source and declarations remain authoritative for signatures.

### ING client and status utilities

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `IngWebPay.config_from_environment` | Read server-side configuration from an environment object; merchant capabilities remain explicit. |
| `IngWebPay.create_ing_webpay_client` | Construct a fixed-environment, injectable HTTP client; exposes read-only production and allowed_hosts properties. |
| `IngWebPay.create_ing_webpay_client().initiate` | Register an ordinary hosted checkout or a recurring-card mandate; validate amount, currency, order number, HTTPS return URL and returned bank-hosted checkout. |
| `IngWebPay.create_ing_webpay_client().preauthorize` | Register a preauthorized payment without a recurring mandate. |
| `IngWebPay.create_ing_webpay_client().capture` | Submit deposit.do for the specified bank order and optional minor-unit amount; acknowledgement is not independent capture evidence. |
| `IngWebPay.create_ing_webpay_client().reverse` | Request reverse.do only when the configured merchant capability is enabled; not a generic refund operation. |
| `IngWebPay.create_ing_webpay_client().status` | Read extended order status, amount, deposited amount, currency, masked card and binding/recurrence/client identifiers when supplied; reject conflicting aliases. |
| `IngWebPay.create_ing_webpay_client().charge_with_binding` | Request a recurring charge using an authorized card binding, recurrence identifier, order number and monetary facts. |
| `IngWebPay.create_ing_webpay_client().unbind_card` | Request bank-side removal of a stored card binding. |
| `IngWebPay.currency_from_code` | Translate supported numeric currency codes to their SDK currency labels. |
| `IngWebPay.format_ing_date` | Format a mandate date in UTC using the bank date representation. |
| `IngWebPay.mandate_end_date` | Calculate a mandate end-date candidate using the supplied year interval; host sets lawful mandate validity. |
| `IngStates.payment_verdict` | Classify the recognized authorized status as paid; this is a status-only helper, not settlement authority. |
| `IngStates.order_status_label` | Provide readable known status labels and an unknown fallback. |
| `IngStates.classify_payment_outcome` | Classify status into paid, failed or pending; unrecognized values remain pending. |

### Payment evidence, checkout and capture

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `PaymentSafety.BasicTransport.create_ing_webpay_status_transport` | Create merchant/account/environment-bound basic status transport with injectable credentials and fixed HTTPS endpoints. |
| `PaymentSafety.BasicTransport.create_ing_webpay_status_transport().read` | Read basic bank status for the exact order; bind scope and environment, limit body, reject redirects and normalize ambiguity. |
| `PaymentSafety.BasicStatus.create_ing_webpay_status_matcher` | Construct the independent basic-status matcher. |
| `PaymentSafety.BasicStatus.create_ing_webpay_status_matcher().match` | Compare the authenticated response with expected order, amount, currency and deposit facts; distinguish pending, mismatch and successful match. |
| `PaymentSafety.PaymentVerifier.create_provider_payment_verifier` | Compose durable binding reader, authenticated transport, matcher and atomic evidence writer. |
| `PaymentSafety.PaymentVerifier.create_provider_payment_verifier().verify` | Verify the original merchant-scoped binding and record exact payment evidence before returning verified. |
| `PaymentSafety.PaymentVerifier.reconcile_payment_registration` | Recover existing durable registration using a read-only verification path, revision-bound observations and contradiction audit; never register again. |
| `PaymentSafety.StaleSessions.reconcile_stale_attempts` | Bounded stale-session scan with provider state checks, optional cancellation/re-read, conditional release, escalation and alerts; supports abort and timeout. |
| `IngExtendedStatus.verify_extended_payment_status` | Match extended status against expected economics and optional binding, recurrence and customer identifiers; require deposited funds. |
| `IngCombinedEvidence.verify_combined_ing_payment` | Cross-check basic and extended observations; reject contradictory identity or monetary facts; do not infer missing deposits. |
| `IngCombinedEvidence.ensure_authorized_capture` | Compose authorized full capture with a durable one-use marker and independent exact-deposit verification; recover uncertain response without repeat dispatch. |
| `IngPaymentInitiation.initiate_payment_session` | Reserve before create, bind immutable economics, control checkout reuse/provider switching, validate and commit the exact returned receipt; hold unknown outcomes. |
| `IngPaymentInitiation.create_ing_provider_session_control` | Create conservative ING session control without replayable registration or unsupported cancellation. |
| `IngPaymentInitiation.create_ing_provider_session_control().read_state` | Map bank status to payable, in-progress or unknown for session safety; not a payment settlement decision. |

### Recurring billing, refunds and bank archive

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `IngRecurringCharges.process_recurring_charge_batch` | Process bounded claimed recurring jobs, recheck consent and cancellation, dispatch once, bind provider ID, verify settlement and fence lease mutations. |
| `IngRenewalPeriod.renewal_period_fingerprint` | Calculate deterministic immutable economic fingerprint for a subscription period. |
| `IngRenewalPeriod.reserve_recurring_period` | Reserve one renewal period with a durable host uniqueness constraint; existing claims do not authorize another debit. |
| `IngSecretVault.create_secret_vault` | Create versioned AES-256-GCM key-ring helper for account-scoped payment references. |
| `IngSecretVault.create_secret_vault().encrypt` | Encrypt a reference with account-bound authenticated data and active key metadata. |
| `IngSecretVault.create_secret_vault().decrypt` | Authenticate and decrypt using the stored key version and correct account scope. |
| `IngSecretVault.create_secret_vault().fingerprint` | Derive a keyed non-reversible reference lookup fingerprint scoped to the account. |
| `IngRefundLifecycle.execute_authorized_refund` | Authorize, reserve cumulative available balance, persist single-use execution marker and record a contractually supported completed-refund receipt. |
| `IngRefundSettlement.dispatch_refund` | Reserve and dispatch once; persist acceptance separately from settlement and retain unknown outcomes. |
| `IngRefundSettlement.reconcile_refund_settlement` | Read independent settlement evidence for an accepted refund and commit exact matching facts through the host. |
| `IngRefundSettlement.reconcile_unknown_refund_settlement` | Recover independent settlement of a durably dispatched unknown refund, with original attempt/revision, exact identity and source version; no redispatch. |
| `IngBankEvidenceArchive.normalize_bank_evidence_candidate` | Validate and canonicalize the exact actor, account, source-kind/format, digest and byte-length manifest. |
| `IngBankEvidenceArchive.create_bank_evidence_archive` | Build encrypted create-only archive using separate encryption and HMAC indexing keys. |
| `IngBankEvidenceArchive.create_bank_evidence_archive().identify` | Derive opaque object identity for a valid unverified candidate. |
| `IngBankEvidenceArchive.create_bank_evidence_archive().archive` | Check original bytes, encrypt and persist create-only; inspect existing/readback data rather than overwrite. |
| `IngBankEvidenceArchive.create_bank_evidence_archive().inspect` | Authenticate stored evidence and verify candidate identity, byte length and digest; no settlement verdict. |
| `IngBankEvidenceArchive.admit_bank_evidence` | Authorize intake, establish original encrypted custody and exact committed manifest; host deduplicates account/source/digest. |
| `IngBankEvidenceArchive.audit_bank_evidence_recovery` | Compare versioned manifest and object inventories; detect missing, corrupt, unlinked and temporary artifacts without deleting them. |

### ANAF direct transport and response interpretation

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `ANAFEfactura.create_anaf_client` | Construct fixed test/production SPV client with issuer and bearer token, injectable asynchronous HTTP transport and bounded responses. |
| `ANAFEfactura.create_anaf_client().upload` | Submit exact UBL Invoice or CreditNote XML using matching standard and B2B/B2C route; require positive upload acknowledgement. |
| `ANAFEfactura.create_anaf_client().status` | Read processing status and optional validated download identifier for the original upload index. |
| `ANAFEfactura.create_anaf_client().list_messages` | Read bounded SPV message list for the configured issuer; distinguish explicitly empty inbox from malformed or contradictory reply. |
| `ANAFEfactura.create_anaf_client().download` | Download bounded raw archive bytes by validated download identifier; no signature claim. |
| `ANAFUploadResponse.parse_anaf_upload_acknowledgement` | Interpret recognized ANAF XML acknowledgement and valid upload identity; otherwise return conservative unknown/rejection evidence. |
| `ANAFStatusEvidence.interpret_anaf_status` | Distinguish processing, ready, rejected and unknown responses; require valid download ID for final states. |
| `ANAFStatusEvidence.messages_for_upload` | Filter authenticated SPV messages by exact original upload index and valid message identity. |
| `ANAFValidation.detect_fiscal_validation_standard` | Detect supported Invoice or CreditNote root and corresponding official validation standard. |
| `ANAFValidation.validate_anaf_xml` | Invoke the fixed official public validator with the appropriate document type; bound and interpret response without claiming legal correctness. |

### ANAF OAuth and issuer credential custody

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `ANAFOAuthAuthorization.create_anaf_authorization_request` | Prepare an authorization-code request with browser-bound one-use state tied to the registered application and redirect URI. |
| `ANAFOAuthAuthorization.exchange_anaf_authorization_code` | Consume the stored state and exchange a valid authorization code once; return validated token data through the authorized flow. |
| `ANAFOAuth.refresh_access_token` | Exchange refresh token, distinguish authorization rejection from ambiguity, validate token expiry and use JWT expiry only as an expiry fallback, not signature verification. |
| `ANAFOAuthRotation.rotate_refresh_token` | Acquire durable versioned refresh lease, invoke exchange, conditionally persist rotated credentials; preserve unresolved lease on ambiguity. |
| `ANAFOAuthRotation.rotate_anaf_credentials` | Compose the ANAF refresh exchange with the durable rotation contract. |
| `ANAFIssuerCredentials.create_issuer_credential_cipher` | Create tenant/issuer-bound encrypted token key ring with version metadata. |
| `ANAFIssuerCredentials.create_issuer_credential_cipher().seal` | Encrypt access/refresh token payload for exact tenant, issuer, version and key. |
| `ANAFIssuerCredentials.create_issuer_credential_cipher().open` | Authenticate and decrypt a credential record against the expected issuer and tenant. |
| `ANAFIssuerCredentials.save_issuer_credentials` | Persist a new encrypted version through conditional store operations; enforce expected scope and active record rules. |
| `ANAFIssuerCredentials.read_issuer_credentials` | Read and decrypt an active, correctly scoped credential record; inactive/missing records are not usable. |

### Romanian company and fiscal identity

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `ANAFIdentity.has_valid_cui_checksum` | Verify Romanian CUI checksum and supported numeric structure. |
| `ANAFIdentity.normalize_cui` | Normalize a CUI including optional RO prefix and reject invalid checksum. |
| `ANAFIdentity.iso_county_code` | Normalize Romanian county names/codes to ISO-style Romanian subdivision codes. |
| `ANAFIdentity.cius_city_name` | Normalize locality for the fiscal XML profile, including Bucharest sector handling. |
| `ANAFIdentity.normalize_cnp` | Validate personal identifier structure, calendar date and checksum; not proof of identity. |
| `ANAFIdentity.normalize_national_id_card` | Validate and normalize national identity-card series and number; not official identity verification. |
| `ANAFCompany.lookup_company` | Lookup public ANAF v9 company data with exact CUI correlation, legal name, VAT/inactivity flags, raw register value and available registered-office/address fields. |
| `ANAFCompany.parse_registry_identifiers` | Parse legacy/modern ONRC number structure and explicit ROONRC EUID without inventing identifiers or claiming register verification. |
| `ANAFBuyer.validate_fiscal_buyer` | Validate company or individual buyer profile and structured fiscal address before use. |
| `ANAFBuyer.create_fiscal_buyer_cipher` | Create scoped buyer identifier cipher using authenticated encryption. |
| `ANAFBuyer.create_fiscal_buyer_cipher().seal` | Encrypt a sensitive buyer identifier for the configured scope. |
| `ANAFBuyer.create_fiscal_buyer_cipher().open` | Authenticate and decrypt the scoped identifier envelope. |
| `ANAFBuyer.snapshot_fiscal_buyer` | Produce a persisted buyer snapshot with protected personal identifier where applicable. |
| `ANAFBuyer.display_fiscal_buyer` | Produce a masked display summary without exposing raw sensitive identifiers. |
| `ANAFBuyer.restore_fiscal_buyer` | Validate and restore a persisted snapshot through the scoped cipher; reject invalid or cross-scope input. |
| `ANAFSourcePreflight.prepare_fiscal_source_candidate` | Compare immutable confirmed order, buyer binding, pricing/version, approved tax profiles and monetary totals; produce fingerprinted candidate, not issuance permission. |

### UBL documents, credit notes, numbering and deadlines

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `ANAFUBL.validate_fiscal_party` | Validate party details required by the modeled non-VAT CIUS profile. |
| `ANAFUBL.build_cius_xml` | Generate non-VAT Invoice or CreditNote XML with party, address, line and monetary data; return XML and upload standard. |
| `ANAFVatUBL.create_invoice_ubl` | Generate VAT-aware Invoice XML with validated parties, lines and tax totals. |
| `ANAFVatUBL.create_credit_note_ubl` | Generate VAT-aware CreditNote XML with original document reference and validated amounts. |
| `ANAFVatUBL.calculate_fiscal_totals` | Calculate modeled net/VAT/gross totals in minor units; XML rendering computes tax groups separately. |
| `ANAFVatUBL.sha256_fiscal_artifact` | Calculate SHA-256 of the exact UTF-8 XML artifact. |
| `ANAFVatUBL.sha256_fiscal_artifact_bytes` | Calculate SHA-256 of raw artifact bytes without reserializing XML. |
| `ANAFReversal.validate_fiscal_reversal` | Validate proposed full or partial fiscal reversal against supported original facts and VAT constraints. |
| `ANAFReversal.build_fiscal_credit_note` | Construct supported credit-note draft from original fiscal document and explicit reversal reason. |
| `ANAFReversal.reserve_fiscal_credit_note` | Reserve cumulative credit amount using immutable original invoice identity, XML hash and host transactional balance; never imply issuance or bank refund. |
| `ANAFNumbering.allocate_fiscal_number` | Normalize series/year, obtain durable next sequence from issuer-scoped host store and format a candidate invoice number. |
| `ANAFDeadline.calculate_fiscal_due_date` | Calculate explicit calendar/business-day due date in UTC with caller-provided holiday calendar; no statutory policy inference. |

### Fiscal submission, recovery and official evidence

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `ANAFSubmission.submit_fiscal_document` | Archive exact immutable XML, reserve issuer/standard/route, commit call-start and submit once; hold uncertain outcomes. |
| `ANAFSubmission.validate_and_submit_fiscal_document` | Validate exact XML and matching standard through a trusted validator before write-ahead submission. |
| `ANAFSubmissionWorker.run_fiscal_submission_batch` | Run bounded, explicitly enabled prepared-job batch with lease fencing and outcome accounting. |
| `ANAFReaper.reap_expired_fiscal_attempts` | Conditionally reap expired attempts; call-started operations stay uncertain rather than silently retried. |
| `ANAFLateResponse.reconcile_fiscal_late_response` | Bind late authenticated receipt to original attempt and XML; record superseded-attempt incident rather than overwrite. |
| `ANAFRetryApproval.request_fiscal_retry` | Create evidence-bound explicit risk-accepted retry request. |
| `ANAFRetryApproval.approve_fiscal_retry` | Require a distinct authenticated approver and current valid decision. |
| `ANAFRetryApproval.consume_fiscal_retry` | Atomically consume a valid approved retry permission once; host fences original attempt and competing operations. |
| `ANAFManualReconciliation.request_manual_reconciliation` | Request operator reconciliation using original fiscal facts and independent evidence digest. |
| `ANAFManualReconciliation.approve_manual_reconciliation` | Approve with independent actor, current source revision/evidence and expiry; atomic host decision, no resend. |
| `ANAFArchiveEvidence.inspect_fiscal_zip` | Inspect bounded ZIP central/local headers, compressed and expanded contents, CRC and overlapping entry ranges; not signature verification. |
| `ANAFArchiveEvidence.archive_official_fiscal_response` | Archive exact official-response bytes, read back digest and invoke trusted signature-verifier port; do not substitute archive integrity for authenticity. |
| `ANAFOfficialEvidence.verify_official_fiscal_evidence` | Correlate status, SPV message, archive, external signature and authenticated signed issuer/document claims, then require exact committed audit readback. |
| `ANAFLocalArchive.create_local_fiscal_archive` | Create encrypted create-only artifact adapter for a protected canonical POSIX filesystem. |
| `ANAFLocalArchive.create_local_fiscal_archive().put` | Encrypt original bytes, atomically publish without overwrite, fsync and verify exact readback; identical replay only. |
| `ANAFLocalArchive.create_local_fiscal_archive().get` | Read bounded regular file without following symlinks, authenticate associated data and decrypt original artifact. |

### Financial audit chain

| Public callable | Implemented behavior and boundary |
| --- | --- |
| `FinancialAudit.create_financial_audit_chain` | Create deterministic HMAC-SHA256 chain helper with canonical typed event serialization. |
| `FinancialAudit.create_financial_audit_chain().sign` | Sign a canonical event linked to the previous digest. |
| `FinancialAudit.create_financial_audit_chain().verify` | Authenticate a signed event and expected predecessor. |
| `FinancialAudit.create_financial_audit_chain().verify_chain` | Verify ordered event linkage from a specified starting digest; linked-prefix verification does not prove completeness. |
| `FinancialAudit.create_financial_audit_chain().verify_complete_chain` | Verify the chain against an independently trusted final sequence and digest checkpoint, including suffix deletion detection. |

### Public constants, error types and configuration

- `IngWebPay`: `RECURRING_TYPE`, `CURRENCY_CODES`, `DEFAULT_ING_TIMEOUT_MS`; `IngExplicitError` and `IngAmbiguousError` distinguish explicit local/provider outcomes from uncertainty. The client exposes `production` and `allowed_hosts`.
- `IngStates`: `ORDER_STATUS_LABELS`, `PAID_ORDER_STATUS`; status codes alone do not grant fulfillment.
- `PaymentSafety.StaleSessions`: `DEFAULT_CHECK_AFTER_MS`, `DEFAULT_MANUAL_REVIEW_AFTER_MS`, `DEFAULT_PROVIDER_TIMEOUT_MS` define configurable reconciliation thresholds, not automatic release authority.
- `ANAFEfactura`: `AnafExplicitError`, `AnafAuthorizationError`, `AnafAmbiguousError` identify explicit, credential-related and uncertain failures.
- `ANAFOAuthAuthorization`: `ANAF_AUTHORIZATION_URL`, `ANAF_AUTHORIZATION_TOKEN_URL`, `AnafAuthorizationFlowError`; `ANAFOAuthRotation.VerifiedRefreshRejection` represents a confirmed refresh rejection.
- `ANAFValidation`: `ANAF_VALIDATOR_BASE_URL`, `AnafValidationUnavailable`; `ANAFUBL.IncompleteFiscalDataError` and `ANAFVatUBL.FiscalValidationError` distinguish invalid modeled fiscal input.
- `ANAFIdentity.INDIVIDUAL_PLACEHOLDER_ID` is an explicit modeled placeholder, not an authenticated personal identifier. `ANAFRetryApproval.FiscalReviewRequired` signals a decision requiring review. `FinancialAudit.AUDIT_GENESIS_DIGEST` identifies the audit chain starting digest.

### Internal implementation safeguards (not additional public APIs)

The callable catalog intentionally does not promote internal implementation details to public APIs. The implementation also includes strict JSON parsing that rejects duplicate keys (including equivalent escaped keys), strict ANAF header parsing, bounded OAuth response and token validation, timeout signals, fixed-host HTTPS transport, redacted errors, explicit receipt classification, input/economic validation, canonical serialization, registry structure parsing, bounded ZIP inspection and CRC checks, authenticated encryption, scoped fingerprints, exact byte hashing, XML escaping and fiscal line/tax rendering, filesystem safety and conditional recovery. Internal helper modules (`strict_json.py`, `anaf_header.py`, `anaf_timeout.py`, `oauth_body.py`, `registry_identity.py`, `http_transport.py`) support these behaviors; registry parsing is intentionally re-exported as `ANAFCompany.parse_registry_identifiers`. Type-only `payment_status_matcher.py` and `session_types.py` describe injected status and session contracts. None of these helpers imply an additional network service or production persistence adapter.

## Integration boundaries

The SDK intentionally contains no application-specific database schema, production database migration, worker scheduler, credentials, user management, billing product catalog or production environment configuration. Ports requiring an ACID implementation include:

- Transactional checkout reservation with a cross-process unique constraint on the live-order key.
- Subscription renewal-period claim uniqueness; claimed recurring jobs, consent and cancellation checks.
- Fiscal submission state, immutable XML archival, audit logs, tenant-scoped token storage and recovery.
- Independent operator identities and two-person approvals for explicitly risk-accepted fiscal retries.
- External provider trust-chain verification and signed-XML claims extraction for downloaded documents.
- Cumulative refund/credit reservations, original dispatch correlation, atomic settlement and manifest admission.
- Independently trusted audit checkpoints and exact committed evidence readback.

These are **required host integrations**, not features automatically supplied by installing the package.

## Not included / not certified

- No verified production payments, recurring billing, or actual ANAF invoice deliveries.
- No complete set of persistence adapters/migrations for particular database engines.
- No universal fiscal rules engine for all Romanian tax treatments, exemptions and complex partial corrections.
- No built-in official Ministry of Finance cryptographic signature verification.
- No unrestricted post-settlement bank refund API. Bank permissions and endpoint contracts must be checked.
- No external invoicing intermediary or third-party payment gateway integrations.
- No PDF rendering, user-facing dashboard or general-purpose accounting system.
- No guarantee that tests with synthetic provider fixtures reproduce the exact current live contract.

## Release verification

After execution is authorized, use `python scripts/check_public_content.py`, `python -m unittest discover -s tests -v`, and the opt-in [quality verification](../quality-tests/README.md) and [PostgreSQL fixtures](../integration-tests/postgres/README.md). Package build, installation, dependency locking and supply-chain acceptance require separate local verification. For production adoption, additionally require verified sandbox/live provider contracts, database concurrency tests, invoice Schematron validation, operational authorization checks and incident/reconciliation procedures.

Python source signatures and type annotations are authoritative.

## Operational details

`ANAFBuyer.restore_fiscal_buyer` validates persisted company and individual snapshots, decrypts identifiers only through the scoped server-side cipher, and rejects malformed or cross-scope evidence. New envelopes use v2 unambiguous scope encoding. Pre-v2 experimental envelopes must be migrated from authenticated source records; automatic ambiguous legacy decryption is not supported.

`ANAFDeadline.calculate_fiscal_due_date` computes operational calendar or business-day deadlines using explicit caller policy and holiday data. It does not claim a statutory deadline or supply a legal holiday calendar.

`ANAFLocalArchive.create_local_fiscal_archive` provides encrypted local write-once custody for original XML and response packages, with private directory permissions, atomic no-overwrite publication and readback. `ANAFManualReconciliation` provides matching document facts, evidence-bound independent operator approval and atomic host reconciliation; it does not assert official signature verification or resend a document.

`IngRefundSettlement` separates accepted refund dispatch from independently observed settlement. Its separate unknown-dispatch recovery function also permits independent settlement when the original response was lost, subject to durable attempt/revision and exact authenticated source correlation. Use it when provider acknowledgement does not prove funds have been returned. The authorized host supplies the actual transport, settlement source and transactional reservation/evidence store; no undocumented bank API is assumed.

`IngBankEvidenceArchive.audit_bank_evidence_recovery` compares complete versioned manifest and opaque object inventories, inspects encrypted originals, and reports missing, corrupt, unlinked and temporary artifacts. It is read-only and never authorizes settlement or deletion. `PaymentSafety.PaymentVerifier.reconcile_payment_registration` rebinds a persisted provider receipt and independently checks payment evidence; missing receipts require review, and contradictions to prior verified evidence are audited without downgrading it. No provider registration is available in the recovery path.

`IngCombinedEvidence.ensure_authorized_capture` composes authenticated preauthorization status, a durable single-use full-capture marker, explicit capture and independent exact-deposit verification. Unknown dispatch remains review-only; a subsequent authenticated positive status may reconcile it without repeating capture.
