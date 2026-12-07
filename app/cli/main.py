from __future__ import annotations

import json
from typing import Literal

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from app.core.config import get_settings
from app.core.exceptions import RelayError
from app.core.logging import configure_logging
from app.gateway.model_gateway import build_gateway
from app.queue.worker import QueueWorker
from app.services.approval import ApprovalService
from app.services.db import ensure_database_ready
from app.services.demo import run_demo
from app.services.evaluation import EvaluationService
from app.services.export import export_outputs
from app.services.ingest import ingest_file
from app.services.reports import client_report, internal_report
from app.services.seed import seed_knowledge_bases

app = typer.Typer(
    name="relay",
    help="Project Relay — multi-agent support desk with human approval.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(help="Database bootstrap and migrations.", no_args_is_help=True)
approval_app = typer.Typer(help="Human approval queue.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(approval_app, name="approval")

console = Console()


def _fail(exc: Exception) -> None:
    console.print(f"[bold red]Error:[/bold red] {exc}")
    raise typer.Exit(code=1)


@app.callback()
def _callback() -> None:
    configure_logging()


# --------------------------------------------------------------------------- db
@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create the database/roles if needed and run migrations to head."""
    try:
        ensure_database_ready()
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    console.print("[green]Database is at the latest migration.[/green]")


# --------------------------------------------------------------------------- seed
@app.command()
def seed() -> None:
    """Seed both tenant knowledge bases with embeddings (idempotent)."""
    try:
        ensure_database_ready()
        settings = get_settings()
        report = seed_knowledge_bases(build_gateway(settings), settings)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    console.print(
        f"Seeded {', '.join(report.tenants)}; "
        f"{report.articles_inserted} written, {report.articles_unchanged} unchanged."
    )


# --------------------------------------------------------------------------- run
@app.command()
def run(
    inbox: str = typer.Option(..., "--inbox", help="Path to a ticket JSONL file."),
    no_export: bool = typer.Option(False, "--no-export", help="Skip writing out/ artifacts."),
) -> None:
    """Process any ticket file in the Appendix B input format."""
    try:
        ensure_database_ready()
        settings = get_settings()
        gateway = build_gateway(settings)
        seed_knowledge_bases(gateway, settings)
        report = ingest_file(inbox, settings=settings)
        console.print(
            f"Ingest: {report.inserted} new, {report.duplicates} duplicate, "
            f"{report.rejected} rejected."
        )
        for detail in report.rejected_details:
            console.print(f"[yellow]rejected[/yellow] {detail}")
        worker = QueueWorker(gateway, settings=settings)
        worker_report = worker.process_queue()
        console.print(
            f"Worker: claimed={worker_report.claimed} completed={worker_report.completed} "
            f"skipped={worker_report.skipped} retried={worker_report.retried} "
            f"dead={worker_report.dead}."
        )
        if not no_export:
            export_report = export_outputs(settings)
            console.print(
                f"Exported decisions={export_report.decisions} outbox={export_report.outbox} "
                f"rejected={export_report.rejected}."
            )
        pending = ApprovalService(gateway, settings).list_pending()
        console.print(f"Pending approval: {len(pending)} ticket(s).")
    except RelayError as exc:
        _fail(exc)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


# --------------------------------------------------------------------------- work
@app.command()
def work(
    watch: bool = typer.Option(False, "--watch", help="Keep polling instead of exiting when empty."),
    max_jobs: int | None = typer.Option(None, "--max-jobs", min=1),
    no_export: bool = typer.Option(False, "--no-export", help="Skip writing out/ artifacts."),
) -> None:
    """Run the durable queue worker (leases, retries, dead-letter)."""
    try:
        ensure_database_ready()
        settings = get_settings()
        gateway = build_gateway(settings)
        report = QueueWorker(gateway, settings=settings).process_queue(
            watch=watch, max_jobs=max_jobs
        )
        console.print(
            f"Worker run {report.run_id}: claimed={report.claimed} completed={report.completed} "
            f"skipped={report.skipped} retried={report.retried} dead={report.dead}."
        )
        if not no_export:
            export_outputs(settings)
    except KeyboardInterrupt as exc:
        console.print("[yellow]Interrupted; in-flight leases will expire.[/yellow]")
        raise typer.Exit(code=130) from exc
    except RelayError as exc:
        _fail(exc)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


# --------------------------------------------------------------------------- demo
@app.command()
def demo() -> None:
    """One command: database, migrations, seed, both inboxes, decisions and queue."""
    try:
        run_demo(console=console)
    except RelayError as exc:
        _fail(exc)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


# --------------------------------------------------------------------------- approval
@approval_app.command("list")
def approval_list() -> None:
    """List every ticket waiting for a human decision."""
    try:
        service = ApprovalService()
        pending = service.list_pending()
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    if not pending:
        console.print("No tickets are pending approval.")
        return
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
            str(row["subject"])[:60],
        )
    console.print(table)


@approval_app.command("show")
def approval_show(
    ticket_id: str = typer.Argument(...),
    tenant: str | None = typer.Option(None, "--tenant"),
) -> None:
    """Show the ticket, draft, decision, audit trail and case."""
    try:
        service = ApprovalService()
        details = service.show(ticket_id, tenant)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    ticket = details["ticket"] or {}
    decision = details["decision"] or {}
    workflow = details["workflow"] or {}
    draft = details["draft"]
    console.print(
        Panel(
            f"[bold]{ticket.get('subject', '')}[/bold]\n"
            f"tenant={details['tenant']}  ticket={ticket_id}  customer={ticket.get('customer_ref', '')}\n\n"
            f"{ticket.get('body', '')}",
            title="Ticket",
        )
    )
    console.print(
        Panel(
            f"state={workflow.get('state')}  category={decision.get('category')}  "
            f"priority={decision.get('priority')}  action={decision.get('action')}  "
            f"injection={decision.get('injection_detected')}  status={decision.get('status')}\n"
            f"kb_refs={decision.get('kb_refs')}  model={decision.get('model')}  "
            f"tokens={decision.get('tokens_in')}/{decision.get('tokens_out')}  "
            f"latency={decision.get('latency_ms')} ms",
            title="Decision",
        )
    )
    if draft:
        console.print(
            Panel(
                f"[bold]version {draft['version']} — {draft['status']}[/bold]\n\n{draft['text']}",
                title="Draft",
            )
        )
        checker = draft.get("checker_result") or {}
        console.print(
            f"Checker passed={checker.get('passed')} word_count={checker.get('word_count')}"
        )
    if details["case"]:
        console.print(Panel(json.dumps(details["case"], indent=2, default=str), title="Case"))
    if details["outbox"]:
        console.print(Panel(json.dumps(details["outbox"], indent=2, default=str), title="Outbox"))

    audit_table = Table(title="Audit trail")
    for column in ("When", "Actor", "Event", "Reason"):
        audit_table.add_column(column)
    for event in details["audit"]:
        audit_table.add_row(
            str(event["created_at"]),
            str(event["actor"]),
            str(event["event"]),
            str(event.get("reason") or "")[:80],
        )
    console.print(audit_table)


@approval_app.command("approve")
def approval_approve(
    ticket_id: str = typer.Argument(...),
    tenant: str | None = typer.Option(None, "--tenant"),
    approved_by: str | None = typer.Option(None, "--by"),
) -> None:
    """Approve a pending draft and write the outbox exactly once."""
    try:
        service = ApprovalService()
        outcome = service.approve(ticket_id, approved_by=approved_by, tenant=tenant)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    if outcome.idempotent:
        console.print(f"[yellow]Already approved.[/yellow] Outbox row for {ticket_id}:")
    else:
        console.print(f"[green]Approved {ticket_id}.[/green]")
    console.print(json.dumps(outcome.outbox, indent=2, default=str))


@approval_app.command("reject")
def approval_reject(
    ticket_id: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason", help="Required rejection reason."),
    tenant: str | None = typer.Option(None, "--tenant"),
    rejected_by: str | None = typer.Option(None, "--by"),
) -> None:
    """Reject a draft. The first rejection triggers one redraft; the second escalates."""
    try:
        service = ApprovalService()
        outcome = service.reject(
            ticket_id, reason=reason, rejected_by=rejected_by, tenant=tenant
        )
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    if outcome.state == "pending_approval":
        console.print(f"[yellow]Rejected {ticket_id}; one redraft is waiting for approval.[/yellow]")
        if outcome.draft:
            console.print(Panel(str(outcome.draft.get("text", "")), title="New draft"))
    elif outcome.state == "escalated":
        console.print(f"[red]{ticket_id} was rejected twice and is now escalated.[/red]")
        if outcome.case:
            console.print(json.dumps(outcome.case, indent=2, default=str))
    else:
        console.print(f"Ticket {ticket_id} is now {outcome.state}.")


# --------------------------------------------------------------------------- eval
@app.command()
def eval(
    runs: int = typer.Option(5, "--runs", min=1, max=20),
) -> None:
    """Run triage and routing over the golden set and generate docs/EVAL.md."""
    try:
        ensure_database_ready()
        settings = get_settings()
        gateway = build_gateway(settings)
        seed_knowledge_bases(gateway, settings)
        summary = EvaluationService(gateway, settings).run(runs=runs)
    except RelayError as exc:
        _fail(exc)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)
    console.print(
        f"[green]Evaluation complete.[/green] "
        f"action={summary['mean']['action_accuracy']:.1%} "
        f"category={summary['mean']['category_accuracy']:.1%} "
        f"injection recall={summary['mean']['injection_recall']:.1%} "
        f"stability={summary['stability']['share']:.1%}"
    )
    console.print("Wrote eval/runs/run_*.jsonl, eval/summary.json and docs/EVAL.md.")


# --------------------------------------------------------------------------- report
@app.command()
def report(
    view: Literal["internal", "client"] = typer.Option("internal", "--view"),
    tenant: str | None = typer.Option(None, "--tenant", help="Required for --view client."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Internal operations view or client-safe outcomes view."""
    try:
        ensure_database_ready()
        if view == "internal":
            result = internal_report(console=console)
        else:
            if not tenant:
                raise typer.BadParameter("--tenant is required for --view client")
            result = client_report(tenant, console=console, as_json=as_json)
        if as_json and view == "internal":
            print(json.dumps(result, indent=2, default=str))
    except RelayError as exc:
        _fail(exc)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


if __name__ == "__main__":
    app()
