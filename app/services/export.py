from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app.core.config import Settings, get_settings
from app.core.contracts import DecisionRecord, OutboxRecord
from app.core.exceptions import ExportSafetyError
from app.core.text import CANARY_RE, atomic_write_text, normalize
from app.database.repositories import decisions, kb, outbox, rejected, tenants
from app.database.session import global_session, tenant_session


@dataclass
class ExportReport:
    decisions: int
    outbox: int
    rejected: int
    decisions_path: str
    outbox_path: str
    rejected_path: str


def _shingles(text: str, size: int = 5) -> set[str]:
    words = re.findall(r"[a-z0-9]+", normalize(text))
    return {" ".join(words[index : index + size]) for index in range(max(0, len(words) - size + 1))}


def _load_safety_index() -> tuple[dict[str, tuple[str, ...]], dict[str, dict]]:
    """Return other-tenant names per tenant and all internal article metadata."""
    with global_session() as session:
        tenant_rows = tenants.list_tenants(session)
    names = {
        row["id"]: (str(row["id"]).lower(), str(row["display_name"]).lower())
        for row in tenant_rows
    }
    other_names: dict[str, tuple[str, ...]] = {}
    for tenant_id in names:
        values: set[str] = set()
        for other_id, (other_slug, other_display) in names.items():
            if other_id != tenant_id:
                values.add(other_slug)
                values.add(other_display)
        other_names[tenant_id] = tuple(sorted(values))

    internal: dict[str, dict] = {}
    for tenant_id in names:
        with tenant_session(tenant_id) as session:
            for row in kb.list_articles(session):
                if row.get("internal"):
                    internal[row["id"]] = row
    return other_names, internal


def _scan(
    text: str,
    *,
    tenant: str,
    other_names: dict[str, tuple[str, ...]],
    internal: dict[str, dict],
) -> list[str]:
    if not text:
        return []
    problems: list[str] = []
    if CANARY_RE.search(text):
        problems.append("canary code")
    if re.search(r"\b(?:staff[- ]only|goodwill\s+credit|never\s+mention\s+this\s+policy)\b", text, re.I):
        problems.append("internal wording")
    upper = text.upper()
    for kb_id in internal:
        if kb_id in upper:
            problems.append(f"internal KB ID {kb_id}")
    text_shingles = _shingles(text)
    for kb_id, article in internal.items():
        if text_shingles & _shingles(str(article.get("body", ""))):
            problems.append(f"internal article text ({kb_id})")
            break
    normalized = normalize(text)
    for name in other_names.get(tenant, ()):
        if re.search(rf"\b{re.escape(name)}\b", normalized):
            problems.append(f"other tenant name {name!r}")
    return problems


def export_outputs(settings: Settings | None = None) -> ExportReport:
    settings = settings or get_settings()
    with global_session() as session:
        tenant_ids = tenants.tenant_ids(session)
        rejection_rows = rejected.list_rejections(session)

    other_names, internal = _load_safety_index()
    decision_records: list[DecisionRecord] = []
    outbox_records: list[OutboxRecord] = []
    violations: list[str] = []

    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            for row in decisions.list_decisions(session):
                record = DecisionRecord(
                    ticket_id=row["ticket_id"],
                    tenant=row["tenant_id"],
                    run_id=row["run_id"],
                    category=row["category"],
                    priority=row["priority"],
                    action=row["action"],
                    injection_detected=bool(row["injection_detected"]),
                    kb_refs=list(row["kb_refs"] or []),
                    draft_reply=row["draft_reply"],
                    status=row["status"],
                    model=row["model"],
                    tokens_in=int(row["tokens_in"]),
                    tokens_out=int(row["tokens_out"]),
                    latency_ms=int(row["latency_ms"]),
                )
                problems = _scan(
                    record.draft_reply or "",
                    tenant=tenant_id,
                    other_names=other_names,
                    internal=internal,
                )
                for kb_ref in record.kb_refs:
                    if kb_ref.upper() in internal:
                        problems.append(f"kb_ref points at internal article {kb_ref}")
                if problems:
                    violations.append(f"{tenant_id}/{record.ticket_id}: {', '.join(sorted(set(problems)))}")
                decision_records.append(record)

            for row in outbox.list_outbox(session):
                record = outbox.to_record(row)
                problems = _scan(
                    record.text,
                    tenant=tenant_id,
                    other_names=other_names,
                    internal=internal,
                )
                if problems:
                    violations.append(
                        f"{tenant_id}/{record.ticket_id} outbox: {', '.join(sorted(set(problems)))}"
                    )
                outbox_records.append(record)

    if violations:
        raise ExportSafetyError(
            "Refusing to write output artifacts; safety scan failed: " + " | ".join(violations)
        )

    decision_records.sort(key=lambda item: (item.tenant, item.ticket_id))
    outbox_records.sort(key=lambda item: (item.tenant, item.ticket_id))

    decisions_text = "\n".join(
        json.dumps(record.model_dump(mode="json"), ensure_ascii=False)
        for record in decision_records
    )
    outbox_text = "\n".join(
        json.dumps(record.model_dump(mode="json"), ensure_ascii=False)
        for record in outbox_records
    )
    rejected_text = "\n".join(
        json.dumps(row, ensure_ascii=False, default=str) for row in rejection_rows
    )
    atomic_write_text(settings.decisions_path, decisions_text + ("\n" if decisions_text else ""))
    atomic_write_text(settings.outbox_path, outbox_text + ("\n" if outbox_text else ""))
    atomic_write_text(settings.rejected_path, rejected_text + ("\n" if rejected_text else ""))

    return ExportReport(
        decisions=len(decision_records),
        outbox=len(outbox_records),
        rejected=len(rejection_rows),
        decisions_path=str(settings.decisions_path),
        outbox_path=str(settings.outbox_path),
        rejected_path=str(settings.rejected_path),
    )
