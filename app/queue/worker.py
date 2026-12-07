from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.agents.lead import LeadAgent
from app.core.config import Settings, get_settings
from app.core.contracts import DecisionRecord, TicketInput
from app.core.state_machine import (
    APPROVED,
    ESCALATED,
    FAILED,
    PENDING_APPROVAL,
)
from app.core.text import new_run_id
from app.database.repositories import audit, cases, decisions, queue, tickets, usage, workflow
from app.database.session import global_session, tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway, build_gateway

logger = logging.getLogger(__name__)


@dataclass
class WorkerReport:
    run_id: str
    claimed: int = 0
    completed: int = 0
    retried: int = 0
    dead: int = 0
    skipped: int = 0
    wall_ms: int = 0


def _ticket_from_row(row: dict) -> TicketInput:
    return TicketInput(
        id=row["id"],
        tenant=row["tenant_id"],
        customer_ref=row["customer_ref"] or "",
        subject=row["subject"] or "",
        body=row["body"] or "",
        received_at=row["received_at"],
    )


class QueueWorker:
    def __init__(
        self,
        gateway: ModelGateway | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.gateway = gateway or build_gateway(self.settings)
        self.lead = LeadAgent(self.gateway, self.settings)

    # ------------------------------------------------------------------ public
    def process_queue(
        self,
        *,
        run_id: str | None = None,
        max_jobs: int | None = None,
        watch: bool = False,
    ) -> WorkerReport:
        run_id = run_id or new_run_id()
        started = time.perf_counter()
        report = WorkerReport(run_id=run_id)
        with global_session() as session:
            usage.create_run(
                session,
                run_id=run_id,
                config={
                    "backend": self.settings.model_backend,
                    "triage_model": self.settings.triage_model,
                    "draft_model": self.settings.draft_model,
                    "seed": self.settings.model_seed,
                    "temperature": self.settings.model_temperature,
                },
            )

        try:
            while True:
                with global_session() as session:
                    job = queue.claim_next(
                        session,
                        worker_id=f"worker-{run_id}",
                        lease_seconds=self.settings.worker_lease_seconds,
                    )
                if job is None:
                    if watch:
                        time.sleep(max(0.1, self.settings.worker_poll_seconds))
                        continue
                    break

                report.claimed += 1
                outcome = self._handle_job(job, run_id=run_id)
                if outcome == "done":
                    report.completed += 1
                elif outcome == "skipped":
                    report.skipped += 1
                elif outcome == "retry":
                    report.retried += 1
                elif outcome == "dead":
                    report.dead += 1

                if max_jobs is not None and report.claimed >= max_jobs:
                    break
        except KeyboardInterrupt:
            logger.warning("Worker interrupted; leases will expire for recovery")
            report.wall_ms = int((time.perf_counter() - started) * 1000)
            self._finish_run(report, status="interrupted")
            raise
        except Exception:
            report.wall_ms = int((time.perf_counter() - started) * 1000)
            self._finish_run(report, status="crashed")
            raise

        report.wall_ms = int((time.perf_counter() - started) * 1000)
        self._finish_run(report, status="finished")
        return report

    # ------------------------------------------------------------------ one job
    def _handle_job(self, job: dict, *, run_id: str) -> str:
        ticket_id = job["ticket_id"]
        tenant_id = job["tenant_id"]
        job_id = int(job["id"])

        with tenant_session(tenant_id) as session:
            state = workflow.get_state(session, ticket_id)
            decision = decisions.get_decision(session, ticket_id)
            ticket_row = tickets.get_ticket(session, ticket_id)

        if ticket_row is None:
            logger.error("Queue job %s references missing ticket %s", job_id, ticket_id)
            with global_session() as session:
                queue.mark_dead(session, job_id, error="ticket_missing")
            return "dead"

        current = str(state["state"]) if state else None
        if decision and current in {PENDING_APPROVAL, APPROVED, ESCALATED}:
            logger.info("Skipping %s; already in terminal/approval state %s", ticket_id, current)
            with global_session() as session:
                queue.mark_done(session, job_id)
            return "skipped"

        ticket = _ticket_from_row(ticket_row)
        budget = BudgetTracker(
            ticket_id=ticket_id,
            run_id=run_id,
            ticket_limit=self.settings.ticket_token_budget,
            run_limit=self.settings.run_token_budget,
        )
        try:
            self.lead.process(ticket, run_id=run_id, budget=budget)
        except Exception as exc:  # noqa: BLE001 - the worker must not crash on one ticket
            error_class = getattr(exc, "error_class", type(exc).__name__)
            logger.warning(
                "Ticket %s failed on attempt %s/%s (%s): %s",
                ticket_id,
                job["attempts"],
                job["max_attempts"],
                error_class,
                exc,
            )
            self._ensure_failed_decision(ticket, run_id=run_id, error_class=error_class)
            if int(job["attempts"]) >= int(job["max_attempts"]):
                self._dead_letter(job, error_class=error_class, detail=str(exc))
                with global_session() as session:
                    queue.mark_dead(session, job_id, error=str(exc))
                return "dead"
            delay = min(
                300.0,
                self.settings.worker_backoff_base_seconds * (2 ** (int(job["attempts"]) - 1))
                + random.uniform(0, self.settings.worker_backoff_base_seconds),
            )
            with global_session() as session:
                queue.mark_retry(
                    session,
                    job_id,
                    available_at=datetime.now(UTC) + timedelta(seconds=delay),
                    error=f"{error_class}: {exc}",
                )
            return "retry"

        with global_session() as session:
            queue.mark_done(session, job_id)
        return "done"

    # ------------------------------------------------------------------ helpers
    def _finish_run(self, report: WorkerReport, *, status: str) -> None:
        with global_session() as session:
            tokens_in, tokens_out = usage.run_tokens(session, report.run_id)
            usage.finish_run(
                session,
                run_id=report.run_id,
                ticket_count=report.completed + report.dead,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                wall_ms=report.wall_ms,
                status=status,
            )

    def _ensure_failed_decision(
        self,
        ticket: TicketInput,
        *,
        run_id: str,
        error_class: str,
    ) -> None:
        with tenant_session(ticket.tenant) as session:
            existing = decisions.get_decision(session, ticket.id)
            if existing is not None:
                return
            with global_session() as usage_session:
                tokens_in, tokens_out = usage.ticket_tokens(
                    usage_session, run_id=run_id, ticket_id=ticket.id
                )
            record = DecisionRecord(
                ticket_id=ticket.id,
                tenant=ticket.tenant,
                run_id=run_id,
                category="other",
                priority="normal",
                action="escalate",
                injection_detected=False,
                kb_refs=[],
                draft_reply=None,
                status=FAILED,
                model="",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=0,
            )
            decisions.insert_decision_once(session, record)
            workflow.ensure_state(session, ticket.tenant, ticket.id)
            current = workflow.get_state(session, ticket.id)["state"]  # type: ignore[index]
            if current != FAILED:
                workflow.set_state(session, ticket.id, FAILED)
            audit.add_event(
                session,
                tenant_id=ticket.tenant,
                ticket_id=ticket.id,
                actor="queue_worker",
                event="decision_failed",
                before={"state": current},
                after={"state": FAILED, "error_class": error_class},
                reason=error_class,
            )

    def _dead_letter(self, job: dict, *, error_class: str, detail: str) -> None:
        tenant_id = job["tenant_id"]
        ticket_id = job["ticket_id"]
        reason = (
            f"Worker dead-letter after {job['attempts']} attempts "
            f"({error_class}); a human must inspect this ticket."
        )
        with tenant_session(tenant_id) as session:
            case_row = cases.create_case_once(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                owner="support_lead",
                severity="high",
                reason=reason,
            )
            audit.add_event(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                actor="queue_worker",
                event="dead_letter",
                after={
                    "case_id": case_row.get("id"),
                    "attempts": job["attempts"],
                    "error_class": error_class,
                },
                reason=detail[:2000],
            )


def process_queue(
    gateway: ModelGateway | None = None,
    *,
    settings: Settings | None = None,
    run_id: str | None = None,
    max_jobs: int | None = None,
    watch: bool = False,
) -> WorkerReport:
    return QueueWorker(gateway, settings=settings).process_queue(
        run_id=run_id, max_jobs=max_jobs, watch=watch
    )
