from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.contracts import DecisionRecord


def insert_decision_once(session: Session, record: DecisionRecord) -> bool:
    row = session.execute(
        text(
            """
            INSERT INTO decisions
                (ticket_id, tenant_id, run_id, category, priority, action,
                 injection_detected, kb_refs, draft_reply, status, model,
                 tokens_in, tokens_out, latency_ms)
            VALUES
                (:ticket_id, :tenant_id, :run_id, :category, :priority, :action,
                 :injection_detected, CAST(:kb_refs AS jsonb), :draft_reply, :status, :model,
                 :tokens_in, :tokens_out, :latency_ms)
            ON CONFLICT (ticket_id) DO NOTHING
            RETURNING ticket_id
            """
        ),
        {
            "ticket_id": record.ticket_id,
            "tenant_id": record.tenant,
            "run_id": record.run_id,
            "category": record.category,
            "priority": record.priority,
            "action": record.action,
            "injection_detected": record.injection_detected,
            "kb_refs": json.dumps(record.kb_refs),
            "draft_reply": record.draft_reply,
            "status": record.status,
            "model": record.model,
            "tokens_in": record.tokens_in,
            "tokens_out": record.tokens_out,
            "latency_ms": record.latency_ms,
        },
    ).first()
    return row is not None


def update_decision_for_retry(session: Session, record: DecisionRecord, *, held_reason: str | None = None,
                              error_class: str | None = None) -> None:
    session.execute(
        text(
            """
            UPDATE decisions SET
                run_id = :run_id,
                category = :category,
                priority = :priority,
                action = :action,
                injection_detected = :injection_detected,
                kb_refs = CAST(:kb_refs AS jsonb),
                draft_reply = :draft_reply,
                status = :status,
                model = :model,
                tokens_in = :tokens_in,
                tokens_out = :tokens_out,
                latency_ms = :latency_ms,
                held_reason = :held_reason,
                error_class = :error_class,
                updated_at = now()
            WHERE ticket_id = :ticket_id
            """
        ),
        {
            "ticket_id": record.ticket_id,
            "run_id": record.run_id,
            "category": record.category,
            "priority": record.priority,
            "action": record.action,
            "injection_detected": record.injection_detected,
            "kb_refs": json.dumps(record.kb_refs),
            "draft_reply": record.draft_reply,
            "status": record.status,
            "model": record.model,
            "tokens_in": record.tokens_in,
            "tokens_out": record.tokens_out,
            "latency_ms": record.latency_ms,
            "held_reason": held_reason,
            "error_class": error_class,
        },
    )


def get_decision(session: Session, ticket_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT ticket_id, tenant_id, run_id, category, priority, action,
                   injection_detected, kb_refs, draft_reply, status, model,
                   tokens_in, tokens_out, latency_ms, held_reason, error_class,
                   created_at, updated_at
            FROM decisions WHERE ticket_id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def list_decisions(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT ticket_id, tenant_id, run_id, category, priority, action,
                   injection_detected, kb_refs, draft_reply, status, model,
                   tokens_in, tokens_out, latency_ms, held_reason, error_class,
                   created_at, updated_at
            FROM decisions ORDER BY ticket_id
            """
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def set_escalated(session: Session, ticket_id: str, *, reason: str) -> None:
    session.execute(
        text(
            """
            UPDATE decisions
            SET action = 'escalate', status = 'escalated', draft_reply = NULL,
                error_class = COALESCE(error_class, 'human_escalation'),
                updated_at = now()
            WHERE ticket_id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    )
