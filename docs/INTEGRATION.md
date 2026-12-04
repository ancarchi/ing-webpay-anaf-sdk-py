# Python integration guide

**Experimental SDK.** No live ING or ANAF credentials, provider activation, certificate enrollment, money movement or fiscal registration is required for offline SDK acceptance. Actual application launch requires separate approval and verified deployment adapters.

## Python conventions

Import the named namespaces from ing_anaf_sdk. Public methods use snake_case; structured wire records generally use camelCase fields. Asynchronous functions must be awaited. Use aware UTC datetimes for time-dependent protocols, integer minor-unit monetary fields where specified, and exact UTF-8 XML bytes for fiscal evidence. Do not convert monetary values to floating-point major units. Read-only mappings and tuples returned by safety modules require explicit plain-dict/list conversion for JSON persistence; do not recalculate a persisted fingerprint from an altered representation.

## Offline transport example

The following illustrative example uses an injected synthetic response, never a provider request. The production client defaults to the concrete bounded HTTP transport if no adapter is supplied.

    import asyncio
    from ing_anaf_sdk import IngWebPay
    from ing_anaf_sdk.http_transport import HttpResponse

    class OfflineTransport:
        async def request(self, **kwargs):
            return HttpResponse(200, b'{"errorCode":0,"orderStatus":0}')

    async def main():
        config = IngWebPay.IngConfig("synthetic-user", "synthetic-password")
        client = IngWebPay.create_ing_webpay_client(config, OfflineTransport())
        status = await client.status("synthetic-order")
        print(status["orderStatus"])

    asyncio.run(main())

Never use status alone to grant fulfillment. Read the original durable order binding, verify the authenticated amount, currency and deposited funds using PaymentSafety.PaymentVerifier, and commit independent evidence through the host before changing entitlements.

## ING integration order

1. Configure an explicit merchant environment and authorized capabilities. The SDK supports hosted checkout, preauthorization, capture, reversal, status, recurring registration, binding charge and unbinding. Reversal is not an unrestricted refund.
2. Reserve one live checkout key through IngPaymentInitiation; commit immutable monetary facts before registering a provider session.
3. Persist the exact returned bank order/checkout URL. Validate callback URL and bank-hosted URL. The callback is not payment evidence.
4. Read scoped basic and extended status; reconcile amount, currency, original order and deposit. Missing or conflicting deposit is not success.
5. For supported full capture, use IngCombinedEvidence.ensure_authorized_capture; never resend after an unknown response.
6. For recurring charges, persist consent, reserve the exact renewal period, claim jobs with a lease, recheck consent immediately before dispatch and reconcile independently.
7. For refunds, use IngRefundLifecycle or IngRefundSettlement with a supported authorized refund adapter and atomic cumulative cap. Provider acceptance is not settlement; use independent settlement evidence. Unknown dispatch recovery must not call the dispatch port.
8. Quarantine bank statements or merchant reports with IngBankEvidenceArchive, exact original bytes, encryption and manifest admission. These archives are unverified custody, not proof of payment.

## ANAF integration order

1. Use ANAFIdentity and ANAFCompany for structural identifiers and public registry lookup. ANAFCompany.lookup_company returns the reported register string, parsed legacy/modern register number and explicitly supplied EUID. It does not authenticate ONRC records or invent an EUID.
2. Authenticate buyer account and order. Use ANAFBuyer to validate structured fiscal identity and protect persisted sensitive identifiers. Use ANAFSourcePreflight.prepare_fiscal_source_candidate with independently read order, pricing, approved tax profiles and buyer binding. Lock or version-fence these sources in the host transaction. The fingerprint is a candidate commitment, not issuance permission.
3. Use ANAFNumbering with an issuer-scoped atomic store; generate CIUS or VAT-aware Invoice/CreditNote XML through ANAFUBL or ANAFVatUBL. Caller supplies applicable tax law, approved rates and policy. Use ANAFDeadline for explicitly supplied deadline policy, never statutory inference.
4. Use ANAFReversal to validate credit drafts and reserve cumulative credits against independently verified original invoice and XML hash. Mixed-rate partial reversals require a separately supported allocation policy.
5. At authorized application launch, register and configure the actual ANAF application/certificate flow. ANAFOAuthAuthorization creates browser-bound one-use state; ANAFOAuth refreshes tokens; ANAFOAuthRotation and ANAFIssuerCredentials provide durable version fencing and protected tenant/issuer credentials. Never retry uncertain refresh exchanges blindly.
6. Validate exact XML with ANAFValidation and ANAFSubmission.validate_and_submit_fiscal_document. Archive exact original bytes and commit write-ahead call-start before POST. Unknown outcome stays held.
7. Read status, message list and ZIP using ANAFEfactura. ANAFArchiveEvidence verifies exact message correlation, ZIP structure, bounded contents, CRC and archive readback; archive integrity does not prove an official seal.
8. ANAFOfficialEvidence requires a trusted external official signature verifier and claims reader for the same authenticated bytes, exact original issuer/document identity and committed audit evidence. No Ministry signature implementation or trust anchor is bundled.
9. ANAFReaper, ANAFSubmissionWorker, ANAFLateResponse, ANAFRetryApproval and ANAFManualReconciliation provide fenced recovery paths. Retry risk requires an explicit independent operator decision. Manual reconciliation never asserts official signature authenticity or dispatches an invoice by itself.

## Transport and storage requirements

ING test/live endpoints and ANAF SPV test/prod endpoints are fixed in the client source. No caller-selected arbitrary provider host is accepted by the direct clients. The concrete HTTP transport requests identity encoding, rejects unexpected encoding and redirects, ignores ambient proxy configuration, and bounds response bytes. A provider timeout is an unknown outcome, including when an adapter continues external work after cancellation. Configure host authorization, tenant isolation, secrets management, operational timeouts and network policies separately.

Use [ACID-PORTS.md](ACID-PORTS.md) for transactional contracts. Optional ANAFLocalArchive provides encrypted, create-only local custody on a protected POSIX filesystem. Create the canonical private directory in advance; preserve keys and key versions, protect ancestors and verify hard-link/fsync semantics on the deployment filesystem. Do not substitute a simple overwrite adapter.

FinancialAudit requires an append-only transactional sink and independently trusted checkpoint for completeness; do not treat the same compromised database as an independent checkpoint source.

## Local acceptance

See the [quality-test instructions](../quality-tests/README.md) and [synthetic PostgreSQL fixture instructions](../integration-tests/postgres/README.md). These are opt-in local procedures; retain the resulting reports for the tested artifact. Do not execute production provider requests or register external services during offline acceptance. Live provider permissions and signature trust material are application-deployment requirements, not additional offline feature families.
