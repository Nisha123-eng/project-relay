from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import BudgetExhausted
from app.database.repositories import usage
from app.database.session import app_session_factory, global_session


@dataclass
class BudgetSnapshot:
    ticket_used: int
    run_used: int
    ticket_limit: int
    run_limit: int


class BudgetTracker:
    """Per-ticket and per-run token budget, measured from persisted model calls.

    Tokens are read back from ``model_calls`` (Ollama's ``prompt_eval_count``
    and ``eval_count``) rather than estimated for reporting. Reads happen before
    each call, so a killed and restarted worker still sees prior usage.
    """

    def __init__(
        self,
        *,
        ticket_id: str,
        run_id: str,
        ticket_limit: int,
        run_limit: int,
        factory: sessionmaker[Session] | None = None,
    ) -> None:
        self.ticket_id = ticket_id
        self.run_id = run_id
        self.ticket_limit = ticket_limit
        self.run_limit = run_limit
        self._factory = factory or app_session_factory()
        self._last_snapshot = BudgetSnapshot(0, 0, ticket_limit, run_limit)

    def snapshot(self) -> BudgetSnapshot:
        with global_session(factory=self._factory) as session:
            tin, tout = usage.ticket_tokens(
                session, run_id=self.run_id, ticket_id=self.ticket_id
            )
            rin, rout = usage.run_tokens(session, self.run_id)
        self._last_snapshot = BudgetSnapshot(
            ticket_used=tin + tout,
            run_used=rin + rout,
            ticket_limit=self.ticket_limit,
            run_limit=self.run_limit,
        )
        return self._last_snapshot

    def ensure(self, *, estimated_input_tokens: int = 0) -> int:
        """Raise if a call cannot be attempted; return the output cap for this call."""
        snap = self.snapshot()
        if snap.ticket_used + estimated_input_tokens >= snap.ticket_limit:
            raise BudgetExhausted(
                f"Ticket {self.ticket_id} has used {snap.ticket_used} tokens "
                f"of its {snap.ticket_limit} budget",
                scope="ticket",
            )
        if snap.run_used + estimated_input_tokens >= snap.run_limit:
            raise BudgetExhausted(
                f"Run {self.run_id} has used {snap.run_used} tokens of its {snap.run_limit} budget",
                scope="run",
            )
        return max(
            32,
            min(
                snap.ticket_limit - snap.ticket_used - estimated_input_tokens,
                snap.run_limit - snap.run_used - estimated_input_tokens,
            ),
        )
