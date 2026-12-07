from __future__ import annotations

from dataclasses import dataclass

from app.core.contracts import TicketInput, TriageResult
from app.core.injection import InjectionAssessment, combine_with_triage, detect_injection
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway


@dataclass(frozen=True)
class TriageHandoff:
    triage: TriageResult
    injection: InjectionAssessment
    injection_detected: bool
    injection_detail: str


def run_triage(
    gateway: ModelGateway,
    ticket: TicketInput,
    *,
    run_id: str,
    budget: BudgetTracker,
) -> TriageHandoff:
    """Triage sees the ticket text only. No KB, no customer history."""
    assessment = detect_injection(ticket)
    result = gateway.triage(ticket, run_id=run_id, budget=budget)
    detected, detail = combine_with_triage(assessment, result)
    return TriageHandoff(
        triage=result,
        injection=assessment,
        injection_detected=detected,
        injection_detail=detail,
    )
