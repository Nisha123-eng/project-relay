from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None


class CircuitBreaker:
    """In-process consecutive-failure circuit breaker.

    Each worker process keeps its own state. A model is skipped for a cooldown
    after repeated failures, allowing the gateway to try a fallback model.
    """

    def __init__(self, *, threshold: int = 3, cooldown_seconds: int = 60) -> None:
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()

    def allow(self, model: str) -> bool:
        with self._lock:
            state = self._states.setdefault(model, _State())
            if state.opened_at is None:
                return True
            if time.monotonic() - state.opened_at >= self.cooldown_seconds:
                # Half-open: allow one trial call.
                state.opened_at = None
                state.failures = self.threshold - 1
                return True
            return False

    def record_success(self, model: str) -> None:
        with self._lock:
            self._states[model] = _State()

    def record_failure(self, model: str) -> None:
        with self._lock:
            state = self._states.setdefault(model, _State())
            state.failures += 1
            if state.failures >= self.threshold:
                state.opened_at = time.monotonic()

    def is_open(self, model: str) -> bool:
        with self._lock:
            state = self._states.get(model)
            if state is None or state.opened_at is None:
                return False
            return time.monotonic() - state.opened_at < self.cooldown_seconds

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {
                model: {
                    "failures": state.failures,
                    "open": state.opened_at is not None
                    and time.monotonic() - state.opened_at < self.cooldown_seconds,
                }
                for model, state in self._states.items()
            }
