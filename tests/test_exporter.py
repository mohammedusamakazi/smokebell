"""The metrics are right, on databases with the apps' own columns (tests/*_tables.sql)."""

from __future__ import annotations

import http.client
import os
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from prometheus_client import CollectorRegistry, generate_latest, start_http_server
from prometheus_client.registry import Collector

from smokebell.exporter import ClaimMendCollector, DocChaseCollector, database
from smokebell.harm import Item
from testbed.clinic import Clinic
from testbed.renamed_exporter import Renamed
from testbed.run_day import METRICS
from testbed.run_fault import PROBES

URL = os.environ.get("SMOKEBELL_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="needs SMOKEBELL_TEST_DATABASE_URL (PostgreSQL)")
ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def tables_of(app: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(URL, autocommit=True) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
        connection.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")
        connection.execute("DROP ROLE IF EXISTS smokebell_reader")
        connection.execute((ROOT / f"tests/{app}_tables.sql").read_bytes())
        connection.execute((ROOT / f"testbed/reader-{app}.sql").read_bytes())
        yield connection


@pytest.fixture
def owner() -> Iterator[psycopg.Connection]:
    with tables_of("docchase") as connection:
        yield connection


@pytest.fixture
def claims() -> Iterator[psycopg.Connection]:
    with tables_of("claimmend") as connection:
        yield connection


def reader(connection: psycopg.Connection) -> str:
    info = connection.info
    return f"postgresql://smokebell_reader:test-only@{info.host}:{info.port}/{info.dbname}"


@pytest.fixture
def reader_url(owner: psycopg.Connection) -> str:
    return reader(owner)


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def scrape(collector: Collector) -> dict[str, float]:
    registry = CollectorRegistry()
    registry.register(collector)
    lines = generate_latest(registry).decode().splitlines()
    return {k: float(v) for k, v in (line.rsplit(" ", 1) for line in lines if not line.startswith("#"))}


def test_an_empty_database_gives_zeros_not_gaps(reader_url: str) -> None:
    found = scrape(DocChaseCollector(database(reader_url), lambda: False))
    assert found["smokebell_app_up"] == 0
    assert found['smokebell_jobs{status="failed"}'] == 0
    assert found['smokebell_documents{status="needs_review"}'] == 0
    assert found["smokebell_oldest_waiting_job_seconds"] == 0
    assert found["smokebell_job_retries_total"] == 0


def test_model_calls(owner: psycopg.Connection, reader_url: str) -> None:
    owner.execute(
        "INSERT INTO model_calls "
        "(purpose, provider, model, prompt_sha256, input_tokens, cost_usd, ok, latency_ms, output_tokens) "
        "VALUES ('extract','ollama','m','x',9,0,true,4000,100), "
        "('extract','ollama','m','x',9,0,true,30000,2000), ('extract','ollama','m','x',9,0,false,0,0)"
    )
    found = scrape(DocChaseCollector(database(reader_url), lambda: True))
    labels = 'gen_ai_operation_name="extract",gen_ai_request_model="m"'
    seconds = "gen_ai_client_operation_duration_seconds"
    assert found[f"{seconds}_count{{{labels}}}"] == 2, "the failed call, stored as 0 ms, is left out"
    assert found[f"{seconds}_sum{{{labels}}}"] == 34
    assert found[f'{seconds}_bucket{{{labels},le="5.0"}}'] == 1
    assert found[f'{seconds}_bucket{{{labels},le="40.0"}}'] == 2
    assert found[f'gen_ai_client_token_usage_bucket{{{labels},le="256.0"}}'] == 1
    assert found[f"gen_ai_client_token_usage_sum{{{labels}}}"] == 2100
    assert found[f'smokebell_model_calls_total{{{labels},outcome="error"}}'] == 1
    assert found[f'smokebell_model_calls_total{{{labels},outcome="ok"}}'] == 2


def test_waiting_work_ignores_jobs_that_are_not_due(owner: psycopg.Connection, reader_url: str) -> None:
    owner.execute(
        "INSERT INTO jobs (kind, payload, status, attempts, run_at) VALUES "
        "('inbound','{}','queued',0, now() - interval '9 minutes'), "
        "('inbound','{}','queued',3, now() + interval '1 hour'), "
        "('inbound','{}','done',1, now() - interval '5 hours'), "
        "('inbound','{}','failed',5, now() - interval '5 hours')"
    )
    found = scrape(DocChaseCollector(database(reader_url), lambda: True))
    assert found["smokebell_oldest_waiting_job_seconds"] == pytest.approx(540, abs=5)
    assert found["smokebell_job_retries_total"] == 2 + 0 + 4
    assert found['smokebell_jobs{status="queued"}'] == 2


def test_who_had_to_decide_and_what_type_it_was(owner: psycopg.Connection, reader_url: str) -> None:
    statuses = ("accepted", "accepted", "needs_review", "pending", "auto_accepted")
    for name, status in enumerate(statuses):
        owner.execute(
            "INSERT INTO documents (sha256, filename, media_type, path, source, doc_type, route, fields, "
            "confidence, checks, status) "
            "VALUES (%s, 'f', 'm', 'p', 's', 'ra_bill', '', '{}', '{}', '{}', %s)",
            (str(name), status),
        )
    for number, event in enumerate(("document_reviewed", "document_reviewed", "shadow_verdict")):
        owner.execute(
            "INSERT INTO audit_log (ts, actor, event, entity, entity_id, data, prev_hash, hash) "
            "VALUES (now(), 'user:x', %s, 'document', '1', '{}', '', %s)",
            (event, str(number)),
        )
    owner.execute("INSERT INTO corrections (document_id, field) VALUES (1, 'a'), (1, 'b')")
    found = scrape(DocChaseCollector(database(reader_url), lambda: True))
    assert found['smokebell_documents_by_decision{decision="app_alone"}'] == 1
    assert found['smokebell_documents_by_decision{decision="person_agreed"}'] == 1
    assert found['smokebell_documents_by_decision{decision="person_corrected"}'] == 1, (
        "two fields, one document"
    )
    assert found['smokebell_documents_by_type{type="ra_bill"}'] == 4
    assert found['smokebell_documents_by_type{type="other"}'] == 0


def test_a_stuck_job_gets_older_and_a_new_attempt_starts_again(
    owner: psycopg.Connection, reader_url: str
) -> None:
    owner.execute(
        "INSERT INTO jobs (kind, payload, status, attempts, run_at) "
        "VALUES ('inbound','{}','running',1, now())"
    )
    collector = DocChaseCollector(database(reader_url), lambda: True, clock := Clock())
    assert scrape(collector)["smokebell_oldest_running_job_seconds"] == 0
    clock.now += 700
    assert scrape(collector)["smokebell_oldest_running_job_seconds"] == 700
    owner.execute("UPDATE jobs SET attempts = 2")
    assert scrape(collector)["smokebell_oldest_running_job_seconds"] == 0


@pytest.mark.parametrize(
    "query",
    [
        "SELECT error FROM model_calls",
        "SELECT payload FROM jobs",
        "SELECT last_error FROM jobs",
        "SELECT fields FROM documents",
        "SELECT filename FROM documents",
        "SELECT payload FROM proposals",
        "SELECT data FROM audit_log",
        "SELECT corrected_value FROM corrections",
        "SELECT actor FROM audit_log",
        "SELECT * FROM messages",
        "INSERT INTO jobs (kind, payload, status, attempts, run_at) VALUES ('x','{}','queued',0,now())",
    ],
)
def test_the_exporter_account_cannot_read_content_or_write(reader_url: str, query: str) -> None:
    with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)):
        database(reader_url)(query)


