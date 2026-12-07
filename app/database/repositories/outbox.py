from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.contracts import OutboxRecord
from app.core.text import stable_hash


def insert_outbox_once(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    text_value: str,
    approved_by: str,
) -> tuple[dict, bool]:
    """Write exactly one outbox row for a ticket.

    ``ticket_id`` is unique in the table and the idempotency key is stable, so
    retries and concurrent approvals collapse to the original row.
    """
    key = stable_hash("outbox", tenant_id, ticket_id)
    row = session.execute(
        text(
            """
            INSERT INTO outbox
                (tenant_id, ticket_id, text, approved_by, approved_at, idempotency_key)
            VALUES
                (:tenant_id, :ticket_id, :text, :approved_by, now(), :key)
            ON CONFLICT (ticket_id) DO NOTHING
            RETURNING id, tenant_id, ticket_id, text, approved_by, approved_at, idempotency_key
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "text": text_value,
            "approved_by": approved_by,
            "key": key,
        },
    ).mappings().first()
    if row is not None:
        return dict(row), True
    existing = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, text, approved_by, approved_at, idempotency_key
            FROM outbox WHERE ticket_id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return (dict(existing), False) if existing else ({}, False)


def get_outbox(session: Session, ticket_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, text, approved_by, approved_at, idempotency_key
            FROM outbox WHERE ticket_id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def list_outbox(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, text, approved_by, approved_at, idempotency_key
            FROM outbox ORDER BY ticket_id
            """
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def to_record(row: dict) -> OutboxRecord:
    return OutboxRecord(
        ticket_id=row["ticket_id"],
        tenant=row["tenant_id"],
        text=row["text"],
        approved_by=row["approved_by"],
        approved_at=row["approved_at"],
        idempotency_key=row["idempotency_key"],
    )
