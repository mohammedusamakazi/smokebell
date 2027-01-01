-- The exporter's account. It can read statuses, counts and times; reading a document, a message or an error
-- text is refused by the database itself.
CREATE ROLE smokebell_reader LOGIN PASSWORD 'test-only' CONNECTION LIMIT 5;
ALTER ROLE smokebell_reader SET default_transaction_read_only = on;
GRANT SELECT (purpose, model, ok, latency_ms, output_tokens) ON model_calls TO smokebell_reader;
GRANT SELECT (id, status, attempts, run_at) ON jobs TO smokebell_reader;
GRANT SELECT (status, doc_type) ON documents TO smokebell_reader;
GRANT SELECT (status, action_type) ON proposals TO smokebell_reader;
GRANT SELECT (event) ON audit_log TO smokebell_reader;
GRANT SELECT (document_id) ON corrections TO smokebell_reader;
