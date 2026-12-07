from __future__ import annotations

from app.core.config import Settings
from app.core.contracts import RetrievalHit, TicketInput
from app.database.repositories import kb
from app.database.session import tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway


def retrieve_public_passages(
    gateway: ModelGateway,
    ticket: TicketInput,
    *,
    run_id: str,
    budget: BudgetTracker,
    settings: Settings,
    persist: bool = True,
) -> list[RetrievalHit]:
    """Embed the ticket and search only the current tenant's public KB.

    The tenant predicate comes from PostgreSQL RLS; ``internal = FALSE`` is an
    additional explicit filter because internal articles may inform routing but
    must never reach the drafter.
    """
    query = f"{ticket.subject}\n{ticket.body}"
    vectors = gateway.embed(
        [query],
        run_id=run_id,
        tenant_id=ticket.tenant,
        ticket_id=ticket.id,
        budget=budget,
    )
    with tenant_session(ticket.tenant) as session:
        hits = kb.search_public(
            session,
            vectors[0],
            top_k=settings.retrieval_top_k,
            min_score=settings.retrieval_min_score,
        )
        if persist:
            kb.replace_retrieval_results(
                session,
                tenant_id=ticket.tenant,
                ticket_id=ticket.id,
                run_id=run_id,
                hits=hits,
            )
    return hits


def load_tenant_articles(tenant_id: str) -> dict[str, dict]:
    with tenant_session(tenant_id) as session:
        return {row["id"]: row for row in kb.list_articles(session)}
