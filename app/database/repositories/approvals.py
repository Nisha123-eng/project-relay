from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.text import stable_hash


def pending_queue(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT d.ticket_id, d.tenant_id, d.category, d.priority, d.action,
                   d.status, d.injection_detected, d.created_at,
                   t.subject, t.customer_ref,
                   w.state, w.draft_version, w.rejection_count,
                   dr.id AS draft_id, dr.text AS draft_text
            FROM decisions d
            JOIN tickets t ON t.id = d.ticket_id
            JOIN workflow_state w ON w.ticket_id = d.ticket_id
            LEFT JOIN drafts dr
                ON dr.ticket_id = d.ticket_id AND dr.version = w.draft_version
            WHERE w.state = 'pending_approval'
            ORDER BY d.created_at, d.ticket_id
            """
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def insert_approval_once(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    draft_id: int | None,
    decision: str,
    approved_by: str,
    reason: str | None,
) -> tuple[dict, bool]:
    # A rejection on a later draft is a distinct human decision and must be
    # recorded separately. Repeating the same decision on the same draft still
    # collapses to one row, which keeps retries exactly-once.
    key = stable_hash("approval", tenant_id, ticket_id, decision, str(draft_id or 0))
    row = session.execute(
        text(
            """
            INSERT INTO approvals
                (tenant_id, ticket_id, draft_id, decision, approved_by, reason, idempotency_key)
            VALUES
                (:tenant_id, :ticket_id, :draft_id, :decision, :approved_by, :reason, :key)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id, tenant_id, ticket_id, draft_id, decision, approved_by, reason,
                      idempotency_key, created_at
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "draft_id": draft_id,
            "decision": decision,
            "approved_by": approved_by,
            "reason": reason,
            "key": key,
        },
    ).mappings().first()
    if row is not None:
        return dict(row), True
    existing = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, draft_id, decision, approved_by, reason,
                   idempotency_key, created_at
            FROM approvals WHERE idempotency_key = :key
            """
        ),
        {"key": key},
    ).mappings().first()
    return (dict(existing), False) if existing else ({}, False)


def list_approvals(session: Session, ticket_id: str) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, decision, approved_by, reason, created_at
            FROM approvals WHERE ticket_id = :ticket_id ORDER BY id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().all()
    return [dict(row) for row in rows]
