from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session


def list_tenants(session: Session) -> list[dict]:
    rows = session.execute(text("SELECT id, display_name FROM tenants ORDER BY id")).mappings().all()
    return [dict(row) for row in rows]


def tenant_ids(session: Session) -> list[str]:
    return [row["id"] for row in list_tenants(session)]


def tenant_exists(session: Session, tenant_id: str) -> bool:
    found = session.execute(
        text("SELECT 1 FROM tenants WHERE id = :tenant_id"), {"tenant_id": tenant_id}
    ).first()
    return found is not None


def upsert_tenant(session: Session, tenant_id: str, display_name: str) -> None:
    session.execute(
        text(
            """
            INSERT INTO tenants (id, display_name)
            VALUES (:tenant_id, :display_name)
            ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name
            """
        ),
        {"tenant_id": tenant_id, "display_name": display_name},
    )
