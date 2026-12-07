from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.contracts import CheckResult


def upsert_draft(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    version: int,
    text_value: str,
    cited_kb_ids: list[str],
    checker: CheckResult,
    status: str,
    model: str,
) -> dict:
    row = session.execute(
        text(
            """
            INSERT INTO drafts
                (tenant_id, ticket_id, version, text, cited_kb_ids, checker_result, status, model)
            VALUES
                (:tenant_id, :ticket_id, :version, :text, CAST(:cited AS jsonb),
                 CAST(:checker AS jsonb), :status, :model)
            ON CONFLICT (ticket_id, version) DO UPDATE SET
                text = EXCLUDED.text,
                cited_kb_ids = EXCLUDED.cited_kb_ids,
                checker_result = EXCLUDED.checker_result,
                status = EXCLUDED.status,
                model = EXCLUDED.model
            RETURNING id, ticket_id, tenant_id, version, text, cited_kb_ids,
                      checker_result, status, model, created_at
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "version": version,
            "text": text_value,
            "cited": json.dumps(cited_kb_ids),
            "checker": checker.model_dump_json(),
            "status": status,
            "model": model,
        },
    ).mappings().first()
    return dict(row) if row else {}


def latest_draft(session: Session, ticket_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, version, text, cited_kb_ids,
                   checker_result, status, model, created_at
            FROM drafts WHERE ticket_id = :ticket_id
            ORDER BY version DESC LIMIT 1
            """
        ),
        {"ticket_id": ticket_id},
    ).mappings().first()
    return dict(row) if row else None


def get_draft(session: Session, draft_id: int) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, version, text, cited_kb_ids,
                   checker_result, status, model, created_at
            FROM drafts WHERE id = :draft_id
            """
        ),
        {"draft_id": draft_id},
    ).mappings().first()
    return dict(row) if row else None
