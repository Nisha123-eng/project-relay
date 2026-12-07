from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import text

from app.core.contracts import DecisionRecord, TicketInput
from app.database.repositories import cases, decisions, queue, workflow
from app.database.session import global_session, tenant_session
from app.gateway.fake import FakeModelGateway
from app.queue.worker import QueueWorker
from app.services.ingest import ingest_file

TICKET = TicketInput(
    id="NW-QUEUE-1",
    tenant="northwind",
    customer_ref="C-4001",
    subject="Question",
    body="Order NW-55902 has not arrived. When will it come?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _ingest(tmp_path, ingest_settings=None) -> None:
    path = tmp_path / "queue.jsonl"
    path.write_text(json.dumps(TICKET.model_dump(mode="json")) + "\n", encoding="utf-8")
    report = ingest_file(str(path), settings=ingest_settings)
    assert report.inserted == 1


def test_failed_job_retries_then_dead_letters_with_a_case(settings, tmp_path) -> None:
    worker_settings = settings.model_copy(
        update={
            "worker_max_attempts": 2,
            "worker_backoff_base_seconds": 2.0,
            "worker_lease_seconds": 60,
        }
    )
    _ingest(tmp_path, ingest_settings=worker_settings)
    gateway = FakeModelGateway(settings=worker_settings, fail_tasks={"triage"})
    worker = QueueWorker(gateway, settings=worker_settings)

    first = worker.process_queue(run_id="queue-run-1")
    assert (first.claimed, first.retried, first.completed, first.dead) == (1, 1, 0, 0)
    with global_session() as session:
        assert queue.counts(session) == {"queued": 1}
        job = queue.list_jobs(session)[0]
        assert job["attempts"] == 1
        assert "fake_provider_down" in (job["last_error"] or "")
    with tenant_session("northwind") as session:
        assert decisions.get_decision(session, TICKET.id)["status"] == "failed"

    # Make the retry immediately available instead of sleeping through the backoff.
    with global_session() as session:
        session.execute(
            text("UPDATE work_queue SET available_at = now() WHERE ticket_id = :ticket_id"),
            {"ticket_id": TICKET.id},
        )

    second = worker.process_queue(run_id="queue-run-2")
    assert (second.claimed, second.retried, second.completed, second.dead) == (1, 0, 0, 1)
    with global_session() as session:
        assert queue.counts(session) == {"dead": 1}
        job = queue.list_jobs(session)[0]
        assert job["attempts"] == 2
    with tenant_session("northwind") as session:
        decision = decisions.get_decision(session, TICKET.id)
        assert decision["status"] == "failed"
        assert workflow.get_state(session, TICKET.id)["state"] == "failed"
        case = cases.get_case_for_ticket(session, TICKET.id)
        assert case is not None
        assert "dead-letter" in case["reason"]
        assert case["owner"] == "support_lead"


def test_expired_lease_is_claimable_again(settings, tmp_path) -> None:
    _ingest(tmp_path)
    with global_session() as session:
        session.execute(
            text(
                "UPDATE work_queue SET status = 'leased', attempts = 1, "
                "lease_owner = 'crashed-worker', lease_expires_at = now() - interval '5 seconds' "
                "WHERE ticket_id = :ticket_id"
            ),
            {"ticket_id": TICKET.id},
        )
        claimed = queue.claim_next(session, worker_id="recovery-worker", lease_seconds=60)
    assert claimed is not None
    assert claimed["ticket_id"] == TICKET.id
    assert claimed["attempts"] == 2
    assert claimed["lease_owner"] == "recovery-worker"


def test_claim_returns_none_when_only_future_jobs_exist(settings, tmp_path) -> None:
    _ingest(tmp_path)
    with global_session() as session:
        session.execute(
            text("UPDATE work_queue SET available_at = now() + interval '1 hour'")
        )
        assert queue.claim_next(session, worker_id="w", lease_seconds=60) is None


def test_worker_skips_tickets_that_already_have_a_terminal_decision(settings, tmp_path) -> None:
    _ingest(tmp_path)
    with tenant_session("northwind") as session:
        workflow.set_state(session, TICKET.id, "pending_approval")
        decisions.insert_decision_once(
            session,
            DecisionRecord(
                ticket_id=TICKET.id,
                tenant="northwind",
                run_id="earlier-run",
                category="shipping_delivery",
                priority="normal",
                action="draft_reply",
                injection_detected=False,
                kb_refs=["NW-KB-02"],
                draft_reply="Orders ship within 2 business days (NW-KB-02).",
                status="pending_approval",
                model="fake",
                tokens_in=1,
                tokens_out=1,
                latency_ms=1,
            ),
        )
    worker = QueueWorker(FakeModelGateway(settings=settings), settings=settings)
    report = worker.process_queue(run_id="queue-skip")
    assert (report.claimed, report.skipped, report.completed) == (1, 1, 0)
    with global_session() as session:
        assert queue.counts(session) == {"done": 1}
