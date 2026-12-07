from __future__ import annotations

import os


# The test suite must never touch the demo database or Ollama. Set these before
# importing any application module so Settings and the engine factories see them.
# RELAY_PG_PORT lets this machine avoid a host port that another database already uses.
# CI leaves it unset, so the default stays 5432. A local .env value is used when the
# shell did not export the variable.
def _relay_pg_port() -> str:
    if os.environ.get("RELAY_PG_PORT"):
        return os.environ["RELAY_PG_PORT"]
    env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped.startswith("RELAY_PG_PORT="):
                    return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return "5432"


_pg_port = _relay_pg_port()
os.environ["DATABASE_URL"] = (
    f"postgresql+psycopg://relay_app:relay_app@127.0.0.1:{_pg_port}/relay_test"
)
os.environ["OWNER_DATABASE_URL"] = (
    f"postgresql+psycopg://relay_owner:relay_owner@127.0.0.1:{_pg_port}/relay_test"
)
os.environ["ADMIN_DATABASE_URL"] = (
    f"postgresql+psycopg://postgres:relay@127.0.0.1:{_pg_port}/relay_test"
)
os.environ["MODEL_BACKEND"] = "fake"
os.environ["LOG_LEVEL"] = "WARNING"

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import get_settings, reset_settings_cache
from app.database.bootstrap import bootstrap_database
from app.database.session import (
    dispose_engines,
    global_session,
    owner_session_factory,
)
from app.gateway.fake import FakeModelGateway
from app.services.db import ensure_database_ready
from app.services.seed import seed_knowledge_bases

ADMIN_URL = os.environ["ADMIN_DATABASE_URL"]


def _psycopg_dsn(url: str, database: str | None = None) -> str:
    parsed = make_url(url)
    if database:
        parsed = parsed.set(database=database)
    return parsed.set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture(scope="session", autouse=True)
def _database() -> None:
    reset_settings_cache()
    admin_dsn = _psycopg_dsn(ADMIN_URL, "postgres")
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", ("relay_test",))
            cur.execute("DROP DATABASE IF EXISTS relay_test WITH (FORCE)")
    bootstrap_database()
    ensure_database_ready(bootstrap=False)
    dispose_engines()
    yield
    dispose_engines()


@pytest.fixture(autouse=True)
def clean_database(_database) -> None:
    with psycopg.connect(_psycopg_dsn(ADMIN_URL), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "TRUNCATE audit_events, cases, outbox, approvals, decisions, drafts, "
                "retrieval_results, workflow_state, tickets, kb_articles, tenants, "
                "model_calls, runs, work_queue, rejected_tickets RESTART IDENTITY CASCADE"
            )
    with global_session(factory=owner_session_factory()) as session:
        session.execute(
            text(
                "INSERT INTO tenants (id, display_name) VALUES "
                "('northwind', 'Northwind Cycles'), ('harbor', 'Harbor Dental')"
            )
        )
    yield


@pytest.fixture()
def settings():
    return get_settings()


@pytest.fixture()
def fake_gateway(settings):
    return FakeModelGateway(settings=settings)


@pytest.fixture()
def seeded_kb(fake_gateway, settings):
    return seed_knowledge_bases(fake_gateway, settings)
