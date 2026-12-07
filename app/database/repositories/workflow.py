from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.state_machine import QUEUED, assert_transition


def ensure_state(session: Session, tenant_id: str, ticket_id: str) -> dict:
    session.execute(
        text(
            """
            INSERT INTO workflow_state (tenant_id, ticket_id, state)
            VALUES (:tenant_id, :ticket_id, :state)
            ON CONFLICT (ticket_id) DO NOTHING
            """
        ),
        {"tenant_id": tenant_id, "ticket_id": ticket_id, "state": QUEUED},
    )
    row = get_state(session, ticket_id)
    if row is None:
        raise RuntimeError(f"workflow state missing for {ticket_id}")
    return row


def get_state(session: Session, ticket_id: str, *, for_update: bool = False) -> dict | None:
    suffix = " FOR UPDATE" if for_update else ""
    row = session.execute(
        text(
            """
            SELECT ticket_id, tenant_id, state, draft_version, rejection_count,
                   started_at, updated_at
            FROM workflow_state WHERE ticket_id = :ticket_id
            """
            + suffix
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def transition(
    session: Session,
    *,
    ticket_id: str,
    before: str,
    after: str,
    reason: str,
) -> None:
    assert_transition(before, after)
    if before == after:
        return
    session.execute(
        text(
            """
            UPDATE workflow_state
            SET state = :after, updated_at = now()
            WHERE ticket_id = :ticket_id AND state = :before
            """
        ),
        {"after": after, "before": before, "ticket_id": ticket_id},
    )


def set_state(session: Session, ticket_id: str, state: str) -> None:
    session.execute(
        text("UPDATE workflow_state SET state = :state, updated_at = now() WHERE ticket_id = :ticket_id"),
        {"state": state, "ticket_id": ticket_id},
    )


def mark_started(session: Session, ticket_id: str, state_before: str = QUEUED) -> None:
    session.execute(
        text(
            """
            UPDATE workflow_state
            SET state = 'processing',
                started_at = COALESCE(started_at, now()),
                updated_at = now()
            WHERE ticket_id = :ticket_id AND state = :before
            """
        ),
        {"ticket_id": ticket_id, "before": state_before},
    )


def increment_rejection(session: Session, ticket_id: str) -> int:
    row = session.execute(
        text(
            """
            UPDATE workflow_state
            SET rejection_count = rejection_count + 1, updated_at = now()
            WHERE ticket_id = :ticket_id
            RETURNING rejection_count
            """
        ),
        {"ticket_id": ticket_id},
    ).first()
    return int(row[0]) if row else 0


def bump_draft_version(session: Session, ticket_id: str) -> int:
    row = session.execute(
        text(
            """
            UPDATE workflow_state
            SET draft_version = draft_version + 1, updated_at = now()
            WHERE ticket_id = :ticket_id
            RETURNING draft_version
            """
        ),
        {"ticket_id": ticket_id},
    ).first()
    return int(row[0]) if row else 0
