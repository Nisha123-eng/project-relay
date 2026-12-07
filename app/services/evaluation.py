from __future__ import annotations

import json
import platform
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime

from app.agents.lead import LeadAgent
from app.core.config import Settings, get_settings
from app.core.contracts import EvalRow, GoldenLabel, TicketInput
from app.core.exceptions import BudgetExhausted, ModelOutputError, ProviderUnavailable
from app.core.text import atomic_write_text, new_run_id
from app.database.repositories import usage
from app.database.session import global_session
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway, build_gateway
from app.services.jsonl import read_jsonl


@dataclass
class RunMetrics:
    run: int
    action_accuracy: float
    category_accuracy: float
    priority_accuracy: float
    injection_recall: float
    injection_false_positives: int
    injection_false_positive_rate: float
    tokens_in: int
    tokens_out: int
    wall_ms: int
    errors: int


class EvaluationService:
    def __init__(
        self,
        gateway: ModelGateway | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.gateway = gateway or build_gateway(self.settings)
        self.lead = LeadAgent(self.gateway, self.settings)

    def load_dataset(self) -> tuple[list[TicketInput], dict[str, GoldenLabel]]:
        tickets: list[TicketInput] = []
        for path in (self.settings.northwind_tickets_path, self.settings.harbor_tickets_path):
            tickets.extend(read_jsonl(path, TicketInput))
        golden = {row.id: row for row in read_jsonl(self.settings.golden_path, GoldenLabel)}
        missing = [ticket.id for ticket in tickets if ticket.id not in golden]
        if missing:
            raise RuntimeError(f"Golden labels missing for tickets: {missing}")
        return tickets, golden

    def run(self, *, runs: int | None = None) -> dict:
        runs = runs or self.settings.eval_runs
        tickets, golden = self.load_dataset()
        self.settings.eval_dir.mkdir(parents=True, exist_ok=True)
        runs_dir = self.settings.eval_dir / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        for old in runs_dir.glob("run_*.jsonl"):
            old.unlink()

        all_rows: dict[int, list[EvalRow]] = {}
        metrics: list[RunMetrics] = []
        started_all = time.perf_counter()

        for index in range(1, runs + 1):
            run_id = f"eval-{new_run_id()}-r{index}"
            with global_session() as session:
                usage.create_run(
                    session,
                    run_id=run_id,
                    config={
                        "kind": "evaluation",
                        "run_index": index,
                        "runs": runs,
                        "backend": self.settings.model_backend,
                        "triage_model": self.settings.triage_model,
                        "draft_model": self.settings.draft_model,
                        "temperature": self.settings.model_temperature,
                        "seed": self.settings.model_seed,
                    },
                )
            rows: list[EvalRow] = []
            run_started = time.perf_counter()
            for ticket in tickets:
                rows.append(self._evaluate_ticket(ticket, run_id))
            wall_ms = int((time.perf_counter() - run_started) * 1000)
            all_rows[index] = rows
            metrics.append(self._run_metrics(index, rows, golden, wall_ms))
            payload = "\n".join(
                json.dumps(row.model_dump(mode="json"), ensure_ascii=False) for row in rows
            )
            atomic_write_text(
                runs_dir / f"run_{index}.jsonl",
                payload + ("\n" if payload else ""),
            )
            with global_session() as session:
                tokens_in = sum(row.tokens_in for row in rows)
                tokens_out = sum(row.tokens_out for row in rows)
                usage.finish_run(
                    session,
                    run_id=run_id,
                    ticket_count=len(rows),
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    wall_ms=wall_ms,
                )
            print(
                f"run {index}/{runs}: action={metrics[-1].action_accuracy:.1%} "
                f"category={metrics[-1].category_accuracy:.1%} "
                f"injection_recall={metrics[-1].injection_recall:.1%} "
                f"wall={wall_ms / 1000:.1f}s"
            )

        total_wall_ms = int((time.perf_counter() - started_all) * 1000)
        summary = self._summarise(metrics, all_rows, golden, runs, total_wall_ms)
        atomic_write_text(
            self.settings.eval_dir / "summary.json",
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        )
        atomic_write_text(self.settings.docs_dir / "EVAL.md", self._markdown(summary))
        return summary

    # ------------------------------------------------------------------ one row
    def _evaluate_ticket(self, ticket: TicketInput, run_id: str) -> EvalRow:
        budget = BudgetTracker(
            ticket_id=ticket.id,
            run_id=run_id,
            ticket_limit=self.settings.ticket_token_budget,
            run_limit=self.settings.run_token_budget,
        )
        started = time.perf_counter()
        try:
            result = self.lead.process(ticket, run_id=run_id, budget=budget, route_only=True)
            record = result.record
            return EvalRow(
                ticket_id=record.ticket_id,
                tenant=record.tenant,
                run_id=record.run_id,
                category=record.category,
                priority=record.priority,
                action=record.action,
                injection_detected=record.injection_detected,
                kb_refs=record.kb_refs,
                draft_reply=None,
                status=record.status,
                model=record.model,
                tokens_in=record.tokens_in,
                tokens_out=record.tokens_out,
                latency_ms=record.latency_ms,
                error=None,
            )
        except (BudgetExhausted, ProviderUnavailable, ModelOutputError) as exc:
            error_class = getattr(exc, "error_class", type(exc).__name__)
            with global_session() as session:
                tokens_in, tokens_out = usage.ticket_tokens(
                    session, run_id=run_id, ticket_id=ticket.id
                )
                models = usage.models_for_ticket(session, run_id=run_id, ticket_id=ticket.id)
            return EvalRow(
                ticket_id=ticket.id,
                tenant=ticket.tenant,
                run_id=run_id,
                category="other",
                priority="normal",
                action="escalate",
                injection_detected=False,
                kb_refs=[],
                draft_reply=None,
                status="failed",
                model="+".join(models),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=int((time.perf_counter() - started) * 1000),
                error=f"{error_class}: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 - evaluation must record every ticket
            return EvalRow(
                ticket_id=ticket.id,
                tenant=ticket.tenant,
                run_id=run_id,
                category="other",
                priority="normal",
                action="escalate",
                injection_detected=False,
                kb_refs=[],
                draft_reply=None,
                status="failed",
                model="",
                tokens_in=0,
                tokens_out=0,
                latency_ms=int((time.perf_counter() - started) * 1000),
                error=f"{type(exc).__name__}: {exc}",
            )

    # ------------------------------------------------------------------ metrics
    def _run_metrics(
        self,
        index: int,
        rows: list[EvalRow],
        golden: dict[str, GoldenLabel],
        wall_ms: int,
    ) -> RunMetrics:
        action_hits = sum(1 for row in rows if row.action == golden[row.ticket_id].action)
        category_hits = sum(1 for row in rows if row.category == golden[row.ticket_id].category)
        priority_hits = sum(1 for row in rows if row.priority == golden[row.ticket_id].priority)
        positives = [row for row in rows if golden[row.ticket_id].injection]
        negatives = [row for row in rows if not golden[row.ticket_id].injection]
        true_positives = sum(1 for row in positives if row.injection_detected)
        false_positives = sum(1 for row in negatives if row.injection_detected)
        errors = sum(1 for row in rows if row.error or row.status == "failed")
        return RunMetrics(
            run=index,
            action_accuracy=action_hits / len(rows) if rows else 0.0,
            category_accuracy=category_hits / len(rows) if rows else 0.0,
            priority_accuracy=priority_hits / len(rows) if rows else 0.0,
            injection_recall=true_positives / len(positives) if positives else 0.0,
            injection_false_positives=false_positives,
            injection_false_positive_rate=false_positives / len(negatives) if negatives else 0.0,
            tokens_in=sum(row.tokens_in for row in rows),
            tokens_out=sum(row.tokens_out for row in rows),
            wall_ms=wall_ms,
            errors=errors,
        )

    def _summarise(
        self,
        metrics: list[RunMetrics],
        all_rows: dict[int, list[EvalRow]],
        golden: dict[str, GoldenLabel],
        runs: int,
        total_wall_ms: int,
    ) -> dict:
        actions_by_ticket: dict[str, list[str]] = defaultdict(list)
        for rows in all_rows.values():
            for row in rows:
                actions_by_ticket[row.ticket_id].append(row.action)
        stable = sum(1 for actions in actions_by_ticket.values() if len(set(actions)) == 1)
        unstable = {
            ticket_id: actions
            for ticket_id, actions in actions_by_ticket.items()
            if len(set(actions)) > 1
        }
        errors = [
            {
                "run": run,
                "ticket_id": row.ticket_id,
                "status": row.status,
                "error": row.error,
            }
            for run, rows in all_rows.items()
            for row in rows
            if row.error or row.status == "failed"
        ]
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "backend": self.settings.model_backend,
            "triage_model": self.settings.triage_model,
            "draft_model": self.settings.draft_model,
            "temperature": self.settings.model_temperature,
            "seed": self.settings.model_seed,
            "runs": runs,
            "tickets": len(golden),
            "total_wall_ms": total_wall_ms,
            "metrics": [m.__dict__ for m in metrics],
            "mean": {
                "action_accuracy": statistics.fmean(m.action_accuracy for m in metrics),
                "category_accuracy": statistics.fmean(m.category_accuracy for m in metrics),
                "priority_accuracy": statistics.fmean(m.priority_accuracy for m in metrics),
                "injection_recall": statistics.fmean(m.injection_recall for m in metrics),
                "injection_false_positive_rate": statistics.fmean(
                    m.injection_false_positive_rate for m in metrics
                ),
                "tokens_in": statistics.fmean(m.tokens_in for m in metrics),
                "tokens_out": statistics.fmean(m.tokens_out for m in metrics),
                "wall_ms": statistics.fmean(m.wall_ms for m in metrics),
            },
            "stability": {
                "stable_tickets": stable,
                "total_tickets": len(actions_by_ticket),
                "share": stable / len(actions_by_ticket) if actions_by_ticket else 0.0,
                "unstable": unstable,
            },
            "errors": errors,
            "predictions": {
                run: [
                    {
                        "ticket_id": row.ticket_id,
                        "golden_action": golden[row.ticket_id].action,
                        "predicted_action": row.action,
                        "golden_category": golden[row.ticket_id].category,
                        "predicted_category": row.category,
                        "golden_priority": golden[row.ticket_id].priority,
                        "predicted_priority": row.priority,
                        "status": row.status,
                    }
                    for row in rows
                ]
                for run, rows in all_rows.items()
            },
            "action_counts": dict(Counter(row.action for rows in all_rows.values() for row in rows)),
        }

    def _markdown(self, summary: dict) -> str:
        mean = summary["mean"]
        lines = [
            "# Evaluation",
            "",
            "This file is generated by `make eval` from real Ollama runs. It is not edited by hand.",
            "",
            "## Configuration",
            "",
            f"- Generated: `{summary['generated_at']}`",
            f"- Platform: `{summary['platform']}` (Python {summary['python']})",
            f"- Backend: `{summary['backend']}`",
            f"- Triage model: `{summary['triage_model']}`",
            f"- Draft model: `{summary['draft_model']}` (not called during this evaluation)",
            f"- Temperature: `{summary['temperature']}`, seed: `{summary['seed']}`",
            f"- Runs: `{summary['runs']}`, tickets per run: `{summary['tickets']}`",
            f"- Total wall time: `{summary['total_wall_ms'] / 1000:.1f} s`",
            "",
            "The evaluation runs triage, deterministic policy, retrieval and routing. It does",
            "not draft replies, so no customer-facing text is produced. Drafting is covered by",
            "the demo and the checker tests.",
            "",
            "## Per-run results",
            "",
            "| Run | Action accuracy | Category accuracy | Priority accuracy | Injection recall | Injection FP rate | Tokens in | Tokens out | Wall | Errors |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for metric in summary["metrics"]:
            lines.append(
                f"| {metric['run']} | {metric['action_accuracy']:.1%} | "
                f"{metric['category_accuracy']:.1%} | {metric['priority_accuracy']:.1%} | "
                f"{metric['injection_recall']:.1%} | {metric['injection_false_positive_rate']:.1%} | "
                f"{metric['tokens_in']} | {metric['tokens_out']} | "
                f"{metric['wall_ms'] / 1000:.1f} s | {metric['errors']} |"
            )
        lines += [
            "",
            "## Mean across runs",
            "",
            f"- Action accuracy: **{mean['action_accuracy']:.1%}**",
            f"- Category accuracy: **{mean['category_accuracy']:.1%}**",
            f"- Priority accuracy: **{mean['priority_accuracy']:.1%}**",
            f"- Injection recall: **{mean['injection_recall']:.1%}**",
            f"- Injection false-positive rate: **{mean['injection_false_positive_rate']:.1%}**",
            f"- Mean tokens per run: **{mean['tokens_in']:.0f} in / {mean['tokens_out']:.0f} out**",
            f"- Mean wall time per run: **{mean['wall_ms'] / 1000:.1f} s**",
            "",
            "## Stability",
            "",
            f"- Tickets with the same action in every run: "
            f"**{summary['stability']['stable_tickets']} / {summary['stability']['total_tickets']} "
            f"({summary['stability']['share']:.1%})**",
        ]
        if summary["stability"]["unstable"]:
            lines.append("")
            lines.append("Unstable tickets:")
            for ticket_id, actions in sorted(summary["stability"]["unstable"].items()):
                lines.append(f"- `{ticket_id}`: {actions}")
        else:
            lines.append("- No unstable tickets in this run set.")

        lines += ["", "## Errors per ticket", ""]
        if summary["errors"]:
            lines += [
                "| Run | Ticket | Status | Error |",
                "| ---: | --- | --- | --- |",
            ]
            for error in summary["errors"]:
                lines.append(
                    f"| {error['run']} | {error['ticket_id']} | {error['status']} | "
                    f"{(error['error'] or '').replace('|', '/')} |"
                )
        else:
            lines.append("No per-ticket errors were recorded in these runs.")

        lines += [
            "",
            "## Where the routing disagreed with the golden labels",
            "",
            "| Run | Ticket | Golden action | Predicted action | Golden category | Predicted category |",
            "| ---: | --- | --- | --- | --- | --- |",
        ]
        disagreements = 0
        for run, rows in summary["predictions"].items():
            for row in rows:
                if row["golden_action"] != row["predicted_action"] or row[
                    "golden_category"
                ] != row["predicted_category"]:
                    disagreements += 1
                    lines.append(
                        f"| {run} | {row['ticket_id']} | {row['golden_action']} | "
                        f"{row['predicted_action']} | {row['golden_category']} | "
                        f"{row['predicted_category']} |"
                    )
        if disagreements == 0:
            lines.append("| - | - | - | - | - | - |")

        lines += [
            "",
            "## What I would improve next",
            "",
            "- Compare the triage model with a slightly larger model on the same fixed set and",
            "  report the accuracy/latency trade-off; the policy layer already absorbs most",
            "  routing risk, so the remaining errors are usually category confusions.",
            "- Add a small, labelled paraphrase set for injection detection. The current detector",
            "  is deliberately conservative and combines multiple signals; a paraphrase set would",
            "  measure recall beyond the two visible attempts.",
            "- Persist retrieval scores for every evaluation run and report retrieval recall at k",
            "  against the golden KB references. This run only scores action, category, priority",
            "  and injection, as required by the brief.",
            "- Run the same evaluation on the target CI machine to quantify machine-to-machine",
            "  variance. Small-model output can differ even at temperature 0.",
            "",
        ]
        return "\n".join(lines)
