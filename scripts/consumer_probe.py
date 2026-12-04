"""Run only from a fresh installed consumer environment, outside the source checkout."""
from __future__ import annotations
import asyncio
import importlib
import importlib.metadata
import json
from pathlib import Path
import socket
import sys
import sysconfig

PUBLIC={
    "IngWebPay":["create_ing_webpay_client","config_from_environment","format_ing_date","mandate_end_date","currency_from_code","IngConfig","IngExplicitError","IngAmbiguousError"],
    "IngStates":["payment_verdict","classify_payment_outcome","order_status_label"],
    "ANAFEfactura":["create_anaf_client","AnafConfig","AnafExplicitError","AnafAuthorizationError","AnafAmbiguousError"],
    "ANAFOAuth":["refresh_access_token","OAuthConfig"],
    "ANAFUBL":["build_cius_xml","validate_fiscal_party"],
    "ANAFIdentity":["normalize_cui","normalize_cnp","normalize_national_id_card","has_valid_cui_checksum","iso_county_code","cius_city_name"],
    "ANAFCompany":["lookup_company","parse_registry_identifiers"],
    "PaymentSafety":["BasicStatus.create_ing_webpay_status_matcher","BasicTransport.create_ing_webpay_status_transport","PaymentVerifier.create_provider_payment_verifier","PaymentVerifier.reconcile_payment_registration","StaleSessions.reconcile_stale_attempts"],
    "ANAFVatUBL":["create_invoice_ubl","create_credit_note_ubl","calculate_fiscal_totals","sha256_fiscal_artifact","sha256_fiscal_artifact_bytes"],
    "ANAFReversal":["validate_fiscal_reversal","build_fiscal_credit_note","reserve_fiscal_credit_note"],
    "IngSecretVault":["create_secret_vault"],
    "IngPaymentInitiation":["initiate_payment_session","create_ing_provider_session_control"],
    "IngExtendedStatus":["verify_extended_payment_status"],
    "ANAFSubmission":["submit_fiscal_document","validate_and_submit_fiscal_document"],
    "ANAFOAuthRotation":["rotate_refresh_token","rotate_anaf_credentials"],
    "ANAFStatusEvidence":["interpret_anaf_status","messages_for_upload"],
    "ANAFArchiveEvidence":["inspect_fiscal_zip","archive_official_fiscal_response"],
    "IngRecurringCharges":["process_recurring_charge_batch"],
    "IngRefundLifecycle":["execute_authorized_refund"],
    "ANAFNumbering":["allocate_fiscal_number"],
    "ANAFValidation":["detect_fiscal_validation_standard","validate_anaf_xml"],
    "ANAFUploadResponse":["parse_anaf_upload_acknowledgement"],
    "ANAFOAuthAuthorization":["create_anaf_authorization_request","exchange_anaf_authorization_code"],
    "IngCombinedEvidence":["verify_combined_ing_payment","ensure_authorized_capture"],
    "IngRenewalPeriod":["renewal_period_fingerprint","reserve_recurring_period"],
    "ANAFRetryApproval":["request_fiscal_retry","approve_fiscal_retry","consume_fiscal_retry"],
    "ANAFReaper":["reap_expired_fiscal_attempts"],
    "ANAFBuyer":["validate_fiscal_buyer","create_fiscal_buyer_cipher","snapshot_fiscal_buyer","display_fiscal_buyer","restore_fiscal_buyer"],
    "ANAFIssuerCredentials":["create_issuer_credential_cipher","save_issuer_credentials","read_issuer_credentials"],
    "ANAFSourcePreflight":["prepare_fiscal_source_candidate"],
    "IngBankEvidenceArchive":["normalize_bank_evidence_candidate","create_bank_evidence_archive","admit_bank_evidence","audit_bank_evidence_recovery"],
    "ANAFLateResponse":["reconcile_fiscal_late_response"],
    "ANAFSubmissionWorker":["run_fiscal_submission_batch"],
    "ANAFOfficialEvidence":["verify_official_fiscal_evidence"],
    "FinancialAudit":["create_financial_audit_chain"],
    "ANAFDeadline":["calculate_fiscal_due_date"],
    "ANAFLocalArchive":["create_local_fiscal_archive"],
    "ANAFManualReconciliation":["request_manual_reconciliation","approve_manual_reconciliation"],
    "IngRefundSettlement":["dispatch_refund","reconcile_refund_settlement","reconcile_unknown_refund_settlement"],
}

