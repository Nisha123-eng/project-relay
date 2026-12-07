from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session


def record_model_call(
    session: Session,
    *,
    run_id: str,
    tenant_id: str | None,
    ticket_id: str | None,
    task: str,
    model: str,
    tokens_in: int,
    tokens_out: int,
    latency_ms: int,
    status: str = "ok",
    error_class: str | None = None,
    attempt: int = 1,
) -> None:
    session.execute(
        text(
            """
            INSERT INTO model_calls
                (run_id, tenant_id, ticket_id, task, model, tokens_in, tokens_out,
                 latency_ms, status, error_class, attempt)
            VALUES
                (:run_id, :tenant_id, :ticket_id, :task, :model, :tokens_in, :tokens_out,
                 :latency_ms, :status, :error_class, :attempt)
            """
        ),
        {
            "run_id": run_id,
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "task": task,
            "model": model,
            "tokens_in": int(tokens_in),
            "tokens_out": int(tokens_out),
            "latency_ms": int(latency_ms),
            "status": status,
            "error_class": error_class,
            "attempt": attempt,
        },
    )


def ticket_tokens(session: Session, *, run_id: str, ticket_id: str) -> tuple[int, int]:
    row = session.execute(
        text(
            """
            SELECT COALESCE(SUM(tokens_in), 0), COALESCE(SUM(tokens_out), 0)
            FROM model_calls WHERE run_id = :run_id AND ticket_id = :ticket_id
            """
        ),
        {"run_id": run_id, "ticket_id": ticket_id},
    ).first()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def run_tokens(session: Session, run_id: str) -> tuple[int, int]:
    row = session.execute(
        text(
            """
            SELECT COALESCE(SUM(tokens_in), 0), COALESCE(SUM(tokens_out), 0)
            FROM model_calls WHERE run_id = :run_id
            """
        ),
        {"run_id": run_id},
    ).first()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def models_for_ticket(session: Session, *, run_id: str, ticket_id: str) -> list[str]:
    rows = session.execute(
        text(
            """
            SELECT model
            FROM model_calls
            WHERE run_id = :run_id AND ticket_id = :ticket_id AND task <> 'embedding'
            GROUP BY model ORDER BY MIN(id)
            """
        ),
        {"run_id": run_id, "ticket_id": ticket_id},
    ).all()
    return [row[0] for row in rows]


def create_run(session: Session, *, run_id: str, config: dict) -> None:
    session.execute(
        text(
            """
            INSERT INTO runs (id, status, config)
            VALUES (:run_id, 'running', CAST(:config AS jsonb))
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {"run_id": run_id, "config": json.dumps(config)},
    )


def finish_run(
    session: Session,
    *,
    run_id: str,
    ticket_count: int,
    tokens_in: int,
    tokens_out: int,
    wall_ms: int,
    status: str = "finished",
) -> None:
    session.execute(
        text(
            """
            UPDATE runs
            SET status = :status, ticket_count = :ticket_count, tokens_in = :tokens_in,
                tokens_out = :tokens_out, wall_ms = :wall_ms, finished_at = now()
            WHERE id = :run_id
            """
        ),
        {
            "status": status,
            "ticket_count": ticket_count,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "wall_ms": wall_ms,
            "run_id": run_id,
        },
    )


def get_run(session: Session, run_id: str) -> dict | None:
    row = session.execute(
        text(
            """
            SELECT id, status, ticket_count, tokens_in, tokens_out, wall_ms,
                   config, started_at, finished_at
            FROM runs WHERE id = :run_id
            """
        ),
        {"run_id": run_id},
    ).mappings().first()
    return dict(row) if row else None


def list_runs(session: Session, *, limit: int = 20) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, status, ticket_count, tokens_in, tokens_out, wall_ms,
                   started_at, finished_at
            FROM runs ORDER BY started_at DESC LIMIT :limit
            """
        ),
        {"limit": limit},
    ).mappings().all()
    return [dict(row) for row in rows]


def internal_stats(session: Session) -> dict:
    calls = session.execute(
        text(
            """
            SELECT COUNT(*) AS calls,
                   COALESCE(SUM(tokens_in), 0) AS tokens_in,
                   COALESCE(SUM(tokens_out), 0) AS tokens_out,
                   COALESCE(AVG(latency_ms), 0) AS avg_latency_ms
            FROM model_calls
            """
        )
    ).mappings().first()
    by_model = session.execute(
        text(
            """
            SELECT model, COUNT(*) AS calls, COALESCE(SUM(tokens_in), 0) AS tokens_in,
                   COALESCE(SUM(tokens_out), 0) AS tokens_out,
                   COALESCE(AVG(latency_ms), 0) AS avg_latency_ms
            FROM model_calls GROUP BY model ORDER BY calls DESC
            """
        )
    ).mappings().all()
    errors = session.execute(
        text(
            """
            SELECT task, model, error_class, COUNT(*) AS n
            FROM model_calls WHERE status <> 'ok'
            GROUP BY task, model, error_class ORDER BY n DESC
            """
        )
    ).mappings().all()
    return {
        "calls": dict(calls) if calls else {},
        "by_model": [dict(row) for row in by_model],
        "errors": [dict(row) for row in errors],
    }
