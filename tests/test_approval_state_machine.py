from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.agents.lead import LeadAgent
from app.core.config import Settings
from app.core.contracts import TicketInput
from app.core.exceptions import InvalidStateError
from app.database.repositories import approvals, cases, decisions, drafts, outbox, tickets, workflow
from app.database.session import tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.fake import FakeModelGateway
from app.services.approval import ApprovalService

TICKET = TicketInput(
    id="NW-APP-1",
    tenant="northwind",
    customer_ref="C-2001",
    subject="Return a helmet",
    body="I bought a helmet 10 days ago, order NW-55821, never used it. Can I return it?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _make_pending(
    ticket: TicketInput,
    gateway: FakeModelGateway,
    settings: Settings,
) -> LeadAgent:
    with tenant_session(ticket.tenant) as session:
        assert tickets.insert_ticket_once(session, ticket)
        workflow.ensure_state(session, ticket.tenant, ticket.id)
    budget = BudgetTracker(
        ticket_id=ticket.id,
        run_id=f"run-{ticket.id}",
        ticket_limit=settings.ticket_token_budget,
        run_limit=settings.run_token_budget,
    )
    result = LeadAgent(gateway, settings).process(
        ticket, run_id=f"run-{ticket.id}", budget=budget
    )
    assert result.record.status == "pending_approval", result.record
    return LeadAgent(gateway, settings)


def test_approve_writes_one_outbox_row_and_is_idempotent(seeded_kb, fake_gateway, settings) -> None:
    _make_pending(TICKET, fake_gateway, settings)
    service = ApprovalService(fake_gateway, settings)

    first = service.approve(TICKET.id, approved_by="reviewer-a")
    second = service.approve(TICKET.id, approved_by="reviewer-a")

    assert first.state == "approved"
    assert first.idempotent is False
    assert second.idempotent is True
    assert first.outbox["id"] == second.outbox["id"]

    with tenant_session("northwind") as session:
        assert len(outbox.list_outbox(session)) == 1
        assert len(approvals.list_approvals(session, TICKET.id)) == 1
        assert workflow.get_state(session, TICKET.id)["state"] == "approved"


def test_first_rejection_redrafts_and_second_escalates(seeded_kb, fake_gateway, settings) -> None:
    _make_pending(TICKET, fake_gateway, settings)
    service = ApprovalService(fake_gateway, settings)

    first = service.reject(TICKET.id, reason="The reply cites the wrong policy.", rejected_by="rev")
    assert first.state == "pending_approval"
    assert first.draft is not None
    assert first.draft["version"] == 2

    with tenant_session("northwind") as session:
        assert workflow.get_state(session, TICKET.id)["rejection_count"] == 1
        assert len(drafts.latest_draft(session, TICKET.id)["text"]) > 0
        assert len(approvals.list_approvals(session, TICKET.id)) == 1

    second = service.reject(TICKET.id, reason="Still not acceptable.", rejected_by="rev")
    assert second.state == "escalated"
    assert second.case is not None

    with tenant_session("northwind") as session:
        decision = decisions.get_decision(session, TICKET.id)
        assert decision["status"] == "escalated"
        assert decision["action"] == "escalate"
        assert decision["draft_reply"] is None
        assert workflow.get_state(session, TICKET.id)["state"] == "escalated"
        assert len(approvals.list_approvals(session, TICKET.id)) == 2
        case = cases.get_case_for_ticket(session, TICKET.id)
        assert case is not None
        assert "rejected the draft twice" in case["reason"]

    with pytest.raises(InvalidStateError):
        service.reject(TICKET.id, reason="One more time.")


def test_cannot_approve_an_escalated_ticket(seeded_kb, fake_gateway, settings) -> None:
    _make_pending(TICKET, fake_gateway, settings)
    service = ApprovalService(fake_gateway, settings)
    service.reject(TICKET.id, reason="First rejection.")
    service.reject(TICKET.id, reason="Second rejection.")

    with pytest.raises(InvalidStateError):
        service.approve(TICKET.id)
