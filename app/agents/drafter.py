from __future__ import annotations

from app.core.contracts import DraftResult, RetrievalHit, TicketInput
from app.core.text import extract_kb_ids
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway


def attach_declared_citations(
    draft: DraftResult, passages: list[RetrievalHit]
) -> DraftResult:
    """Make a valid declared citation visible in the customer-facing text.

    Small local models sometimes return the right KB ID in ``cited_kb_ids`` but
    forget to repeat it inline. The checker deliberately requires a visible
    citation, so append only IDs that were both declared by the model and
    actually supplied as retrieved public passages. No new source is invented;
    every appended ID is still validated by the checker.
    """
    if extract_kb_ids(draft.reply_text):
        return draft
    by_upper = {hit.kb_id.upper(): hit.kb_id for hit in passages}
    declared: list[str] = []
    for raw in draft.cited_kb_ids:
        canonical = by_upper.get(str(raw).upper())
        if canonical and canonical not in declared:
            declared.append(canonical)
    if not declared:
        return draft
    prefix = "Sources: " if "\n" in draft.reply_text else " "
    suffix = prefix + "(" + ", ".join(declared) + ")"
    return DraftResult(
        reply_text=draft.reply_text.rstrip() + suffix,
        cited_kb_ids=list(draft.cited_kb_ids),
    )


def write_draft(
    gateway: ModelGateway,
    ticket: TicketInput,
    passages: list[RetrievalHit],
    *,
    action: str,
    courtesy_mode: bool,
    info_reason: str | None,
    run_id: str,
    budget: BudgetTracker,
    previous_draft: str | None = None,
    checker_failures: list[str] | None = None,
) -> DraftResult:
    """The drafter sees only public passages, the ticket and the action."""
    return gateway.draft(
        ticket,
        passages,
        action,
        run_id=run_id,
        budget=budget,
        courtesy_mode=courtesy_mode,
        info_reason=info_reason,
        previous_draft=previous_draft,
        checker_failures=checker_failures,
    )
