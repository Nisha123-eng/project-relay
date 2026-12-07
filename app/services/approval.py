from __future__ import annotations

from dataclasses import dataclass

from app.agents.lead import LeadAgent
from app.core.config import Settings, get_settings
from app.core.contracts import TicketInput
from app.core.exceptions import InvalidStateError, NotFoundError
from app.core.state_machine import APPROVED, ESCALATED, PENDING_APPROVAL, REDRAFTING
from app.core.text import new_run_id
from app.database.repositories import (
    approvals,
    audit,
    cases,
    decisions,
    drafts,
    outbox,
    tenants,
    tickets,
    workflow,
)
from app.database.session import global_session, tenant_session
from app.gateway.budget import BudgetTracker
from app.gateway.model_gateway import ModelGateway, build_gateway


@dataclass
class ApprovalOutcome:
    ticket_id: str
    tenant: str
    state: str
    outbox: dict | None = None
    draft: dict | None = None
    case: dict | None = None
    idempotent: bool = False


class ApprovalService:
    def __init__(
        self,
        gateway: ModelGateway | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.gateway = gateway or build_gateway(self.settings)

    # ------------------------------------------------------------------ queries
    def tenant_ids(self) -> list[str]:
        with global_session() as session:
            return tenants.tenant_ids(session)

    def resolve_tenant(self, ticket_id: str, tenant: str | None = None) -> str:
        tenant_ids = self.tenant_ids()
        if tenant:
            if tenant not in tenant_ids:
                raise NotFoundError(f"Unknown tenant {tenant!r}.")
            with tenant_session(tenant) as session:
                if tickets.get_ticket(session, ticket_id) is None:
                    raise NotFoundError(f"Ticket {ticket_id!r} not found in tenant {tenant!r}.")
            return tenant
        for candidate in tenant_ids:
            with tenant_session(candidate) as session:
                if tickets.get_ticket(session, ticket_id) is not None:
                    return candidate
        raise NotFoundError(f"Ticket {ticket_id!r} not found in any tenant.")

    def list_pending(self) -> list[dict]:
        rows: list[dict] = []
        for tenant_id in self.tenant_ids():
            with tenant_session(tenant_id) as session:
                for row in approvals.pending_queue(session):
                    item = dict(row)
                    item["tenant"] = tenant_id
                    rows.append(item)
        rows.sort(key=lambda item: (item["tenant"], item["ticket_id"]))
        return rows

    def show(self, ticket_id: str, tenant: str | None = None) -> dict:
        tenant_id = self.resolve_tenant(ticket_id, tenant)
        with tenant_session(tenant_id) as session:
            ticket = tickets.get_ticket(session, ticket_id)
            decision = decisions.get_decision(session, ticket_id)
            state = workflow.get_state(session, ticket_id)
            draft = drafts.latest_draft(session, ticket_id)
            approval_rows = approvals.list_approvals(session, ticket_id)
            events = audit.list_events(session, ticket_id)
            case = cases.get_case_for_ticket(session, ticket_id)
            outbox_row = outbox.get_outbox(session, ticket_id)
        return {
            "tenant": tenant_id,
            "ticket": ticket,
            "decision": decision,
            "workflow": state,
            "draft": draft,
            "approvals": approval_rows,
            "audit": events,
            "case": case,
            "outbox": outbox_row,
        }

    # ------------------------------------------------------------------ commands
    def approve(
        self,
        ticket_id: str,
        *,
        approved_by: str | None = None,
        tenant: str | None = None,
    ) -> ApprovalOutcome:
        tenant_id = self.resolve_tenant(ticket_id, tenant)
        actor = approved_by or self.settings.approver_name
        with tenant_session(tenant_id) as session:
            state_row = workflow.get_state(session, ticket_id, for_update=True)
            if state_row is None:
                raise NotFoundError(f"Workflow state missing for {ticket_id!r}.")
            current = str(state_row["state"])
            if current == APPROVED:
                existing = outbox.get_outbox(session, ticket_id)
                if existing:
                    return ApprovalOutcome(
                        ticket_id=ticket_id,
                        tenant=tenant_id,
                        state=APPROVED,
                        outbox=existing,
                        idempotent=True,
                    )
            if current != PENDING_APPROVAL:
                raise InvalidStateError(
                    f"Ticket {ticket_id!r} is {current!r}; only pending_approval can be approved."
                )
            draft = drafts.latest_draft(session, ticket_id)
            if not draft:
                raise InvalidStateError(f"Ticket {ticket_id!r} has no draft to approve.")
            approval_row, approval_inserted = approvals.insert_approval_once(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                draft_id=int(draft["id"]),
                decision="approved",
                approved_by=actor,
                reason=None,
            )
            outbox_row, outbox_inserted = outbox.insert_outbox_once(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                text_value=str(draft["text"]),
                approved_by=actor,
            )
            workflow.transition(
                session,
                ticket_id=ticket_id,
                before=PENDING_APPROVAL,
                after=APPROVED,
                reason="human approved",
            )
            audit.add_event(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                actor=actor,
                event="approval_granted",
                before={"state": PENDING_APPROVAL},
                after={
                    "state": APPROVED,
                    "outbox_id": outbox_row.get("id"),
                    "approval_id": approval_row.get("id"),
                },
                reason=None,
            )
        return ApprovalOutcome(
            ticket_id=ticket_id,
            tenant=tenant_id,
            state=APPROVED,
            outbox=outbox_row,
            draft=draft,
            idempotent=not (approval_inserted and outbox_inserted),
        )

    def reject(
        self,
        ticket_id: str,
        *,
        reason: str,
        rejected_by: str | None = None,
        tenant: str | None = None,
    ) -> ApprovalOutcome:
        reason = (reason or "").strip()
        if not reason:
            raise InvalidStateError("A rejection reason is required.")
        tenant_id = self.resolve_tenant(ticket_id, tenant)
        actor = rejected_by or self.settings.approver_name
        run_id = new_run_id()

        with tenant_session(tenant_id) as session:
            state_row = workflow.get_state(session, ticket_id, for_update=True)
            if state_row is None:
                raise NotFoundError(f"Workflow state missing for {ticket_id!r}.")
            current = str(state_row["state"])
            if current != PENDING_APPROVAL:
                raise InvalidStateError(
                    f"Ticket {ticket_id!r} is {current!r}; only pending_approval can be rejected."
                )
            decision_row = decisions.get_decision(session, ticket_id)
            if not decision_row:
                raise InvalidStateError(f"Ticket {ticket_id!r} has no decision record.")
            draft = drafts.latest_draft(session, ticket_id)
            approvals.insert_approval_once(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                draft_id=int(draft["id"]) if draft else None,
                decision="rejected",
                approved_by=actor,
                reason=reason,
            )
            rejection_count = workflow.increment_rejection(session, ticket_id)
            if rejection_count >= self.settings.rejection_limit:
                decisions.set_escalated(
                    session,
                    ticket_id,
                    reason="Rejected twice by a human reviewer.",
                )
                case_row = cases.create_case_once(
                    session,
                    tenant_id=tenant_id,
                    ticket_id=ticket_id,
                    owner="support_lead",
                    severity="high",
                    reason=(
                        "A human reviewer rejected the draft twice; the last reason was: " + reason
                    ),
                )
                workflow.transition(
                    session,
                    ticket_id=ticket_id,
                    before=PENDING_APPROVAL,
                    after=ESCALATED,
                    reason="rejected twice",
                )
                audit.add_event(
                    session,
                    tenant_id=tenant_id,
                    ticket_id=ticket_id,
                    actor=actor,
                    event="approval_rejected",
                    before={"state": PENDING_APPROVAL, "rejection_count": rejection_count - 1},
                    after={"state": ESCALATED, "rejection_count": rejection_count},
                    reason=reason,
                )
                return ApprovalOutcome(
                    ticket_id=ticket_id,
                    tenant=tenant_id,
                    state=ESCALATED,
                    case=case_row,
                )

            workflow.transition(
                session,
                ticket_id=ticket_id,
                before=PENDING_APPROVAL,
                after=REDRAFTING,
                reason="human rejected; one redraft allowed",
            )
            audit.add_event(
                session,
                tenant_id=tenant_id,
                ticket_id=ticket_id,
                actor=actor,
                event="approval_rejected",
                before={"state": PENDING_APPROVAL, "rejection_count": rejection_count - 1},
                after={"state": REDRAFTING, "rejection_count": rejection_count},
                reason=reason,
            )

        with tenant_session(tenant_id) as session:
            ticket_row = tickets.get_ticket(session, ticket_id)
        if ticket_row is None:
            raise NotFoundError(f"Ticket {ticket_id!r} disappeared during redraft.")
        ticket = TicketInput(
            id=ticket_row["id"],
            tenant=ticket_row["tenant_id"],
            customer_ref=ticket_row["customer_ref"],
            subject=ticket_row["subject"],
            body=ticket_row["body"],
            received_at=ticket_row["received_at"],
        )
        budget = BudgetTracker(
            ticket_id=ticket_id,
            run_id=run_id,
            ticket_limit=self.settings.ticket_token_budget,
            run_limit=self.settings.run_token_budget,
        )
        lead = LeadAgent(self.gateway, self.settings)
        try:
            result = lead.redraft(
                ticket,
                prior_decision=decision_row,
                rejection_reason=reason,
                run_id=run_id,
                budget=budget,
            )
        except Exception:
            raise
        return ApprovalOutcome(
            ticket_id=ticket_id,
            tenant=tenant_id,
            state=result.record.status,
            draft=result.draft,
            case=result.case,
        )
