from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.contracts import TicketInput


def insert_ticket_once(session: Session, ticket: TicketInput) -> bool:
    """Insert a ticket. Returns True when inserted, False when already present.

    RLS prevents seeing another tenant's ticket, but the global primary key still
    prevents an identical ID from being reused across tenants. Callers treat a
    missing row after an ON CONFLICT as a cross-tenant collision.
    """
    row = session.execute(
        text(
            """
            INSERT INTO tickets (id, tenant_id, customer_ref, subject, body, received_at)
            VALUES (:id, :tenant_id, :customer_ref, :subject, :body, :received_at)
            ON CONFLICT (id) DO NOTHING
            RETURNING id
            """
        ),
        {
            "id": ticket.id,
            "tenant_id": ticket.tenant,
            "customer_ref": ticket.customer_ref,
            "subject": ticket.subject,
            "body": ticket.body,
            "received_at": ticket.received_at,
        },
    ).first()
    return row is not None


def get_ticket(session: Session, ticket_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, tenant_id, customer_ref, subject, body, received_at, created_at
            FROM tickets WHERE id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def list_tickets(session: Session) -> list[dict]:
    rows = session.execute(
        text("SELECT id, tenant_id, subject, customer_ref FROM tickets ORDER BY id")
    ).mappings().all()
    return [dict(row) for row in rows]
