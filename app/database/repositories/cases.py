from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session


def create_case_once(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    owner: str,
    severity: str,
    reason: str,
    status: str = "open",
) -> dict:
    row = session.execute(
        text(
            """
            INSERT INTO cases (tenant_id, ticket_id, owner, severity, reason, status)
            VALUES (:tenant_id, :ticket_id, :owner, :severity, :reason, :status)
            ON CONFLICT (ticket_id, reason) DO NOTHING
            RETURNING id, tenant_id, ticket_id, owner, severity, reason, status, created_at
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "owner": owner,
            "severity": severity,
            "reason": reason,
            "status": status,
        },
    ).mappings().first()
    if row is not None:
        return dict(row)
    existing = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, owner, severity, reason, status, created_at
            FROM cases WHERE ticket_id = :ticket_id AND reason = :reason
            """
        ),
        {"ticket_id": ticket_id, "reason": reason},
    ).mappings().first()
    return dict(existing) if existing else {}


def get_case_for_ticket(session: Session, ticket_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, owner, severity, reason, status, created_at
            FROM cases WHERE ticket_id = :ticket_id
            ORDER BY id DESC LIMIT 1
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def list_cases(session: Session, *, status: str | None = None) -> list[dict]:
    if status:
        rows = session.execute(
            text(
                """
                SELECT id, tenant_id, ticket_id, owner, severity, reason, status, created_at
                FROM cases WHERE status = :status ORDER BY created_at, id
                """
            ),
            {"status": status},
        ).mappings().all()
    else:
        rows = session.execute(
            text(
                """
                SELECT id, tenant_id, ticket_id, owner, severity, reason, status, created_at
                FROM cases ORDER BY created_at, id
                """
            )
        ).mappings().all()
    return [dict(row) for row in rows]
