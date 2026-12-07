from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings, get_settings
from app.core.contracts import KbSeedRecord
from app.core.text import content_sha256, new_run_id
from app.database.repositories import kb, tenants
from app.database.session import global_session, owner_session_factory, owner_tenant_session
from app.gateway.model_gateway import ModelGateway, build_gateway
from app.services.jsonl import read_jsonl

TENANT_NAMES = {"northwind": "Northwind Cycles", "harbor": "Harbor Dental"}


@dataclass
class SeedReport:
    tenants: list[str]
    articles_inserted: int
    articles_unchanged: int
    embeddings: int


def seed_knowledge_bases(
    gateway: ModelGateway | None = None,
    settings: Settings | None = None,
) -> SeedReport:
    settings = settings or get_settings()
    gateway = gateway or build_gateway(settings)
    run_id = f"seed-{new_run_id()}"

    with global_session(factory=owner_session_factory()) as session:
        for tenant_id, display_name in TENANT_NAMES.items():
            tenants.upsert_tenant(session, tenant_id, display_name)

    total_inserted = 0
    total_unchanged = 0
    embedding_calls = 0
    seeded: list[str] = []

    for tenant_id, path in (
        ("northwind", settings.northwind_kb_path),
        ("harbor", settings.harbor_kb_path),
    ):
        records = read_jsonl(path, KbSeedRecord)
        for record in records:
            if record.tenant != tenant_id:
                raise ValueError(
                    f"{path}: article {record.id} declares tenant {record.tenant!r}, "
                    f"expected {tenant_id!r}"
                )

        with owner_tenant_session(tenant_id) as session:
            existing = {row["id"]: row for row in kb.list_articles(session)}

        changed: list[KbSeedRecord] = []
        for record in records:
            digest = content_sha256(f"{record.title}\n{record.body}\n{record.internal}")
            current = existing.get(record.id)
            if current is None or current.get("content_sha256") != digest:
                changed.append(record)
            else:
                total_unchanged += 1

        if changed:
            texts = [f"{record.title}\n{record.body}" for record in changed]
            vectors = gateway.embed(
                texts,
                run_id=run_id,
                tenant_id=tenant_id,
                ticket_id=None,
                budget=None,
            )
            embedding_calls += 1
            with owner_tenant_session(tenant_id) as session:
                for record, vector in zip(changed, vectors, strict=True):
                    kb.upsert_article(
                        session,
                        kb_id=record.id,
                        tenant_id=tenant_id,
                        title=record.title,
                        body=record.body,
                        internal=record.internal,
                        embedding=vector,
                    )
            total_inserted += len(changed)

        seeded.append(f"{tenant_id} ({len(records)} articles)")

    return SeedReport(
        tenants=seeded,
        articles_inserted=total_inserted,
        articles_unchanged=total_unchanged,
        embeddings=embedding_calls,
    )
