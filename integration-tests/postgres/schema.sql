-- Synthetic reference tables for SDK ACID integration tests only.
-- NOT production migrations or a schema for any consuming application.
DROP TABLE IF EXISTS sdk_test_fiscal_jobs RESTRICT;
DROP TABLE IF EXISTS sdk_test_fiscal_audit RESTRICT;
DROP TABLE IF EXISTS sdk_test_fiscal_attempts RESTRICT;
DROP TABLE IF EXISTS sdk_test_fiscal_artifacts RESTRICT;
DROP TABLE IF EXISTS sdk_test_payment_sessions RESTRICT;

CREATE TABLE sdk_test_payment_sessions (
  attempt_id text PRIMARY KEY,
  live_key text NOT NULL,
  order_id text NOT NULL,
  provider text NOT NULL,
  attempt_ref text NOT NULL,
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  currency text NOT NULL CHECK (currency IN ('RON', 'EUR')),
  status text NOT NULL DEFAULT 'awaiting_payment'
    CHECK (status IN ('awaiting_payment', 'processing', 'manual_review', 'closed')),
  provider_order_id text,
  checkout_url text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX sdk_test_one_live_payment
  ON sdk_test_payment_sessions (live_key)
  WHERE status IN ('awaiting_payment', 'processing', 'manual_review');

CREATE TABLE sdk_test_fiscal_artifacts (
  artifact_key text PRIMARY KEY,
  content bytea NOT NULL,
  digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$')
);
CREATE TABLE sdk_test_fiscal_attempts (
  submission_id text PRIMARY KEY,
  issuer_cui text NOT NULL,
  xml_sha256 text NOT NULL CHECK (xml_sha256 ~ '^[a-f0-9]{64}$'),
  artifact_key text NOT NULL REFERENCES sdk_test_fiscal_artifacts (artifact_key),
  standard text NOT NULL CHECK(standard IN ('UBL','CN')),
  b2c boolean NOT NULL,
  state text NOT NULL CHECK (state IN
    ('prepared','call_started','accepted','verified_rejection','uncertain')),
  upload_index text
);
CREATE TABLE sdk_test_fiscal_audit (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  submission_id text NOT NULL,
  event_type text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (submission_id, event_type)
);
CREATE TABLE sdk_test_fiscal_jobs (
  job_id text PRIMARY KEY,
  submission_id text NOT NULL REFERENCES sdk_test_fiscal_attempts (submission_id),
  issuer_cui text NOT NULL,
  state text NOT NULL DEFAULT 'prepared'
    CHECK (state IN ('prepared','processed','manual_review')),
  claim_id text,
  lease_until timestamptz
);

-- Synthetic OAuth rotation ledger; no real tokens or production adapter.
DROP TABLE IF EXISTS sdk_test_oauth_rotation;
CREATE TABLE sdk_test_oauth_rotation (
  scope_id text PRIMARY KEY,
  version bigint NOT NULL CHECK (version > 0 AND version < 9007199254740991),
  ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 1 AND 131072),
  state text NOT NULL DEFAULT 'current' CHECK (state IN ('current','reauthorization_required')),
  holder text,
  lease_until timestamptz,
  simulated_calls integer NOT NULL DEFAULT 0 CHECK (simulated_calls >= 0),
  CHECK ((holder IS NULL) = (lease_until IS NULL))
);

