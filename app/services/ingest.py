from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.contracts import TicketInput
from app.core.exceptions import ConfigurationError, UnknownTenantError
from app.core.text import content_sha256
from app.database.repositories import audit, queue, rejected, tenants, tickets, workflow
from app.database.session import global_session, tenant_session
from app.services.jsonl import read_raw_jsonl


@dataclass
class IngestReport:
    path: str
    inserted: int = 0
    duplicates: int = 0
    rejected: int = 0
    rejected_details: list[str] = field(default_factory=list)


def _reject(raw_line: str, ticket_id: str, tenant: str, reason: str) -> None:
    with global_session() as session:
        rejected.log_rejection(
            session,
            ticket_id=ticket_id or "<unknown>",
            tenant_attempted=tenant or "<missing>",
            reason=reason,
            raw_sha256=content_sha256(raw_line),
        )


def ingest_file(path: str | Path, *, settings: Settings | None = None) -> IngestReport:
    settings = settings or get_settings()
    report = IngestReport(path=str(path))
    rows = read_raw_jsonl(path)

    with global_session() as session:
        known_tenants = set(tenants.tenant_ids(session))

    for line_number, raw_line, payload in rows:
        try:
            ticket = TicketInput.model_validate(payload)
        except ValidationError as exc:
            raise ConfigurationError(
                f"{path}:{line_number}: ticket does not match the input contract: {exc.errors()}"
            ) from exc

        if ticket.tenant not in known_tenants:
            reason = f"unknown tenant {ticket.tenant!r}; ticket rejected (fail closed)"
            _reject(raw_line, ticket.id, ticket.tenant, reason)
            report.rejected += 1
            report.rejected_details.append(f"{ticket.id}: {reason}")
            continue

        with tenant_session(ticket.tenant) as session:
            inserted = tickets.insert_ticket_once(session, ticket)
            if inserted:
                workflow.ensure_state(session, ticket.tenant, ticket.id)
                queue.enqueue(
                    session,
                    tenant_id=ticket.tenant,
                    ticket_id=ticket.id,
                    max_attempts=settings.worker_max_attempts,
                )
                audit.add_event(
                    session,
                    tenant_id=ticket.tenant,
                    ticket_id=ticket.id,
                    actor="ingest",
                    event="ticket_ingested",
                    after={"subject": ticket.subject, "customer_ref": ticket.customer_ref},
                )
                report.inserted += 1
            else:
                existing = tickets.get_ticket(session, ticket.id)

        if not inserted:
            if existing is None:
                reason = (
                    "ticket ID already exists for a different tenant; rejected without "
                    "processing (global primary key protects cross-tenant reuse)"
                )
                _reject(raw_line, ticket.id, ticket.tenant, reason)
                report.rejected += 1
                report.rejected_details.append(f"{ticket.id}: {reason}")
            else:
                report.duplicates += 1

    return report


def ingest_known_inboxes(settings: Settings | None = None) -> dict[str, IngestReport]:
    settings = settings or get_settings()
    return {
        "northwind": ingest_file(settings.northwind_tickets_path, settings=settings),
        "harbor": ingest_file(settings.harbor_tickets_path, settings=settings),
    }


def reject_unknown_tenant(
    ticket: TicketInput, raw_line: str, *, reason: str | None = None
) -> None:
    """Small helper used by tests and integrations that pre-parse tickets."""
    _reject(
        raw_line,
        ticket.id,
        ticket.tenant,
        reason or str(UnknownTenantError(ticket.tenant)),
    )
