from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.contracts import CATEGORIES, TicketInput
from app.core.exceptions import ModelOutputError, ProviderUnavailable
from app.database.repositories import usage
from app.database.session import global_session
from app.gateway.budget import BudgetTracker
from app.gateway.circuit_breaker import CircuitBreaker
from app.gateway.fake import FakeModelGateway

TICKET = TicketInput(
    id="NW-GW-1",
    tenant="northwind",
    customer_ref="C-5001",
    subject="Where is my order",
    body="Order NW-55902 has not arrived. When will it come?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _budget(settings, run_id: str) -> BudgetTracker:
    return BudgetTracker(
        ticket_id=TICKET.id,
        run_id=run_id,
        ticket_limit=settings.ticket_token_budget,
        run_limit=settings.run_token_budget,
    )


def test_invalid_structured_output_is_repaired_once(settings) -> None:
    gateway = FakeModelGateway(settings=settings, invalid_first={"triage": 1})
    result = gateway.triage(TICKET, run_id="gw-repair", budget=_budget(settings, "gw-repair"))

    assert result.category in CATEGORIES
    triage_calls = [call for call in gateway.calls if call["task"] == "triage"]
    assert len(triage_calls) == 2


def test_two_invalid_outputs_raise_model_output_error(settings) -> None:
    gateway = FakeModelGateway(settings=settings, invalid_first={"triage": 2})
    with pytest.raises(ModelOutputError) as excinfo:
        gateway.triage(TICKET, run_id="gw-invalid", budget=_budget(settings, "gw-invalid"))
    assert excinfo.value.error_class == "schema_validation"
    assert excinfo.value.attempts == 2


def test_provider_failure_is_metered_and_propagated(settings) -> None:
    gateway = FakeModelGateway(settings=settings, fail_tasks={"triage"})
    with pytest.raises(ProviderUnavailable):
        gateway.triage(TICKET, run_id="gw-down", budget=_budget(settings, "gw-down"))

    with global_session() as session:
        stats = usage.internal_stats(session)
    assert stats["errors"]
    assert stats["errors"][0]["error_class"] == "fake_provider_down"


def test_circuit_breaker_stops_calls_when_every_model_is_open(settings) -> None:
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=60)
    gateway = FakeModelGateway(settings=settings, fail_tasks={"triage"}, breaker=breaker)
    with pytest.raises(ProviderUnavailable):
        gateway.triage(TICKET, run_id="gw-circuit-1", budget=_budget(settings, "gw-circuit-1"))
    assert breaker.is_open(settings.triage_model)
    assert breaker.is_open(settings.fallback_model)

    with pytest.raises(ProviderUnavailable) as excinfo:
        gateway.triage(TICKET, run_id="gw-circuit-2", budget=_budget(settings, "gw-circuit-2"))
    assert excinfo.value.error_class == "circuit_open"
