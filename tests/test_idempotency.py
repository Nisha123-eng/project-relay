from __future__ import annotations

import json
from datetime import UTC, datetime

from app.core.contracts import DecisionRecord, TicketInput
from app.database.repositories import decisions, queue, tickets, workflow
from app.database.session import global_session, tenant_session
from app.services.ingest import ingest_file

TICKET = TicketInput(
    id="NW-IDEM-1",
    tenant="northwind",
    customer_ref="C-9001",
    subject="Where is my order",
    body="Order NW-55902 has not arrived. When will it come?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _write_ticket(tmp_path) -> str:
    path = tmp_path / "tickets.jsonl"
    path.write_text(json.dumps(TICKET.model_dump(mode="json")) + "\n", encoding="utf-8")
    return str(path)


def test_ingesting_the_same_file_twice_is_idempotent(tmp_path) -> None:
    path = _write_ticket(tmp_path)

    first = ingest_file(path)
    second = ingest_file(path)

    assert (first.inserted, first.duplicates, first.rejected) == (1, 0, 0)
    assert (second.inserted, second.duplicates, second.rejected) == (0, 1, 0)

    with tenant_session("northwind") as session:
        assert len(tickets.list_tickets(session)) == 1
        assert workflow.get_state(session, TICKET.id)["state"] == "queued"
    with global_session() as session:
        assert queue.counts(session) == {"queued": 1}


def test_queue_enqueue_is_idempotent(tmp_path) -> None:
    ingest_file(_write_ticket(tmp_path))
    with tenant_session("northwind") as session:
        inserted = queue.enqueue(
            session, tenant_id="northwind", ticket_id=TICKET.id, max_attempts=3
        )
    assert inserted is False
    with global_session() as session:
        assert queue.counts(session) == {"queued": 1}


def test_decision_insert_is_exactly_once(tmp_path) -> None:
    ingest_file(_write_ticket(tmp_path))
    record = DecisionRecord(
        ticket_id=TICKET.id,
        tenant="northwind",
        run_id="run-idem",
        category="shipping_delivery",
        priority="normal",
        action="draft_reply",
        injection_detected=False,
        kb_refs=["NW-KB-02"],
        draft_reply="Orders ship within 2 business days (NW-KB-02).",
        status="pending_approval",
        model="fake",
        tokens_in=10,
        tokens_out=5,
        latency_ms=1,
    )
    with tenant_session("northwind") as session:
        assert decisions.insert_decision_once(session, record) is True
        assert decisions.insert_decision_once(session, record) is False
        assert len(decisions.list_decisions(session)) == 1
