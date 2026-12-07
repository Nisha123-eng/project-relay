from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

from app.database.bootstrap import bootstrap_database

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def alembic_config() -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    return config


def ensure_database_ready(*, bootstrap: bool = True) -> None:
    """Create roles/database if needed, then apply migrations to head."""
    if bootstrap:
        bootstrap_database()
    command.upgrade(alembic_config(), "head")
