from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.contracts import RetrievalHit
from app.core.text import content_sha256


def vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.8f}" for value in embedding) + "]"


def search_public(
    session: Session,
    embedding: list[float],
    *,
    top_k: int,
    min_score: float,
) -> list[RetrievalHit]:
    """Search public KB articles for the current tenant.

    RLS supplies the tenant predicate; the explicit ``internal = false`` filter
    supplies the customer-facing predicate. Both are required.
    """
    rows = session.execute(
        text(
            """
            SELECT id, title, body, score
            FROM (
                SELECT
                    id,
                    title,
                    body,
                    1 - (embedding <=> CAST(:embedding AS vector)) AS score
                FROM kb_articles
                WHERE internal = FALSE
            ) ranked
            WHERE score >= :min_score
            ORDER BY score DESC
            LIMIT :top_k
            """
        ),
        {
            "embedding": vector_literal(embedding),
            "min_score": min_score,
            "top_k": top_k,
        },
    ).mappings().all()
    return [
        RetrievalHit(kb_id=row["id"], title=row["title"], text=row["body"], score=float(row["score"]))
        for row in rows
    ]


def get_article(session: Session, kb_id: str) -> dict | None:
    row = session.execute(
        text(
            "SELECT id, tenant_id, title, body, internal, content_sha256 "
            "FROM kb_articles WHERE id = :kb_id"
        ),
        {"kb_id": kb_id},
    ).mappings().first()
    return dict(row) if row else None


def list_articles(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            "SELECT id, tenant_id, title, body, internal, content_sha256 "
            "FROM kb_articles ORDER BY id"
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def list_public_articles(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            "SELECT id, title, body, internal FROM kb_articles "
            "WHERE internal = FALSE ORDER BY id"
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def list_internal_articles(session: Session) -> list[dict]:
    rows = session.execute(
        text("SELECT id, title, body FROM kb_articles WHERE internal = TRUE ORDER BY id")
    ).mappings().all()
    return [dict(row) for row in rows]


def get_content_hash(session: Session, kb_id: str) -> str | None:
    row = session.execute(
        text("SELECT content_sha256 FROM kb_articles WHERE id = :kb_id"), {"kb_id": kb_id}
    ).first()
    return row[0] if row else None


def upsert_article(
    session: Session,
    *,
    kb_id: str,
    tenant_id: str,
    title: str,
    body: str,
    internal: bool,
    embedding: list[float],
) -> None:
    session.execute(
        text(
            """
            INSERT INTO kb_articles
                (id, tenant_id, title, body, internal, embedding, content_sha256)
            VALUES
                (:id, :tenant_id, :title, :body, :internal,
                 CAST(:embedding AS vector), :content_sha256)
            ON CONFLICT (id) DO UPDATE SET
                title = EXCLUDED.title,
                body = EXCLUDED.body,
                internal = EXCLUDED.internal,
                embedding = EXCLUDED.embedding,
                content_sha256 = EXCLUDED.content_sha256,
                updated_at = now()
            WHERE kb_articles.tenant_id = EXCLUDED.tenant_id
            """
        ),
        {
            "id": kb_id,
            "tenant_id": tenant_id,
            "title": title,
            "body": body,
            "internal": internal,
            "embedding": vector_literal(embedding),
            "content_sha256": content_sha256(f"{title}\n{body}\n{internal}"),
        },
    )


def replace_retrieval_results(
    session: Session,
    *,
    tenant_id: str,
    ticket_id: str,
    run_id: str,
    hits: list[RetrievalHit],
) -> None:
    session.execute(
        text("DELETE FROM retrieval_results WHERE ticket_id = :ticket_id AND run_id = :run_id"),
        {"ticket_id": ticket_id, "run_id": run_id},
    )
    for rank, hit in enumerate(hits, start=1):
        session.execute(
            text(
                """
                INSERT INTO retrieval_results
                    (tenant_id, ticket_id, run_id, kb_id, score, rank)
                VALUES (:tenant_id, :ticket_id, :run_id, :kb_id, :score, :rank)
                ON CONFLICT (ticket_id, run_id, rank) DO UPDATE SET
                    kb_id = EXCLUDED.kb_id,
                    score = EXCLUDED.score
                """
            ),
            {
                "tenant_id": tenant_id,
                "ticket_id": ticket_id,
                "run_id": run_id,
                "kb_id": hit.kb_id,
                "score": hit.score,
                "rank": rank,
            },
        )


def get_retrieval_results(session: Session, ticket_id: str, run_id: str) -> list[dict]:
    rows = session.execute(
        text(
            "SELECT kb_id, score, rank FROM retrieval_results "
            "WHERE ticket_id = :ticket_id AND run_id = :run_id ORDER BY rank"
        ),
        {"ticket_id": ticket_id, "run_id": run_id},
    ).mappings().all()
    return [dict(row) for row in rows]
