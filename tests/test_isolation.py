from __future__ import annotations

import json
from datetime import UTC, datetime

import psycopg
import pytest
from sqlalchemy import text

from app.core.contracts import TicketInput
from app.database.repositories import rejected, tickets
from app.database.session import app_engine, global_session, tenant_session
from app.services.ingest import ingest_file
from tests.conftest import ADMIN_URL, _psycopg_dsn

TICKET_NW = TicketInput(
    id="NW-X01",
    tenant="northwind",
    customer_ref="C-2001",
    subject="Return",
    body="Can I return order NW-12345?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)
TICKET_HD = TicketInput(
    id="HD-X01",
    tenant="harbor",
    customer_ref="P-2001",
    subject="Appointment",
    body="Can I move my appointment?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _insert(ticket: TicketInput) -> None:
    with tenant_session(ticket.tenant) as session:
        assert tickets.insert_ticket_once(session, ticket)


def test_rls_is_forced_on_tenant_tables() -> None:
    with psycopg.connect(_psycopg_dsn(ADMIN_URL), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname IN ('tickets', 'kb_articles', 'decisions') ORDER BY relname"
            )
            rows = cur.fetchall()
    assert len(rows) == 3
    for _, enabled, forced in rows:
        assert enabled is True
        assert forced is True


def test_missing_tenant_context_returns_zero_rows() -> None:
    _insert(TICKET_NW)
    with app_engine().connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM tickets")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM decisions")).scalar_one() == 0
        # With no tenant bound, PostgreSQL returns unset (NULL) or an empty
        # string depending on the driver/session. Both must match no rows.
        assert connection.execute(
            text("SELECT current_setting('app.tenant_id', true)")
        ).scalar_one() in (None, "")


def test_tenant_sessions_cannot_read_each_other() -> None:
    _insert(TICKET_NW)
    _insert(TICKET_HD)
    with tenant_session("northwind") as session:
        assert tickets.get_ticket(session, "NW-X01") is not None
        assert tickets.get_ticket(session, "HD-X01") is None
        assert session.execute(text("SELECT count(*) FROM tickets")).scalar_one() == 1
    with tenant_session("harbor") as session:
        assert tickets.get_ticket(session, "HD-X01") is not None
        assert tickets.get_ticket(session, "NW-X01") is None
        assert session.execute(text("SELECT count(*) FROM tickets")).scalar_one() == 1


def test_cross_tenant_insert_is_blocked_by_rls() -> None:
    _insert(TICKET_NW)
    bad = TicketInput(
        id="HD-X02",
        tenant="northwind",
        customer_ref="C-2002",
        subject="Leak",
        body="A harbor transaction must not write a northwind row.",
        received_at=datetime(2026, 10, 20, tzinfo=UTC),
    )
    with pytest.raises(Exception) as excinfo:
        with tenant_session("harbor") as session:
            tickets.insert_ticket_once(session, bad)
    assert "row-level security" in str(excinfo.value).lower()


def test_unknown_tenant_is_rejected_and_logged(tmp_path) -> None:
    path = tmp_path / "unknown.jsonl"
    path.write_text(
        json.dumps(
            {
                "id": "ACME-1",
                "tenant": "acme",
                "customer_ref": "C-1",
                "subject": "Hello",
                "body": "Do you ship?",
                "received_at": "2026-10-20T09:00:00+05:30",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    report = ingest_file(path)
    assert report.rejected == 1
    assert report.inserted == 0
    with global_session() as session:
        rows = rejected.list_rejections(session)
    assert len(rows) == 1
    assert rows[0]["tenant_attempted"] == "acme"
    assert rows[0]["ticket_id"] == "ACME-1"
    with tenant_session("northwind") as session:
        assert tickets.get_ticket(session, "ACME-1") is None


def test_same_ticket_id_in_another_tenant_is_rejected(tmp_path) -> None:
    first = tmp_path / "first.jsonl"
    first.write_text(
        json.dumps(
            {
                "id": "COLLIDE-1",
                "tenant": "northwind",
                "customer_ref": "C-1",
                "subject": "One",
                "body": "First tenant.",
                "received_at": "2026-10-20T09:00:00+05:30",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    second = tmp_path / "second.jsonl"
    second.write_text(
        json.dumps(
            {
                "id": "COLLIDE-1",
                "tenant": "harbor",
                "customer_ref": "P-1",
                "subject": "Two",
                "body": "Second tenant.",
                "received_at": "2026-10-20T09:00:00+05:30",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert ingest_file(first).inserted == 1
    report = ingest_file(second)
    assert report.rejected == 1
    with global_session() as session:
        rows = rejected.list_rejections(session)
    assert any("different tenant" in row["reason"] for row in rows)
    with tenant_session("harbor") as session:
        assert tickets.get_ticket(session, "COLLIDE-1") is None