def deny(*args,**kwargs):
    raise RuntimeError("Network prohibited in synthetic consumer probe")

async def main():
    if not __debug__:raise RuntimeError("Assertions must remain enabled")
    socket.socket.connect=deny;socket.socket.connect_ex=deny;socket.create_connection=deny
    import ing_anaf_sdk as sdk
    from ing_anaf_sdk.http_transport import HttpResponse
    installed_root=Path(sysconfig.get_path("purelib")).resolve()
    assert Path(sdk.__file__).resolve().is_relative_to(installed_root)
    assert sys.prefix!=sys.base_prefix
    assert len(PUBLIC)==39 and set(sdk.__all__)==set(PUBLIC)
    assert sdk.__version__==importlib.metadata.version("ing-anaf-sdk")
    count=0
    for namespace,names in PUBLIC.items():
        target=getattr(sdk,namespace)
        assert Path(target.__file__).resolve().is_relative_to(installed_root)
        for path in names:
            obj=target
            for segment in path.split("."):obj=getattr(obj,segment)
            assert callable(obj),namespace+"."+path
            count+=1

    class OfflineTransport:
        def __init__(self,expected,response):
            self.expected=expected;self.response=response;self.calls=0
        async def request(self,**kwargs):
            self.calls+=1
            assert kwargs["url"]==self.expected
            return self.response

    bank=OfflineTransport("https://securepay-uat.ing.ro/mpi_uat/rest/getOrderStatusExtended.do",HttpResponse(200,b'{"errorCode":0,"orderStatus":2,"amount":1000,"currency":"946","depositAmount":1000,"orderNumber":"fixture"}'))
    client=sdk.IngWebPay.create_ing_webpay_client(sdk.IngWebPay.IngConfig("synthetic","synthetic"),bank)
    for name in ("initiate","preauthorize","capture","reverse","status","charge_with_binding","unbind_card"):
        assert callable(getattr(client,name))
    response=await client.status("synthetic-order")
    assert response["orderStatus"]==2 and bank.calls==1
    expected={"orderNumber":"fixture","amountMinor":1000,"currency":"RON"}
    assert sdk.IngExtendedStatus.verify_extended_payment_status(response,expected)=={"kind":"verified"}
    assert sdk.IngExtendedStatus.verify_extended_payment_status({**response,"depositAmountMinor":999},expected)["kind"]=="review_required"

    fiscal=OfflineTransport("https://webserviceapl.anaf.ro/test/FCTEL/rest/stareMesaj?id_incarcare=123",HttpResponse(200,b'<header stare="ok" id_descarcare="456"/>'))
    anaf=sdk.ANAFEfactura.create_anaf_client(sdk.ANAFEfactura.AnafConfig("synthetic","12345674"),fiscal)
    for name in ("upload","status","list_messages","download"):
        assert callable(getattr(anaf,name))
    assert await anaf.status("123")=={"status":"ok","downloadId":"456"} and fiscal.calls==1
    assert sdk.ANAFVatUBL.calculate_fiscal_totals({"lines":[{"quantity":1,"unitNetAmountMinor":1000,"vatRateBasisPoints":2100}]})=={"netAmountMinor":1000,"vatAmountMinor":210,"grossAmountMinor":1210}
    print(json.dumps({"namespaces":len(PUBLIC),"publicCallables":count,"syntheticProviderCalls":bank.calls+fiscal.calls,"version":sdk.__version__},sort_keys=True))

if __name__=="__main__":
    asyncio.run(main())
