from __future__ import annotations

from dataclasses import dataclass

from app.core.exceptions import InvalidStateError

# Workflow states are deliberately separate from DecisionStatus. Appendix B
# only permits four decision statuses, while the human-approval workflow needs
# states such as approved/rejected/redrafting.
QUEUED = "queued"
PROCESSING = "processing"
PENDING_APPROVAL = "pending_approval"
REDRAFTING = "redrafting"
APPROVED = "approved"
ESCALATED = "escalated"
HELD_BUDGET = "held_budget"
FAILED = "failed"

WORKFLOW_STATES = (
    QUEUED,
    PROCESSING,
    PENDING_APPROVAL,
    REDRAFTING,
    APPROVED,
    ESCALATED,
    HELD_BUDGET,
    FAILED,
)

TERMINAL_STATES = frozenset({APPROVED, ESCALATED, FAILED})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    QUEUED: frozenset({PROCESSING}),
    PROCESSING: frozenset({PENDING_APPROVAL, ESCALATED, HELD_BUDGET, FAILED, QUEUED}),
    PENDING_APPROVAL: frozenset({APPROVED, REDRAFTING, ESCALATED}),
    REDRAFTING: frozenset({PENDING_APPROVAL, ESCALATED, HELD_BUDGET, FAILED}),
    HELD_BUDGET: frozenset({PROCESSING}),
    FAILED: frozenset({PROCESSING}),
    APPROVED: frozenset(),
    ESCALATED: frozenset(),
}


@dataclass(frozen=True)
class Transition:
    before: str
    after: str
    reason: str


def can_transition(before: str, after: str) -> bool:
    return after in ALLOWED_TRANSITIONS.get(before, frozenset())


def assert_transition(before: str, after: str) -> None:
    if before == after:
        return
    if not can_transition(before, after):
        raise InvalidStateError(f"Invalid workflow transition: {before!r} -> {after!r}")