def test_an_unreadable_database_fails_the_scrape_instead_of_showing_old_numbers() -> None:
    broken = DocChaseCollector(database("postgresql://smokebell_reader@127.0.0.1:1/none"), lambda: True)
    with pytest.raises(psycopg.OperationalError):
        scrape(broken)


def test_the_metrics_page_itself_fails_when_the_database_is_gone() -> None:
    """Prometheus only sets `up` to 0 if the page fails; a page with some metrics missing would look fine."""
    registry = CollectorRegistry()
    registry.register(DocChaseCollector(database("postgresql://x@127.0.0.1:1/none"), lambda: True))
    server, _ = start_http_server(0, addr="127.0.0.1", registry=registry)
    try:
        with pytest.raises((urllib.error.HTTPError, http.client.HTTPException, ConnectionError)):
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/metrics", timeout=5)
    finally:
        server.shutdown()


@pytest.mark.parametrize("probe", PROBES.values(), ids=PROBES)
def test_a_renamed_metric_keeps_its_values_and_loses_its_name(
    owner: psycopg.Connection, reader_url: str, monkeypatch: pytest.MonkeyPatch, probe
) -> None:
    owner.execute(
        "INSERT INTO model_calls "
        "(purpose, provider, model, prompt_sha256, input_tokens, cost_usd, ok, latency_ms, output_tokens) "
        "VALUES ('extract','ollama','m','x',9,0,true,4000,100)"
    )
    monkeypatch.setenv("RENAMED_METRIC", probe.metric)
    usual = scrape(DocChaseCollector(database(reader_url), lambda: True))
    renamed = scrape(Renamed(DocChaseCollector(database(reader_url), lambda: True)))
    base = probe.metric.removesuffix("_total")
    assert any(k.startswith(base) for k in usual)
    assert {k.replace(f"{base}_v2", base): v for k, v in renamed.items()} == usual
    assert not any(k.startswith(base) and not k.startswith(f"{base}_v2") for k in renamed)


# ---------------------------------------------------------------- ClaimMend


@pytest.fixture
def outbox(tmp_path: Path) -> Path:
    (tmp_path / "claims").mkdir()
    (tmp_path / "notes" / ".done").mkdir(parents=True)
    return tmp_path


