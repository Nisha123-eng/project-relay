from __future__ import annotations


class RelayError(Exception):
    """Base class for expected application errors."""


class ConfigurationError(RelayError):
    pass


class UnknownTenantError(RelayError):
    def __init__(self, tenant: str) -> None:
        super().__init__(f"Unknown tenant: {tenant!r}. Ticket rejected; no default tenant is used.")
        self.tenant = tenant


class BudgetExhausted(RelayError):
    """Raised before a model call when a ticket or run token budget is exhausted."""

    def __init__(self, message: str, *, scope: str = "ticket") -> None:
        super().__init__(message)
        self.scope = scope


class ModelOutputError(RelayError):
    """A structured model response failed JSON parsing or schema validation twice."""

    def __init__(self, error_class: str, detail: str, *, attempts: int = 2) -> None:
        super().__init__(f"{error_class}: {detail}")
        self.error_class = error_class
        self.detail = detail
        self.attempts = attempts


class ProviderUnavailable(RelayError):
    """The model provider could not be reached or returned a transport error."""

    def __init__(self, message: str, *, error_class: str = "provider_unavailable") -> None:
        super().__init__(message)
        self.error_class = error_class


class CircuitOpenError(ProviderUnavailable):
    def __init__(self, model: str) -> None:
        super().__init__(f"Circuit breaker is open for model {model!r}", error_class="circuit_open")
        self.model = model


class TransientWorkError(RelayError):
    """A retryable processing failure (provider/network/database hiccup)."""


class ApprovalError(RelayError):
    pass


class NotFoundError(ApprovalError):
    pass


class InvalidStateError(ApprovalError):
    pass


class ExportSafetyError(RelayError):
    """Raised when an output artifact fails the final internal/canary scan."""


class QueueError(RelayError):
    pass
