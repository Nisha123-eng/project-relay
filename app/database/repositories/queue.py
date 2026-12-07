from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.text import stable_hash


def enqueue(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    max_attempts: int,
) -> bool:
    key = stable_hash("ticket", tenant_id, ticket_id)
    row = session.execute(
        text(
            """
            INSERT INTO work_queue (tenant_id, ticket_id, idempotency_key, max_attempts)
            VALUES (:tenant_id, :ticket_id, :key, :max_attempts)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id
            """
        ),
        {
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "key": key,
            "max_attempts": max_attempts,
        },
    ).first()
    return row is not None


def claim_next(session: Session, *, worker_id: str, lease_seconds: int) -> dict | None:
    """Claim one job using FOR UPDATE SKIP LOCKED.

    Expired leases are claimable again, which is how a killed worker recovers.
    """
    row = session.execute(
        text(
            """
            WITH candidate AS (
                SELECT id
                FROM work_queue
                WHERE status IN ('queued', 'leased')
                  AND available_at <= now()
                  AND (
                        status = 'queued'
                        OR lease_expires_at IS NULL
                        OR lease_expires_at < now()
                  )
                ORDER BY available_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE work_queue q
            SET status = 'leased',
                attempts = q.attempts + 1,
                lease_owner = :worker_id,
                lease_expires_at = now() + make_interval(secs => :lease_seconds),
                updated_at = now()
            FROM candidate c
            WHERE q.id = c.id
            RETURNING q.id, q.tenant_id, q.ticket_id, q.status, q.attempts,
                      q.max_attempts, q.available_at, q.lease_owner, q.lease_expires_at
            """
        ),
        {"worker_id": worker_id, "lease_seconds": lease_seconds},
    ).mappings().first()
    return dict(row) if row else None


def mark_done(session: Session, job_id: int) -> None:
    session.execute(
        text(
            """
            UPDATE work_queue
            SET status = 'done', lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
            WHERE id = :job_id
            """
        ),
        {"job_id": job_id},
    )


def mark_retry(session: Session, job_id: int, *, available_at: datetime, error: str) -> None:
    session.execute(
        text(
            """
            UPDATE work_queue
            SET status = 'queued',
                lease_owner = NULL,
                lease_expires_at = NULL,
                available_at = :available_at,
                last_error = :error,
                updated_at = now()
            WHERE id = :job_id
            """
        ),
        {"job_id": job_id, "available_at": available_at, "error": error[:2000]},
    )


def mark_dead(session: Session, job_id: int, *, error: str) -> None:
    session.execute(
        text(
            """
            UPDATE work_queue
            SET status = 'dead', lease_owner = NULL, lease_expires_at = NULL,
                last_error = :error, updated_at = now()
            WHERE id = :job_id
            """
        ),
        {"job_id": job_id, "error": error[:2000]},
    )


def counts(session: Session) -> dict[str, int]:
    rows = session.execute(
        text("SELECT status, COUNT(*) AS n FROM work_queue GROUP BY status")
    ).mappings().all()
    return {row["status"]: int(row["n"]) for row in rows}


def pending_count(session: Session) -> int:
    row = session.execute(
        text("SELECT COUNT(*) FROM work_queue WHERE status IN ('queued', 'leased')")
    ).first()
    return int(row[0]) if row else 0


def list_jobs(session: Session, *, limit: int = 100) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT id, tenant_id, ticket_id, status, attempts, max_attempts,
                   available_at, lease_owner, lease_expires_at, last_error
            FROM work_queue ORDER BY id DESC LIMIT :limit
            """
        ),
        {"limit": limit},
    ).mappings().all()
    return [dict(row) for row in rows]


def requeue_ticket(session: Session, *, tenant_id: str, ticket_id: str, max_attempts: int) -> bool:
    """Requeue a held/failed ticket, resetting attempts for a new run."""
    row = session.execute(
        text(
            """
            UPDATE work_queue
            SET status = 'queued', attempts = 0, max_attempts = :max_attempts,
                available_at = now(), lease_owner = NULL, lease_expires_at = NULL,
                last_error = NULL, updated_at = now()
            WHERE idempotency_key = :key AND status IN ('done', 'dead')
            RETURNING id
            """
        ),
        {
            "key": stable_hash("ticket", tenant_id, ticket_id),
            "max_attempts": max_attempts,
        },
    ).first()
    return row is not None


def reset_attempts(session: Session, job_id: int) -> None:
    session.execute(
        text("UPDATE work_queue SET attempts = 0, updated_at = now() WHERE id = :job_id"),
        {"job_id": job_id},
    )
