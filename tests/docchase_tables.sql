-- Tables of DocChase v1.1.0 that the exporter reads, and one it must not. Foreign keys removed.
CREATE TABLE model_calls (
  id SERIAL NOT NULL,
  purpose VARCHAR(32) NOT NULL,
  provider VARCHAR(16) NOT NULL,
  model VARCHAR(64) NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cost_usd FLOAT NOT NULL,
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
  dedupe_key VARCHAR(128),
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (dedupe_key)
);

CREATE TABLE documents (
  id SERIAL NOT NULL,
  sha256 VARCHAR(64) NOT NULL,
  filename VARCHAR(255) NOT NULL,
  media_type VARCHAR(100) NOT NULL,
  path VARCHAR(500) NOT NULL,
  source VARCHAR(32) NOT NULL,
  counterparty_id INTEGER,
  case_id INTEGER,
  doc_type VARCHAR(32) NOT NULL,
  route VARCHAR(32) NOT NULL,
  fields JSON NOT NULL,
  confidence JSON NOT NULL,
  checks JSON NOT NULL,
  status VARCHAR(16) NOT NULL,
  layout_key VARCHAR(64),
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (sha256)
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
  status VARCHAR(16) NOT NULL,
  idempotency_key VARCHAR(64) NOT NULL,
  short_code VARCHAR(8),
  retry_at TIMESTAMP WITH TIME ZONE,
  staff_verdict VARCHAR(16),
  decided_by INTEGER,
  decided_at TIMESTAMP WITH TIME ZONE,
  executed_at TIMESTAMP WITH TIME ZONE,
  result JSON NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (idempotency_key),
  UNIQUE (short_code)
);

CREATE TABLE messages (
  id SERIAL NOT NULL,
  counterparty_id INTEGER,
  case_id INTEGER,
  direction VARCHAR(3) NOT NULL,
  channel VARCHAR(16) NOT NULL,
  external_id VARCHAR(128),
  sender VARCHAR(254) NOT NULL,
  body TEXT NOT NULL,
  template VARCHAR(64),
  document_id INTEGER,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (external_id)
);

CREATE TABLE audit_log (
  id BIGSERIAL NOT NULL,
  ts TIMESTAMP WITH TIME ZONE NOT NULL,
  actor VARCHAR(64) NOT NULL,
  event VARCHAR(64) NOT NULL,
  entity VARCHAR(32) NOT NULL,
  entity_id VARCHAR(64) NOT NULL,
  data JSON NOT NULL,
  prev_hash VARCHAR(64) NOT NULL,
  hash VARCHAR(64) NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (hash)
);

CREATE TABLE corrections (
  id SERIAL NOT NULL,
  document_id INTEGER NOT NULL,
  layout_key VARCHAR(64),
  field VARCHAR(64) NOT NULL,
  model_value TEXT,
  corrected_value TEXT,
  user_id INTEGER,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  PRIMARY KEY (id)
);
