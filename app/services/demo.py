from __future__ import annotations

import time
from collections import Counter

from rich.console import Console
from rich.table import Table

from app.agents.lead import LeadAgent  # noqa: F401 - kept for type-aware readers
from app.core.config import Settings, get_settings
from app.core.text import format_duration_ms
from app.database.repositories import cases, decisions, outbox, tenants
from app.database.session import global_session, tenant_session
from app.gateway.model_gateway import build_gateway
from app.queue.worker import QueueWorker
from app.services.approval import ApprovalService
from app.services.db import ensure_database_ready
from app.services.export import export_outputs
from app.services.ingest import ingest_known_inboxes
from app.services.seed import seed_knowledge_bases


def run_demo(*, console: Console | None = None, settings: Settings | None = None) -> dict:
    console = console or Console()
    settings = settings or get_settings()
    started = time.perf_counter()

    console.rule("Project Relay — demo")
    console.print("1/6  Preparing database (bootstrap + migrations)")
    ensure_database_ready()

    gateway = build_gateway(settings)
    console.print("2/6  Seeding tenant KBs with embeddings")
    seed_report = seed_knowledge_bases(gateway, settings)
    console.print(
        f"     {seed_report.articles_inserted} articles written, "
        f"{seed_report.articles_unchanged} already current; "
        f"{seed_report.embeddings} embedding batch(es)"
    )

    console.print("3/6  Ingesting both inboxes")
    ingest_reports = ingest_known_inboxes(settings)
    for tenant_id, report in ingest_reports.items():
        console.print(
            f"     {tenant_id}: {report.inserted} new, {report.duplicates} duplicate, "
            f"{report.rejected} rejected"
        )

    console.print("4/6  Processing queued tickets with the agent fleet")
    worker = QueueWorker(gateway, settings=settings)
    worker_report = worker.process_queue()
    console.print(
        f"     claimed={worker_report.claimed} completed={worker_report.completed} "
        f"skipped={worker_report.skipped} retried={worker_report.retried} "
        f"dead={worker_report.dead} wall={format_duration_ms(worker_report.wall_ms)}"
    )

    console.print("5/6  Exporting decisions, outbox and rejections")
    export_report = export_outputs(settings)
    console.print(
        f"     decisions={export_report.decisions} outbox={export_report.outbox} "
        f"rejected={export_report.rejected}"
    )

    console.print("6/6  Approval queue and escalations")
    with global_session() as session:
        tenant_ids = tenants.tenant_ids(session)
    decision_rows: list[dict] = []
    case_rows: list[dict] = []
    outbox_count = 0
    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            decision_rows.extend(decisions.list_decisions(session))
            for row in cases.list_cases(session):
                item = dict(row)
                item["tenant"] = tenant_id
                case_rows.append(item)
            outbox_count += len(outbox.list_outbox(session))

    approval_service = ApprovalService(gateway, settings)
    pending = approval_service.list_pending()

    status_counts = Counter(row["status"] for row in decision_rows)
    action_counts = Counter(row["action"] for row in decision_rows)
    console.print(
        f"     decisions by status: {dict(sorted(status_counts.items()))}\n"
        f"     decisions by action: {dict(sorted(action_counts.items()))}\n"
        f"     outbox rows: {outbox_count} (approval is required before any send)"
    )

    if pending:
        table = Table(title=f"Pending approval ({len(pending)})")
        for column in ("Tenant", "Ticket", "Category", "Priority", "Action", "Subject"):
            table.add_column(column)
        for row in pending:
            table.add_row(
                str(row["tenant"]),
                str(row["ticket_id"]),
                str(row["category"]),
                str(row["priority"]),
                str(row["action"]),
                str(row["subject"])[:48],
            )
        console.print(table)
    else:
        console.print("     No tickets are waiting for approval.")

    if case_rows:
        table = Table(title=f"Cases for a human ({len(case_rows)})")
        for column in ("Tenant", "Ticket", "Owner", "Severity", "Reason"):
            table.add_column(column)
        for row in case_rows:
            table.add_row(
                str(row["tenant"]),
                str(row["ticket_id"]),
                str(row["owner"]),
                str(row["severity"]),
                str(row["reason"])[:80],
            )
        console.print(table)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    console.print(
        f"\n[bold green]Demo complete[/bold green] in {format_duration_ms(elapsed_ms)}. "
        "Nothing was sent to a customer; approve explicitly with "
        "`relay approval approve <ticket>`."
    )

    return {
        "seed": seed_report,
        "ingest": ingest_reports,
        "worker": worker_report,
        "export": export_report,
        "pending": pending,
        "cases": case_rows,
        "status_counts": dict(status_counts),
        "action_counts": dict(action_counts),
        "outbox": outbox_count,
        "elapsed_ms": elapsed_ms,
    }
