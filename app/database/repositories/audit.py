from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


def add_event(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    actor: str,
    event: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    session.execute(
        text(
            """
            INSERT INTO audit_events (tenant_id, ticket_id, actor, event, before, after, reason)
            VALUES (
                :tenant_id, :ticket_id, :actor, :event,
                CAST(:before AS jsonb), CAST(:after AS jsonb), :reason
            )
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "actor": actor,
            "event": event,
            "before": json.dumps(before) if before is not None else None,
            "after": json.dumps(after) if after is not None else None,
            "reason": reason,
        },
    )


def list_events(session: Session, ticket_id: str) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, actor, event, before, after, reason, created_at
            FROM audit_events WHERE ticket_id = :ticket_id ORDER BY id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().all()
    return [dict(row) for row in rows]