def case(owner: psycopg.Connection, encounter: str, state: str = "waiting_staff") -> int:
    row = owner.execute(
        "INSERT INTO claim_cases (claim_identifier, use, encounter, patient_ref, payer_license, "
        "doctor_license, service_date, state, original_bundle, bundle, total, predicted_reasons, "
        "resubmissions) "
        "VALUES (%s, 'claim', %s, '', '', '', now(), %s, '{}', '{}', 0, '[]', 0) RETURNING id",
        (encounter, encounter, state),
    ).fetchone()
    assert row
    return int(row[0])


def propose(
    owner: psycopg.Connection, case_id: int, status: str, payload: str, source: str = "notes"
) -> None:
    owner.execute(
        "INSERT INTO proposals (case_id, action_type, payload, source, rationale, outcome, reasons, "
        "approvals_needed, value_delta, status, idempotency_key, result) "
        "VALUES (%s, %s::json ->> 'type', %s, %s, '', '', '[]', 1, 0, %s, md5(random()::text), '{}')",
        (case_id, payload, payload, source, status),
    )


def audit(owner: psycopg.Connection, event: str, entity_id: int, data: str = "{}") -> None:
    owner.execute(
        "INSERT INTO audit_log (ts, actor, event, entity, entity_id, data) "
        "VALUES (now(), 'system', %s, 'case', %s, %s)",
        (event, str(entity_id), data),
    )


ASK = '{"type": "send_doctor_query", "elements": ["treatment-plan"]}'
FIX = '{"type": "apply_claim_fix", "fix": {"category": "treatment-plan", "text": "Rest."}}'


def test_claimmend_uses_the_metric_names_that_the_alerts_watch(
    claims: psycopg.Connection, outbox: Path
) -> None:
    for name, age in (
        ("claims/E1.json", 60),
        ("notes/E1.txt", 540),
        ("notes/.E2.txt", 900),
        ("notes/.done/E0.txt", 9000),
    ):
        (outbox / name).write_text("x")
        os.utime(outbox / name, (time.time() - age,) * 2)
    good, bad, mixed = case(claims, "E3"), case(claims, "E4"), case(claims, "E5", "received")
    propose(claims, good, "executed", FIX)
    propose(claims, good, "rejected", FIX, source="rules")
    propose(claims, bad, "rejected", ASK)
    propose(claims, mixed, "executed", FIX)
    propose(claims, mixed, "rejected", ASK)
    propose(claims, mixed, "pending", ASK)
    audit(claims, "intake_failed", 1)
    claims.execute(
        "INSERT INTO model_calls (purpose, model, input_tokens, output_tokens, latency_ms, "
        "prompt_sha256, ok) VALUES ('read_note', 'm', 9, 25, 5000, 'x', true)"
    )
    found = scrape(ClaimMendCollector(database(reader(claims)), lambda: True, folder=outbox))
    assert found["smokebell_oldest_waiting_job_seconds"] == pytest.approx(540, abs=5)
    assert found['smokebell_jobs{status="queued"}'] == 2
    assert found["smokebell_job_retries_total"] == 1
    missing = [name for name in METRICS if not any(key.startswith(name) for key in found)]
    assert not missing, "a healthy day needs all of these"
    assert found['smokebell_documents_by_decision{decision="person_agreed"}'] == 1
    assert found['smokebell_documents_by_decision{decision="person_corrected"}'] == 2
    assert found['smokebell_documents{status="needs_review"}'] == 1


def test_claimmend_without_its_folder_fails_the_scrape(claims: psycopg.Connection, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        scrape(ClaimMendCollector(database(reader(claims)), lambda: True, folder=tmp_path / "gone"))


@pytest.mark.parametrize(
    "query",
    [
        "SELECT note_text FROM claim_cases",
        "SELECT encounter FROM claim_cases",
        "SELECT payload FROM proposals",
        "SELECT data FROM audit_log",
        "SELECT error FROM model_calls",
        "SELECT * FROM messages",
        "UPDATE jobs SET status = 'done'",
    ],
)
def test_the_exporter_cannot_read_what_a_doctor_wrote(claims: psycopg.Connection, query: str) -> None:
    with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)):
        database(reader(claims))(query)


def test_a_note_counts_as_read_only_when_the_model_could_read_it(claims: psycopg.Connection) -> None:
    clinic = Clinic.__new__(Clinic)
    clinic._case_of = {}
    truth = {"treatment-plan": "Rest."}
    clinic.items = {name: Item(name, truth, 0.0) for name in ("E1", "E2", "E3")}
    found, asked, unread = (case(claims, name) for name in clinic.items)
    propose(claims, found, "pending", FIX)
    propose(claims, asked, "pending", ASK)
    audit(claims, "note_read", found, '{"model_failed": false}')
    audit(claims, "note_read", asked, '{"model_failed": false}')
    audit(claims, "note_read", unread, '{"model_failed": true}')
    clinic._observe(claims)
    one, two, three = clinic.items.values()
    assert one.handled and one.fields == truth and not one.asked
    assert two.handled and two.fields == {} and two.asked
    assert three.handled is None, "nobody has read this note"
