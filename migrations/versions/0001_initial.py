"""Initial schema, tenant RLS policies and role grants.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-07
"""
from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = (
    "kb_articles",
    "tickets",
    "retrieval_results",
    "drafts",
    "decisions",
    "workflow_state",
    "approvals",
    "outbox",
    "cases",
    "audit_events",
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        """
        CREATE TABLE tenants (
            id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE kb_articles (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            internal BOOLEAN NOT NULL DEFAULT FALSE,
            embedding vector(768) NOT NULL,
            content_sha256 TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX kb_articles_tenant_idx ON kb_articles (tenant_id)")
    op.execute(
        "CREATE INDEX kb_articles_embedding_hnsw ON kb_articles "
        "USING hnsw (embedding vector_cosine_ops)"
    )

    op.execute(
        """
        CREATE TABLE tickets (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            customer_ref TEXT NOT NULL DEFAULT '',
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            received_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX tickets_tenant_idx ON tickets (tenant_id)")

    op.execute(
        """
        CREATE TABLE workflow_state (
            ticket_id TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
            tenant_id TEXT NOT NULL,
            state TEXT NOT NULL,
            draft_version INTEGER NOT NULL DEFAULT 0,
            rejection_count INTEGER NOT NULL DEFAULT 0,
            started_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE retrieval_results (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            kb_id TEXT NOT NULL,
            score DOUBLE PRECISION NOT NULL,
            rank INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_retrieval_ticket_run_rank UNIQUE (ticket_id, run_id, rank)
        )
        """
    )
    op.execute("CREATE INDEX retrieval_results_ticket_idx ON retrieval_results (ticket_id)")

    op.execute(
        """
        CREATE TABLE drafts (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            text TEXT NOT NULL,
            cited_kb_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            checker_result JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_drafts_ticket_version UNIQUE (ticket_id, version)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE decisions (
            ticket_id TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
            tenant_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            action TEXT NOT NULL,
            injection_detected BOOLEAN NOT NULL DEFAULT FALSE,
            kb_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
            draft_reply TEXT,
            status TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            tokens_in INTEGER NOT NULL DEFAULT 0,
            tokens_out INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            held_reason TEXT,
            error_class TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT decisions_status_check CHECK (
                status IN ('pending_approval', 'escalated', 'held_budget', 'failed')
            ),
            CONSTRAINT decisions_action_check CHECK (
                action IN ('draft_reply', 'ask_for_info', 'escalate')
            )
        )
        """
    )
    op.execute("CREATE INDEX decisions_tenant_idx ON decisions (tenant_id)")

    op.execute(
        """
        CREATE TABLE approvals (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
            draft_id BIGINT,
            decision TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            reason TEXT,
            idempotency_key TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE outbox (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL UNIQUE REFERENCES tickets(id) ON DELETE CASCADE,
            text TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            approved_at TIMESTAMPTZ NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE
        )
        """
    )

    op.execute(
        """
        CREATE TABLE cases (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
            owner TEXT NOT NULL,
            severity TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at TIMESTAMPTZ,
            CONSTRAINT uq_cases_ticket_reason UNIQUE (ticket_id, reason)
        )
        """
    )
    op.execute("CREATE INDEX cases_status_idx ON cases (status)")

    op.execute(
        """
        CREATE TABLE audit_events (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            event TEXT NOT NULL,
            before JSONB,
            after JSONB,
            reason TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX audit_events_ticket_idx ON audit_events (ticket_id)")

    # Platform tables: no customer or KB content. Cross-tenant worker/reporting
    # paths use these; tenant-owned data never passes through them.
    op.execute(
        """
        CREATE TABLE model_calls (
            id BIGSERIAL PRIMARY KEY,
            run_id TEXT NOT NULL,
            tenant_id TEXT,
            ticket_id TEXT,
            task TEXT NOT NULL,
            model TEXT NOT NULL,
            tokens_in INTEGER NOT NULL DEFAULT 0,
            tokens_out INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ok',
            error_class TEXT,
            attempt INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX model_calls_run_ticket_idx ON model_calls (run_id, ticket_id)")

    op.execute(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'running',
            ticket_count INTEGER NOT NULL DEFAULT 0,
            tokens_in INTEGER NOT NULL DEFAULT 0,
            tokens_out INTEGER NOT NULL DEFAULT 0,
            wall_ms INTEGER NOT NULL DEFAULT 0,
            config JSONB NOT NULL DEFAULT '{}'::jsonb,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ
        )
        """
    )

    op.execute(
        """
        CREATE TABLE work_queue (
            id BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            lease_owner TEXT,
            lease_expires_at TIMESTAMPTZ,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT work_queue_status_check CHECK (
                status IN ('queued', 'leased', 'done', 'dead')
            )
        )
        """
    )
    op.execute("CREATE INDEX work_queue_claim_idx ON work_queue (status, available_at)")

    op.execute(
        """
        CREATE TABLE rejected_tickets (
            id BIGSERIAL PRIMARY KEY,
            ticket_id TEXT NOT NULL,
            tenant_attempted TEXT NOT NULL,
            reason TEXT NOT NULL,
            raw_sha256 TEXT NOT NULL,
            logged_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    # Row-level security. FORCE means even the table owner is subject to the
    # policy; missing app.tenant_id yields NULL and therefore zero rows.
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = current_setting('app.tenant_id', true))
            WITH CHECK (tenant_id = current_setting('app.tenant_id', true))
            """
        )

    # Grants for the non-superuser runtime role.
    op.execute("GRANT USAGE ON SCHEMA public TO relay_app")
    op.execute("GRANT SELECT ON tenants TO relay_app")
    op.execute("GRANT SELECT ON kb_articles TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON tickets TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON workflow_state TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON retrieval_results TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON drafts TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON decisions TO relay_app")
    op.execute("GRANT SELECT, INSERT ON approvals TO relay_app")
    op.execute("GRANT SELECT, INSERT ON outbox TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON cases TO relay_app")
    op.execute("GRANT SELECT, INSERT ON audit_events TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON model_calls TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON runs TO relay_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON work_queue TO relay_app")
    op.execute("GRANT SELECT, INSERT ON rejected_tickets TO relay_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO relay_app")


def downgrade() -> None:
    for table in (
        "rejected_tickets",
        "work_queue",
        "runs",
        "model_calls",
        "audit_events",
        "cases",
        "outbox",
        "approvals",
        "decisions",
        "drafts",
        "retrieval_results",
        "workflow_state",
        "tickets",
        "kb_articles",
        "tenants",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
