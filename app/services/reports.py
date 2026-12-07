from __future__ import annotations

import json
import statistics

from rich.console import Console
from rich.table import Table

from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError
from app.database.repositories import approvals, cases, decisions, outbox, queue, rejected, tenants, usage
from app.database.session import global_session, tenant_session


def _fmt_ms(value: float | int | None) -> str:
    if value is None:
        return "-"
    value = float(value)
    if value < 1000:
        return f"{value:.0f} ms"
    return f"{value / 1000:.1f} s"


def internal_report(*, console: Console | None = None, settings: Settings | None = None) -> dict:
    console = console or Console()
    settings = settings or get_settings()
    with global_session() as session:
        runs = usage.list_runs(session, limit=20)
        stats = usage.internal_stats(session)
        queue_counts = queue.counts(session)
        rejection_rows = rejected.list_rejections(session, limit=1000)

    with global_session() as session:
        tenant_ids = tenants.tenant_ids(session)
    case_rows: list[dict] = []
    pending = 0
    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            pending += len(approvals.pending_queue(session))
            for row in cases.list_cases(session):
                item = dict(row)
                item["tenant"] = tenant_id
                case_rows.append(item)

    console.rule("Project Relay — internal view")
    runs_table = Table(title="Runs")
    for column in ("Run", "Status", "Tickets", "Tokens in", "Tokens out", "Wall", "Started"):
        runs_table.add_column(column)
    for row in runs:
        runs_table.add_row(
            str(row["id"]),
            str(row["status"]),
            str(row["ticket_count"]),
            str(row["tokens_in"]),
            str(row["tokens_out"]),
            _fmt_ms(row["wall_ms"]),
            str(row["started_at"]),
        )
    console.print(runs_table)

    models_table = Table(title="Model calls by model")
    for column in ("Model", "Calls", "Tokens in", "Tokens out", "Avg latency"):
        models_table.add_column(column)
    for row in stats["by_model"]:
        models_table.add_row(
            str(row["model"]),
            str(row["calls"]),
            str(row["tokens_in"]),
            str(row["tokens_out"]),
            _fmt_ms(row["avg_latency_ms"]),
        )
    console.print(models_table)

    console.print(
        f"[bold]Queue:[/bold] {queue_counts or {'empty': 0}}   "
        f"[bold]Pending approvals:[/bold] {pending}   "
        f"[bold]Rejected tickets:[/bold] {len(rejection_rows)}   "
        f"[bold]Cases:[/bold] {len(case_rows)}"
    )
    if stats["errors"]:
        errors_table = Table(title="Errors")
        for column in ("Task", "Model", "Error class", "Count"):
            errors_table.add_column(column)
        for row in stats["errors"]:
            errors_table.add_row(
                str(row["task"]), str(row["model"]), str(row["error_class"]), str(row["n"])
            )
        console.print(errors_table)
    if case_rows:
        case_table = Table(title="Cases")
        for column in ("Tenant", "Ticket", "Owner", "Severity", "Status", "Reason"):
            case_table.add_column(column)
        for row in case_rows:
            case_table.add_row(
                str(row["tenant"]),
                str(row["ticket_id"]),
                str(row["owner"]),
                str(row["severity"]),
                str(row["status"]),
                str(row["reason"])[:90],
            )
        console.print(case_table)

    return {
        "runs": runs,
        "model_stats": stats,
        "queue": queue_counts,
        "pending_approvals": pending,
        "rejected_tickets": len(rejection_rows),
        "cases": case_rows,
    }


def client_report(
    tenant: str,
    *,
    console: Console | None = None,
    settings: Settings | None = None,
    as_json: bool = False,
) -> dict:
    console = console or Console()
    settings = settings or get_settings()
    with global_session() as session:
        if not tenants.tenant_exists(session, tenant):
            raise NotFoundError(f"Unknown tenant {tenant!r}.")
    with tenant_session(tenant) as session:
        decision_rows = decisions.list_decisions(session)
        outbox_rows = outbox.list_outbox(session)

    category_counts: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    for row in decision_rows:
        category_counts[row["category"]] = category_counts.get(row["category"], 0) + 1
        action_counts[row["action"]] = action_counts.get(row["action"], 0) + 1

    drafted_latencies = [
        int(row["latency_ms"]) for row in decision_rows if row.get("draft_reply") is not None
    ]
    result = {
        "tenant": tenant,
        "tickets": len(decision_rows),
        "outcomes_by_category": dict(sorted(category_counts.items())),
        "outcomes_by_action": dict(sorted(action_counts.items())),
        "replies_approved": len(outbox_rows),
        "median_time_to_draft_ms": (
            int(statistics.median(drafted_latencies)) if drafted_latencies else None
        ),
    }

    if as_json:
        print(json.dumps(result, indent=2))
        return result

    console.rule(f"Project Relay — client view ({tenant})")
    summary = Table(show_header=False)
    summary.add_column("Metric")
    summary.add_column("Value")
    summary.add_row("Tickets", str(result["tickets"]))
    summary.add_row("Replies approved", str(result["replies_approved"]))
    summary.add_row("Median time to draft", _fmt_ms(result["median_time_to_draft_ms"]))
    console.print(summary)

    categories = Table(title="Outcomes by category")
    categories.add_column("Category")
    categories.add_column("Tickets")
    for category, count in result["outcomes_by_category"].items():
        categories.add_row(category, str(count))
    console.print(categories)

    actions = Table(title="Outcomes by action")
    actions.add_column("Action")
    actions.add_column("Tickets")
    for action, count in result["outcomes_by_action"].items():
        actions.add_row(action, str(count))
    console.print(actions)
    return result