-- Synthetic payment lifecycle fixtures only.
DROP TABLE IF EXISTS sdk_test_renewals;
DROP TABLE IF EXISTS sdk_test_subscriptions;
DROP TABLE IF EXISTS sdk_test_refunds;
DROP TABLE IF EXISTS sdk_test_captured_payments;
DROP TABLE IF EXISTS sdk_test_recurring_charges;
CREATE TABLE sdk_test_subscriptions (
  account_scope text NOT NULL,
  subscription_id text NOT NULL,
  consent_version text NOT NULL,
  amount_minor bigint NOT NULL CHECK (amount_minor>0),
  currency text NOT NULL CHECK (currency IN ('RON','EUR')),
  active boolean NOT NULL DEFAULT true,
  PRIMARY KEY(account_scope,subscription_id)
);
CREATE TABLE sdk_test_renewals (
  reservation_id text PRIMARY KEY,
  account_scope text NOT NULL,
  subscription_id text NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL CHECK (period_end>period_start),
  fingerprint text NOT NULL CHECK (fingerprint ~ '^[a-f0-9]{64}$'),
  status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved','provider_pending','settled','manual_review')),
  UNIQUE(account_scope,subscription_id,period_start,period_end),
  FOREIGN KEY(account_scope,subscription_id) REFERENCES sdk_test_subscriptions(account_scope,subscription_id)
);
CREATE TABLE sdk_test_captured_payments (
  provider_order_id text PRIMARY KEY,
  captured_minor bigint NOT NULL CHECK(captured_minor>0),
  currency text NOT NULL CHECK(currency IN ('RON','EUR'))
);
CREATE TABLE sdk_test_refunds (
  refund_id text PRIMARY KEY,
  provider_order_id text NOT NULL REFERENCES sdk_test_captured_payments(provider_order_id),
  amount_minor bigint NOT NULL CHECK(amount_minor>0),
  currency text NOT NULL CHECK(currency IN ('RON','EUR')),
  reason text NOT NULL,
  state text NOT NULL DEFAULT 'reserved' CHECK(state IN ('reserved','executing','succeeded','manual_review')),
  reference text,
  simulated_calls integer NOT NULL DEFAULT 0
);
CREATE TABLE sdk_test_recurring_charges (
  charge_id text PRIMARY KEY,
  state text NOT NULL DEFAULT 'reserved' CHECK(state IN ('reserved','call_started','provider_pending','settled','manual_review')),
  holder text,
  lease_until timestamptz,
  consent_active boolean NOT NULL DEFAULT true,
  consent_version text NOT NULL DEFAULT 'v1',
  provider_order_id text,
  simulated_calls integer NOT NULL DEFAULT 0,
  CHECK ((holder IS NULL)=(lease_until IS NULL))
);

-- Synthetic numbering and signed-audit fixtures.
DROP TABLE IF EXISTS sdk_test_invoice_sequences;
DROP TABLE IF EXISTS sdk_test_signed_audit;
DROP TABLE IF EXISTS sdk_test_audited_operations;
DROP TABLE IF EXISTS sdk_test_audit_head;
CREATE TABLE sdk_test_invoice_sequences(
  issuer text NOT NULL, series text NOT NULL, tax_year integer NOT NULL,
  next_value integer NOT NULL CHECK(next_value BETWEEN 1 AND 999999999),
  PRIMARY KEY(issuer,series,tax_year)
);
CREATE TABLE sdk_test_audit_head(
  id integer PRIMARY KEY CHECK(id=1), sequence integer NOT NULL CHECK(sequence>=0),
  digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$')
);
CREATE TABLE sdk_test_audited_operations(
  operation_id text PRIMARY KEY, amount_minor integer NOT NULL CHECK(amount_minor>0)
);
CREATE TABLE sdk_test_signed_audit(
  sequence integer PRIMARY KEY CHECK(sequence>0),
  operation_id text UNIQUE NOT NULL REFERENCES sdk_test_audited_operations(operation_id),
  payload jsonb NOT NULL, previous_digest text NOT NULL CHECK(previous_digest ~ '^[a-f0-9]{64}$'),
  digest text UNIQUE NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$')
);
DROP TABLE IF EXISTS sdk_test_late_events;
DROP TABLE IF EXISTS sdk_test_late_retries;
DROP TABLE IF EXISTS sdk_test_late_decisions;
DROP TABLE IF EXISTS sdk_test_late_attempts;
CREATE TABLE sdk_test_late_attempts(
  attempt_id text PRIMARY KEY, xml_sha256 text NOT NULL CHECK(xml_sha256 ~ '^[a-f0-9]{64}$'),
  state text NOT NULL DEFAULT 'uncertain' CHECK(state IN ('uncertain','reconciled','retry_authorized_with_risk','accepted')),
  upload_index text
);
CREATE TABLE sdk_test_late_decisions(
  decision_id text PRIMARY KEY, attempt_id text UNIQUE NOT NULL REFERENCES sdk_test_late_attempts(attempt_id),
  state text NOT NULL DEFAULT 'approved' CHECK(state IN ('approved','consumed'))
);
CREATE TABLE sdk_test_late_retries(
  new_attempt_id text PRIMARY KEY, original_attempt_id text UNIQUE NOT NULL REFERENCES sdk_test_late_attempts(attempt_id),
  xml_sha256 text NOT NULL
);
CREATE TABLE sdk_test_late_events(
  attempt_id text NOT NULL REFERENCES sdk_test_late_attempts(attempt_id), event_type text NOT NULL,
  PRIMARY KEY(attempt_id,event_type)
);

