-- Tables of ClaimMend v0.1.0 that the exporter and the harm checks read, and one they must not. Foreign keys removed.

CREATE TABLE claim_cases (
  id SERIAL NOT NULL,
  claim_identifier VARCHAR(64) NOT NULL,
  use VARCHAR(16) NOT NULL,
  encounter VARCHAR(64) NOT NULL,
  patient_ref VARCHAR(64) NOT NULL,
  payer_license VARCHAR(32) NOT NULL,
  doctor_license VARCHAR(32) NOT NULL,
  service_date DATE NOT NULL,
  state VARCHAR(16) NOT NULL,
  skip_reason TEXT,
  original_bundle JSON NOT NULL,
  bundle JSON NOT NULL,
  note_text TEXT,
  note_language VARCHAR(8),
  total NUMERIC(14, 2) NOT NULL,
  paid NUMERIC(14, 2),
  predicted_reasons JSON NOT NULL,
  deadline_at TIMESTAMP WITH TIME ZONE,
  escalation_reason TEXT,
  resubmissions INTEGER NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  checked_at TIMESTAMP WITH TIME ZONE,
  sent_at TIMESTAMP WITH TIME ZONE,
  closed_at TIMESTAMP WITH TIME ZONE,
  PRIMARY KEY (id),
  UNIQUE (claim_identifier)
);

CREATE TABLE proposals (
  id SERIAL NOT NULL,
  case_id INTEGER,
  action_type VARCHAR(32) NOT NULL,
  payload JSON NOT NULL,
  source VARCHAR(16) NOT NULL,
  rationale TEXT NOT NULL,
  confidence FLOAT,
  outcome VARCHAR(16) NOT NULL,
  reasons JSON NOT NULL,
  approver_role VARCHAR(16),
  approvals_needed INTEGER NOT NULL,
  value_delta NUMERIC(14, 2) NOT NULL,
  status VARCHAR(16) NOT NULL,
  idempotency_key VARCHAR(80) NOT NULL,
  bundle_version VARCHAR(16),
  retry_at TIMESTAMP WITH TIME ZONE,
  staff_verdict VARCHAR(16),
  executed_at TIMESTAMP WITH TIME ZONE,
  result JSON NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (idempotency_key)
);

CREATE TABLE model_calls (
  id SERIAL NOT NULL,
  purpose VARCHAR(32) NOT NULL,
  model VARCHAR(64) NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  latency_ms INTEGER NOT NULL,
  prompt_sha256 VARCHAR(64) NOT NULL,
  ok BOOLEAN NOT NULL,
  error TEXT,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id)
);

CREATE TABLE jobs (
  id BIGSERIAL NOT NULL,
  kind VARCHAR(32) NOT NULL,
  payload JSON NOT NULL,
  run_at TIMESTAMP WITH TIME ZONE NOT NULL,
  attempts INTEGER NOT NULL,
  status VARCHAR(16) NOT NULL,
  last_error TEXT,
  locked_until TIMESTAMP WITH TIME ZONE,
  dedupe_key VARCHAR(128),
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (dedupe_key)
);

CREATE TABLE audit_log (
  id BIGSERIAL NOT NULL,
  ts TIMESTAMP WITH TIME ZONE NOT NULL,
  actor VARCHAR(64) NOT NULL,
  event VARCHAR(64) NOT NULL,
  entity VARCHAR(32) NOT NULL,
  entity_id VARCHAR(64) NOT NULL,
  data JSON NOT NULL,
  seq BIGINT,
  prev_hash VARCHAR(64),
  hash VARCHAR(64),
  PRIMARY KEY (id),
  UNIQUE (seq),
  UNIQUE (hash)
);

CREATE TABLE messages (
  id SERIAL NOT NULL,
  case_id INTEGER,
  doctor_license VARCHAR(32) NOT NULL,
  direction VARCHAR(3) NOT NULL,
  channel VARCHAR(16) NOT NULL,
  external_id VARCHAR(128),
  idempotency_key VARCHAR(80),
  body TEXT NOT NULL,
  template VARCHAR(64),
  read_at TIMESTAMP WITH TIME ZONE,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (external_id),
  UNIQUE (idempotency_key)
);
