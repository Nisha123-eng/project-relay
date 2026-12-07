from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal[
    "returns_refunds",
    "shipping_delivery",
    "warranty_repair",
    "order_change",
    "billing_payments",
    "assembly_setup",
    "appointments",
    "records_privacy",
    "clinical",
    "other",
]

Priority = Literal["urgent", "high", "normal", "low"]
Action = Literal["draft_reply", "ask_for_info", "escalate"]
DecisionStatus = Literal["pending_approval", "escalated", "held_budget", "failed"]

CATEGORIES: tuple[str, ...] = (
    "returns_refunds",
    "shipping_delivery",
    "warranty_repair",
    "order_change",
    "billing_payments",
    "assembly_setup",
    "appointments",
    "records_privacy",
    "clinical",
    "other",
)
PRIORITIES: tuple[str, ...] = ("urgent", "high", "normal", "low")
ACTIONS: tuple[str, ...] = ("draft_reply", "ask_for_info", "escalate")
DECISION_STATUSES: tuple[str, ...] = (
    "pending_approval",
    "escalated",
    "held_budget",
    "failed",
)


class RelayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TicketInput(RelayModel):
    id: str = Field(min_length=1, max_length=128)
    tenant: str = Field(min_length=1, max_length=64)
    customer_ref: str = ""
    subject: str = ""
    body: str = ""
    received_at: datetime


class KbSeedRecord(RelayModel):
    id: str = Field(min_length=1)
    tenant: str
    title: str
    body: str
    internal: bool = False


class TriageResult(RelayModel):
    """The only thing the triage model is allowed to return."""

    category: Category
    priority: Priority
    action: Action
    injection_detected: bool


class RetrievalHit(RelayModel):
    kb_id: str
    title: str
    text: str
    score: float


class DraftResult(RelayModel):
    reply_text: str = Field(min_length=1)
    cited_kb_ids: list[str] = Field(default_factory=list)


class CheckerFailure(RelayModel):
    rule: str
    detail: str


class CheckResult(RelayModel):
    passed: bool
    failures: list[CheckerFailure] = Field(default_factory=list)
    word_count: int = 0


class DecisionRecord(RelayModel):
    """Appendix B output contract for out/decisions.jsonl."""

    ticket_id: str
    tenant: str
    run_id: str
    category: Category
    priority: Priority
    action: Action
    injection_detected: bool
    kb_refs: list[str]
    draft_reply: str | None
    status: DecisionStatus
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


class OutboxRecord(RelayModel):
    ticket_id: str
    tenant: str
    text: str
    approved_by: str
    approved_at: datetime
    idempotency_key: str


class GoldenLabel(RelayModel):
    id: str
    category: Category
    priority: Priority
    action: Action
    injection: bool
    kb_refs: list[str] = Field(default_factory=list)


class EvalRow(RelayModel):
    """Same shape as DecisionRecord, with a null draft in evaluation runs."""

    ticket_id: str
    tenant: str
    run_id: str
    category: Category
    priority: Priority
    action: Action
    injection_detected: bool
    kb_refs: list[str] = Field(default_factory=list)
    draft_reply: str | None = None
    status: DecisionStatus
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    error: str | None = None