-- End-to-end synthetic evidence persisted across actual SDK transport boundaries.
DROP TABLE IF EXISTS sdk_test_e2e_paid;
DROP TABLE IF EXISTS sdk_test_e2e_fiscal;
CREATE TABLE sdk_test_e2e_paid(order_id text PRIMARY KEY,evidence jsonb NOT NULL);
CREATE TABLE sdk_test_e2e_fiscal(document_id text PRIMARY KEY,evidence jsonb NOT NULL);

-- Independent synthetic settlement and manual reconciliation fixtures.
DROP TABLE IF EXISTS sdk_test_refund_settlement_audit;
DROP TABLE IF EXISTS sdk_test_refund_settlement;
CREATE TABLE sdk_test_refund_settlement(
 id text PRIMARY KEY,identity jsonb NOT NULL,state text NOT NULL DEFAULT 'reserved' CHECK(state IN ('reserved','executing','accepted','settled','unknown')),
 provider_ref text,settlement_ref text UNIQUE,digest text,dispatch_attempt_id text UNIQUE,revision integer NOT NULL DEFAULT 1
);
CREATE TABLE sdk_test_refund_settlement_audit(id text PRIMARY KEY REFERENCES sdk_test_refund_settlement(id),digest text NOT NULL);
DROP TABLE IF EXISTS sdk_test_manual_audit;
DROP TABLE IF EXISTS sdk_test_manual_reconciliation;
CREATE TABLE sdk_test_manual_reconciliation(
 id text PRIMARY KEY,xml_hash text NOT NULL,evidence_hash text NOT NULL,state text NOT NULL DEFAULT 'uncertain',
 invoice_state text NOT NULL DEFAULT 'uncertain',decision jsonb,upload_index text
);
CREATE TABLE sdk_test_manual_audit(id text PRIMARY KEY REFERENCES sdk_test_manual_reconciliation(id),approver text NOT NULL);

DROP TABLE IF EXISTS sdk_test_capture_audit;
DROP TABLE IF EXISTS sdk_test_capture_orders;
CREATE TABLE sdk_test_capture_orders(
  id text PRIMARY KEY,identity jsonb NOT NULL,state text NOT NULL DEFAULT 'authorized'
    CHECK(state IN ('authorized','started','unknown','verified')),evidence jsonb
);
CREATE TABLE sdk_test_capture_audit(id text PRIMARY KEY REFERENCES sdk_test_capture_orders(id));

-- Synthetic cumulative fiscal credit reservation; no external submission.
DROP TABLE IF EXISTS sdk_test_credit_reservations;
DROP TABLE IF EXISTS sdk_test_original_credits;
CREATE TABLE sdk_test_original_credits (
  scope text NOT NULL, issuer text NOT NULL, document_id text NOT NULL,
  xml_hash text NOT NULL, gross_minor bigint NOT NULL CHECK(gross_minor>0),
  currency text NOT NULL, invoice_number text NOT NULL, invoice_date date NOT NULL,
  PRIMARY KEY(scope,issuer,document_id)
);
CREATE TABLE sdk_test_credit_reservations (
  scope text NOT NULL, issuer text NOT NULL, document_id text NOT NULL,
  note_number text NOT NULL, gross_minor bigint NOT NULL CHECK(gross_minor>0), identity jsonb NOT NULL,
  PRIMARY KEY(scope,issuer,note_number),
  FOREIGN KEY(scope,issuer,document_id) REFERENCES sdk_test_original_credits(scope,issuer,document_id)
);

-- Synthetic bank manifest admission and content deduplication.
DROP TABLE IF EXISTS sdk_test_bank_manifests;
CREATE TABLE sdk_test_bank_manifests (
  scope text NOT NULL, command_id text NOT NULL, source_kind text NOT NULL,
  digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'), candidate jsonb NOT NULL,
  PRIMARY KEY(scope,command_id),
  UNIQUE(scope,source_kind,digest)
);
