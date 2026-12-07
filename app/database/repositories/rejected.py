from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session


def log_rejection(
    session: Session,
    *,
    ticket_id: str,
    tenant_attempted: str,
    reason: str,
    raw_sha256: str,
) -> None:
    session.execute(
        text(
            """
            INSERT INTO rejected_tickets (ticket_id, tenant_attempted, reason, raw_sha256)
            VALUES (:ticket_id, :tenant_attempted, :reason, :raw_sha256)
            """
        ),
        {
            "ticket_id": ticket_id,
            "tenant_attempted": tenant_attempted,
            "reason": reason,
            "raw_sha256": raw_sha256,
        },
    )


def list_rejections(session: Session, *, limit: int = 500) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, ticket_id, tenant_attempted, reason, raw_sha256, logged_at
            FROM rejected_tickets ORDER BY id DESC LIMIT :limit
            """
        ),
        {"limit": limit},
    ).mappings().all()
    return [dict(row) for row in rows]
