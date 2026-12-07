from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven configuration.

    Field names map directly to environment variables (case-insensitive), e.g.
    ``TICKET_TOKEN_BUDGET`` -> ``ticket_token_budget``. Safe local defaults are
    provided so the repository runs from a clean clone without an ``.env`` file.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Project Relay"

    database_url: str = "postgresql+psycopg://relay_app:relay_app@127.0.0.1:5432/relay"
    owner_database_url: str = "postgresql+psycopg://relay_owner:relay_owner@127.0.0.1:5432/relay"
    admin_database_url: str = "postgresql+psycopg://postgres:relay@127.0.0.1:5432/relay"

    test_database_url: str = "postgresql+psycopg://relay_app:relay_app@127.0.0.1:5432/relay_test"
    test_owner_database_url: str = (
        "postgresql+psycopg://relay_owner:relay_owner@127.0.0.1:5432/relay_test"
    )
    test_admin_database_url: str = "postgresql+psycopg://postgres:relay@127.0.0.1:5432/relay_test"

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: float = 300.0

    triage_model: str = "qwen2.5:1.5b"
    draft_model: str = "qwen2.5:3b"
    embed_model: str = "nomic-embed-text"
    fallback_model: str = "qwen2.5:1.5b"
    model_backend: Literal["ollama", "fake"] = "ollama"

    model_temperature: float = 0.0
    model_seed: int = 7
    triage_max_output_tokens: int = 220
    draft_max_output_tokens: int = 512
    model_num_ctx: int = 4096

    ticket_token_budget: int = Field(default=12000, ge=1)
    run_token_budget: int = Field(default=250_000, ge=1)

    retrieval_top_k: int = Field(default=4, ge=1, le=20)
    retrieval_min_score: float = Field(default=0.20, ge=-1.0, le=1.0)
    embedding_dimensions: int = 768

    max_draft_words: int = Field(default=150, ge=20)

    worker_lease_seconds: int = Field(default=600, ge=5)
    worker_max_attempts: int = Field(default=3, ge=1)
    worker_backoff_base_seconds: float = Field(default=2.0, ge=0.1)
    worker_poll_seconds: float = Field(default=1.0, ge=0.0)

    chaos_fail_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    circuit_breaker_threshold: int = Field(default=3, ge=1)
    circuit_breaker_cooldown_seconds: int = Field(default=60, ge=1)

    approver_name: str = "operator"
    rejection_limit: int = Field(default=2, ge=2)

    data_dir: Path = Path("data")
    out_dir: Path = Path("out")
    eval_dir: Path = Path("eval")
    docs_dir: Path = Path("docs")

    eval_runs: int = Field(default=5, ge=1, le=20)
    log_level: str = "INFO"

    @property
    def northwind_kb_path(self) -> Path:
        return self.data_dir / "northwind" / "kb.jsonl"

    @property
    def northwind_tickets_path(self) -> Path:
        return self.data_dir / "northwind" / "tickets.jsonl"

    @property
    def harbor_kb_path(self) -> Path:
        return self.data_dir / "harbor" / "kb.jsonl"

    @property
    def harbor_tickets_path(self) -> Path:
        return self.data_dir / "harbor" / "tickets.jsonl"

    @property
    def golden_path(self) -> Path:
        return self.data_dir / "golden.jsonl"

    @property
    def decisions_path(self) -> Path:
        return self.out_dir / "decisions.jsonl"

    @property
    def outbox_path(self) -> Path:
        return self.out_dir / "outbox.jsonl"

    @property
    def rejected_path(self) -> Path:
        return self.out_dir / "rejected.jsonl"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Used by tests that need a different database or model backend."""
    get_settings.cache_clear()
