from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.agents.lead import LeadAgent
from app.core.contracts import TicketInput
from app.core.exceptions import BudgetExhausted
from app.database.repositories import decisions, tickets, usage, workflow
from app.database.session import global_session, tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.fake import FakeModelGateway

TICKET = TicketInput(
    id="NW-BUDGET-1",
    tenant="northwind",
    customer_ref="C-3001",
    subject="Where is my order",
    body="Order NW-55902 has not arrived.",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _record(run_id: str, ticket_id: str, tokens_in: int, tokens_out: int) -> None:
    with global_session() as session:
        usage.record_model_call(
            session,
            run_id=run_id,
            tenant_id="northwind",
            ticket_id=ticket_id,
            task="triage",
            model="fake",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=1,
        )


def test_ticket_budget_is_enforced_from_persisted_usage() -> None:
    _record("run-b1", "ticket-a", 60, 50)
    budget = BudgetTracker(ticket_id="ticket-a", run_id="run-b1", ticket_limit=100, run_limit=10_000)
    with pytest.raises(BudgetExhausted) as excinfo:
        budget.ensure(estimated_input_tokens=1)
    assert excinfo.value.scope == "ticket"
    assert budget.snapshot().ticket_used == 110


def test_run_budget_is_enforced_across_tickets() -> None:
    _record("run-b2", "another-ticket", 60, 60)
    budget = BudgetTracker(ticket_id="fresh-ticket", run_id="run-b2", ticket_limit=10_000, run_limit=100)
    with pytest.raises(BudgetExhausted) as excinfo:
        budget.ensure(estimated_input_tokens=1)
    assert excinfo.value.scope == "run"
    assert budget.snapshot().run_used == 120


def test_lead_agent_holds_a_ticket_that_cannot_afford_a_model_call(settings) -> None:
    tiny = settings.model_copy(update={"ticket_token_budget": 1})
    gateway = FakeModelGateway(settings=tiny)

    with tenant_session(TICKET.tenant) as session:
        assert tickets.insert_ticket_once(session, TICKET)
        workflow.ensure_state(session, TICKET.tenant, TICKET.id)

    budget = BudgetTracker(
        ticket_id=TICKET.id,
        run_id="run-tiny",
        ticket_limit=tiny.ticket_token_budget,
        run_limit=tiny.run_token_budget,
    )
    result = LeadAgent(gateway, tiny).process(TICKET, run_id="run-tiny", budget=budget)

    assert result.record.status == "held_budget"
    assert result.record.draft_reply is None
    assert result.error_class == "budget_exhausted"
    with tenant_session(TICKET.tenant) as session:
        assert workflow.get_state(session, TICKET.id)["state"] == "held_budget"
        decision = decisions.get_decision(session, TICKET.id)
        assert decision["status"] == "held_budget"
        assert decision["error_class"] == "budget_exhausted"
        assert decision["held_reason"]
