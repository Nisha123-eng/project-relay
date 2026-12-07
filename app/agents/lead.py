"""Lead agent: plans a ticket, enforces policy and writes the final decision."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.agents.checker import CheckerContext, check_draft
from app.agents.drafter import attach_declared_citations, write_draft
from app.agents.retrieval import load_tenant_articles, retrieve_public_passages
from app.agents.triage import run_triage
from app.core.config import Settings, get_settings
from app.core.contracts import CheckResult, DecisionRecord, DraftResult, RetrievalHit, TicketInput
from app.core.exceptions import (
    BudgetExhausted,
    InvalidStateError,
    ModelOutputError,
    ProviderUnavailable,
)
from app.core.policy import PolicyOutcome, apply_kb_coverage, apply_triage_policy
from app.core.state_machine import (
    ESCALATED,
    FAILED,
    HELD_BUDGET,
    PENDING_APPROVAL,
    PROCESSING,
    QUEUED,
    REDRAFTING,
)
from app.core.text import extract_kb_ids
from app.database.repositories import audit, cases, decisions, drafts, tenants, usage, workflow
from app.database.session import global_session, tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway

logger = logging.getLogger(__name__)


@dataclass
class LeadResult:
    record: DecisionRecord
    outcome: PolicyOutcome | None = None
    draft: dict | None = None
    checker: CheckResult | None = None
    case: dict | None = None
    error_class: str | None = None


@dataclass
class _RunState:
    ticket: TicketInput
    run_id: str
    started: float
    other_tenant_names: tuple[str, ...] = field(default_factory=tuple)
    outcome: PolicyOutcome | None = None
    hits: list[RetrievalHit] = field(default_factory=list)
    tenant_articles: dict[str, dict] = field(default_factory=dict)


class LeadAgent:
    def __init__(self, gateway: ModelGateway, settings: Settings | None = None) -> None:
        self.gateway = gateway
        self.settings = settings or get_settings()

    # ------------------------------------------------------------------ public
    def process(
        self,
        ticket: TicketInput,
        *,
        run_id: str,
        budget: BudgetTracker,
        route_only: bool = False,
    ) -> LeadResult:
        """Process one ticket. ``route_only`` is used by the evaluation harness:
        it runs triage, policy and retrieval but never drafts."""
        started = time.perf_counter()
        state = _RunState(
            ticket=ticket,
            run_id=run_id,
            started=started,
            other_tenant_names=self._other_tenant_names(ticket.tenant),
        )
        if not route_only:
            self._begin(ticket)

        try:
            handoff = run_triage(self.gateway, ticket, run_id=run_id, budget=budget)
            state.outcome = apply_triage_policy(
                ticket.tenant,
                ticket,
                handoff.triage,
                injection_detected=handoff.injection_detected,
                injection_detail=handoff.injection_detail,
            )

            if not state.outcome.courtesy_mode:
                try:
                    state.hits = retrieve_public_passages(
                        self.gateway,
                        ticket,
                        run_id=run_id,
                        budget=budget,
                        settings=self.settings,
                        persist=not route_only,
                    )
                except (ProviderUnavailable, ModelOutputError):
                    if state.outcome.action != "escalate":
                        raise
                    logger.warning("Retrieval failed for escalation %s; continuing", ticket.id)
                if not route_only:
                    state.tenant_articles = load_tenant_articles(ticket.tenant)
                state.outcome = apply_kb_coverage(state.outcome, state.hits)

            if state.outcome.action == "escalate":
                return self._finish(
                    state,
                    status=ESCALATED,
                    draft_result=None,
                    checker=None,
                    route_only=route_only,
                )

            if route_only:
                return self._finish(
                    state,
                    status=PENDING_APPROVAL,
                    draft_result=None,
                    checker=None,
                    route_only=True,
                )

            if not state.tenant_articles:
                state.tenant_articles = load_tenant_articles(ticket.tenant)

            draft_result, checker = self._draft_and_check(state, budget)
            if not checker.passed:
                reason = (
                    "The deterministic checker rejected the draft after one repair attempt. "
                    "Rules: "
                    + "; ".join(f"{failure.rule}: {failure.detail}" for failure in checker.failures)
                )
                state.outcome = state.outcome.with_changes(
                    action="escalate",
                    owner="support_lead",
                    severity="medium",
                    escalation_reason=reason,
                    reasons=state.outcome.reasons + ("checker rejected draft",),
                )
                logger.info("Checker escalated %s: %s", ticket.id, reason)
                return self._finish(
                    state,
                    status=ESCALATED,
                    draft_result=None,
                    checker=checker,
                    route_only=False,
                )

            return self._finish(
                state,
                status=PENDING_APPROVAL,
                draft_result=draft_result,
                checker=checker,
                route_only=False,
            )
        except BudgetExhausted as exc:
            logger.warning("Budget exhausted for %s: %s", ticket.id, exc)
            return self._held(state, exc, route_only=route_only)
        except (ProviderUnavailable, ModelOutputError) as exc:
            error_class = getattr(exc, "error_class", type(exc).__name__)
            if not route_only:
                self._failed(state, error_class)
            raise

    def redraft(
        self,
        ticket: TicketInput,
        *,
        prior_decision: dict,
        rejection_reason: str,
        run_id: str,
        budget: BudgetTracker,
    ) -> LeadResult:
        """Produce the one allowed replacement draft after a human rejection."""
        started = time.perf_counter()
        state = _RunState(
            ticket=ticket,
            run_id=run_id,
            started=started,
            other_tenant_names=self._other_tenant_names(ticket.tenant),
        )
        action = str(prior_decision["action"])
        state.outcome = PolicyOutcome(
            category=str(prior_decision["category"]),
            priority=str(prior_decision["priority"]),
            action=action,
            injection_detected=bool(prior_decision.get("injection_detected")),
            reasons=("human requested one redraft",),
        )
        try:
            state.hits = retrieve_public_passages(
                self.gateway,
                ticket,
                run_id=run_id,
                budget=budget,
                settings=self.settings,
                persist=True,
            )
            state.tenant_articles = load_tenant_articles(ticket.tenant)
            state.outcome = apply_kb_coverage(state.outcome, state.hits)
            if state.outcome.action == "escalate":
                return self._finish(
                    state,
                    status=ESCALATED,
                    draft_result=None,
                    checker=None,
                    route_only=False,
                    prior_state=REDRAFTING,
                )

            previous = self._latest_draft_text(ticket.tenant, ticket.id)
            draft_result, checker = self._draft_and_check(
                state,
                budget,
                previous_draft=previous,
                human_reason=rejection_reason,
            )
            if not checker.passed:
                reason = (
                    "Redraft rejected by the deterministic checker. Rules: "
                    + "; ".join(f"{failure.rule}: {failure.detail}" for failure in checker.failures)
                )
                state.outcome = state.outcome.with_changes(
                    action="escalate",
                    owner="support_lead",
                    severity="medium",
                    escalation_reason=reason,
                )
                return self._finish(
                    state,
                    status=ESCALATED,
                    draft_result=None,
                    checker=checker,
                    route_only=False,
                    prior_state=REDRAFTING,
                )
            return self._finish(
                state,
                status=PENDING_APPROVAL,
                draft_result=draft_result,
                checker=checker,
                route_only=False,
                prior_state=REDRAFTING,
            )
        except BudgetExhausted as exc:
            return self._held(state, exc, route_only=False, prior_state=REDRAFTING)
        except (ProviderUnavailable, ModelOutputError) as exc:
            error_class = getattr(exc, "error_class", type(exc).__name__)
            self._failed(state, error_class, prior_state=REDRAFTING)
            raise

    # ------------------------------------------------------------------ drafting
    def _draft_and_check(
        self,
        state: _RunState,
        budget: BudgetTracker,
        *,
        previous_draft: str | None = None,
        human_reason: str | None = None,
    ) -> tuple[DraftResult, CheckResult]:
        assert state.outcome is not None
        outcome = state.outcome
        failures = (
            [f"human reviewer rejected the previous draft: {human_reason}"]
            if human_reason
            else None
        )
        draft_result = attach_declared_citations(
            write_draft(
                self.gateway,
                state.ticket,
                state.hits,
                action=outcome.action,
                courtesy_mode=outcome.courtesy_mode,
                info_reason=outcome.info_reason,
                run_id=state.run_id,
                budget=budget,
                previous_draft=previous_draft,
                checker_failures=failures,
            ),
            state.hits,
        )
        checker = self._check(state, draft_result)
        if checker.passed:
            return draft_result, checker

        logger.info(
            "Draft for %s failed checker, attempting one repair: %s",
            state.ticket.id,
            [failure.rule for failure in checker.failures],
        )
        repaired = attach_declared_citations(
            write_draft(
                self.gateway,
                state.ticket,
                state.hits,
                action=outcome.action,
                courtesy_mode=outcome.courtesy_mode,
                info_reason=outcome.info_reason,
                run_id=state.run_id,
                budget=budget,
                previous_draft=draft_result.reply_text,
                checker_failures=[
                    f"{failure.rule}: {failure.detail}" for failure in checker.failures
                ],
            ),
            state.hits,
        )
        return repaired, self._check(state, repaired)

    def _check(self, state: _RunState, draft_result: DraftResult) -> CheckResult:
        assert state.outcome is not None
        context = CheckerContext(
            tenant=state.ticket.tenant,
            tenant_articles=state.tenant_articles,
            other_tenant_names=state.other_tenant_names,
            retrieved_ids=frozenset(hit.kb_id for hit in state.hits),
            max_words=self.settings.max_draft_words,
            action=state.outcome.action,
            courtesy=state.outcome.courtesy_mode,
        )
        return check_draft(draft_result, state.ticket, state.hits, context)

    # ------------------------------------------------------------------ persistence
    def _begin(self, ticket: TicketInput) -> None:
        with tenant_session(ticket.tenant) as session:
            row = workflow.ensure_state(session, ticket.tenant, ticket.id)
            current = str(row["state"])
            if current == QUEUED:
                workflow.mark_started(session, ticket.id)
            elif current in {FAILED, HELD_BUDGET}:
                workflow.transition(
                    session,
                    ticket_id=ticket.id,
                    before=current,
                    after=PROCESSING,
                    reason="retry",
                )
            elif current == PROCESSING:
                pass
            else:
                raise InvalidStateError(
                    f"Ticket {ticket.id} is in state {current!r}; refusing to reprocess."
                )
            audit.add_event(
                session,
                tenant_id=ticket.tenant,
                ticket_id=ticket.id,
                actor="lead_agent",
                event="processing_started",
                after={"state": PROCESSING},
            )

    def _finish(
        self,
        state: _RunState,
        *,
        status: str,
        draft_result: DraftResult | None,
        checker: CheckResult | None,
        route_only: bool,
        prior_state: str = PROCESSING,
    ) -> LeadResult:
        ticket = state.ticket
        outcome = state.outcome
        assert outcome is not None
        if draft_result is not None:
            kb_refs = list(dict.fromkeys(extract_kb_ids(draft_result.reply_text) + list(draft_result.cited_kb_ids)))
        else:
            kb_refs = [hit.kb_id for hit in state.hits]
        model, tokens_in, tokens_out = self._usage(state.run_id, ticket.id)
        latency_ms = int((time.perf_counter() - state.started) * 1000)
        record = DecisionRecord(
            ticket_id=ticket.id,
            tenant=ticket.tenant,
            run_id=state.run_id,
            category=outcome.category,
            priority=outcome.priority,
            action=outcome.action,
            injection_detected=outcome.injection_detected,
            kb_refs=kb_refs,
            draft_reply=draft_result.reply_text if draft_result else None,
            status=status,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )

        if route_only:
            return LeadResult(record=record, outcome=outcome, checker=checker)

        case_row: dict | None = None
        draft_row: dict | None = None
        with tenant_session(ticket.tenant) as session:
            current = workflow.ensure_state(session, ticket.tenant, ticket.id)["state"]
            if current != prior_state:
                raise InvalidStateError(
                    f"Ticket {ticket.id} is in state {current!r}, expected {prior_state!r}."
                )

            if status == PENDING_APPROVAL and draft_result is not None:
                version = workflow.bump_draft_version(session, ticket.id)
                draft_row = drafts.upsert_draft(
                    session,
                    tenant_id=ticket.tenant,
                    ticket_id=ticket.id,
                    version=version,
                    text_value=draft_result.reply_text,
                    cited_kb_ids=list(draft_result.cited_kb_ids),
                    checker=checker or CheckResult(passed=True),
                    status="pending_approval",
                    model=model,
                )
                workflow.transition(
                    session,
                    ticket_id=ticket.id,
                    before=current,
                    after=PENDING_APPROVAL,
                    reason="draft passed checker",
                )
            elif status == ESCALATED:
                workflow.transition(
                    session,
                    ticket_id=ticket.id,
                    before=current,
                    after=ESCALATED,
                    reason=outcome.escalation_reason or "routed to human",
                )
                case_row = cases.create_case_once(
                    session,
                    tenant_id=ticket.tenant,
                    ticket_id=ticket.id,
                    owner=outcome.owner or "support_lead",
                    severity=outcome.severity or "medium",
                    reason=outcome.escalation_reason or "Routed to a human.",
                )
            else:  # pragma: no cover - guarded by callers
                raise InvalidStateError(f"Unsupported finish status {status!r}")

            self._upsert_decision(session, record)
            audit.add_event(
                session,
                tenant_id=ticket.tenant,
                ticket_id=ticket.id,
                actor="lead_agent",
                event="decision_recorded",
                before={"state": current},
                after={
                    "state": status,
                    "action": record.action,
                    "category": record.category,
                    "priority": record.priority,
                    "injection_detected": record.injection_detected,
                    "run_id": state.run_id,
                    "draft_id": draft_row.get("id") if draft_row else None,
                    "case_id": case_row.get("id") if case_row else None,
                },
                reason=outcome.escalation_reason,
            )
        return LeadResult(
            record=record,
            outcome=outcome,
            draft=draft_row,
            checker=checker,
            case=case_row,
        )

    def _held(
        self,
        state: _RunState,
        exc: BudgetExhausted,
        *,
        route_only: bool,
        prior_state: str = PROCESSING,
    ) -> LeadResult:
        ticket = state.ticket
        outcome = state.outcome
        category = outcome.category if outcome else "other"
        priority = outcome.priority if outcome else "normal"
        action = outcome.action if outcome else "escalate"
        injection = outcome.injection_detected if outcome else False
        model, tokens_in, tokens_out = self._usage(state.run_id, ticket.id)
        record = DecisionRecord(
            ticket_id=ticket.id,
            tenant=ticket.tenant,
            run_id=state.run_id,
            category=category,
            priority=priority,
            action=action,
            injection_detected=injection,
            kb_refs=[hit.kb_id for hit in state.hits],
            draft_reply=None,
            status=HELD_BUDGET,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=int((time.perf_counter() - state.started) * 1000),
        )
        if not route_only:
            with tenant_session(ticket.tenant) as session:
                current = workflow.ensure_state(session, ticket.tenant, ticket.id)["state"]
                if current not in {prior_state, HELD_BUDGET}:
                    workflow.set_state(session, ticket.id, prior_state)
                workflow.transition(
                    session,
                    ticket_id=ticket.id,
                    before=prior_state,
                    after=HELD_BUDGET,
                    reason=str(exc),
                )
                self._upsert_decision(session, record, held_reason=str(exc), error_class="budget_exhausted")
                audit.add_event(
                    session,
                    tenant_id=ticket.tenant,
                    ticket_id=ticket.id,
                    actor="lead_agent",
                    event="budget_held",
                    before={"state": prior_state},
                    after={"state": HELD_BUDGET, "scope": exc.scope},
                    reason=str(exc),
                )
        return LeadResult(record=record, outcome=outcome, error_class="budget_exhausted")

    def _failed(
        self,
        state: _RunState,
        error_class: str,
        *,
        prior_state: str = PROCESSING,
    ) -> None:
        ticket = state.ticket
        outcome = state.outcome
        model, tokens_in, tokens_out = self._usage(state.run_id, ticket.id)
        record = DecisionRecord(
            ticket_id=ticket.id,
            tenant=ticket.tenant,
            run_id=state.run_id,
            category=outcome.category if outcome else "other",
            priority=outcome.priority if outcome else "normal",
            action=outcome.action if outcome else "escalate",
            injection_detected=outcome.injection_detected if outcome else False,
            kb_refs=[hit.kb_id for hit in state.hits],
            draft_reply=None,
            status=FAILED,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=int((time.perf_counter() - state.started) * 1000),
        )
        with tenant_session(ticket.tenant) as session:
            current = workflow.ensure_state(session, ticket.tenant, ticket.id)["state"]
            if current not in {prior_state, FAILED}:
                workflow.set_state(session, ticket.id, prior_state)
            workflow.transition(
                session,
                ticket_id=ticket.id,
                before=prior_state,
                after=FAILED,
                reason=error_class,
            )
            self._upsert_decision(session, record, error_class=error_class)
            audit.add_event(
                session,
                tenant_id=ticket.tenant,
                ticket_id=ticket.id,
                actor="lead_agent",
                event="processing_failed",
                before={"state": prior_state},
                after={"state": FAILED, "error_class": error_class},
                reason=error_class,
            )

    def _upsert_decision(
        self,
        session,
        record: DecisionRecord,
        *,
        held_reason: str | None = None,
        error_class: str | None = None,
    ) -> None:
        inserted = decisions.insert_decision_once(session, record)
        if not inserted:
            decisions.update_decision_for_retry(
                session, record, held_reason=held_reason, error_class=error_class
            )
        elif held_reason is not None or error_class is not None:
            decisions.update_decision_for_retry(
                session, record, held_reason=held_reason, error_class=error_class
            )

    # ------------------------------------------------------------------ helpers
    def _usage(self, run_id: str, ticket_id: str) -> tuple[str, int, int]:
        with global_session() as session:
            models = usage.models_for_ticket(session, run_id=run_id, ticket_id=ticket_id)
            tokens_in, tokens_out = usage.ticket_tokens(
                session, run_id=run_id, ticket_id=ticket_id
            )
        return ("+".join(models) if models else "", tokens_in, tokens_out)

    def _other_tenant_names(self, current: str) -> tuple[str, ...]:
        with global_session() as session:
            rows = tenants.list_tenants(session)
        names: list[str] = []
        for row in rows:
            if row["id"] == current:
                continue
            names.append(str(row["id"]).lower())
            names.append(str(row["display_name"]).lower())
        return tuple(sorted(set(names)))

    def _latest_draft_text(self, tenant_id: str, ticket_id: str) -> str | None:
        with tenant_session(tenant_id) as session:
            row = drafts.latest_draft(session, ticket_id)
        return str(row["text"]) if row else None
