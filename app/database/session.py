from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_engine: Engine | None = None
_owner_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
_owner_session_factory: sessionmaker[Session] | None = None


def _make_engine(url: str) -> Engine:
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        future=True,
        connect_args={"options": "-c statement_timeout=120000"},
    )


def app_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = _make_engine(get_settings().database_url)
    return _engine


def owner_engine() -> Engine:
    global _owner_engine
    if _owner_engine is None:
        _owner_engine = _make_engine(get_settings().owner_database_url)
    return _owner_engine


def app_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=app_engine(), expire_on_commit=False, future=True)
    return _session_factory


def owner_session_factory() -> sessionmaker[Session]:
    global _owner_session_factory
    if _owner_session_factory is None:
        _owner_session_factory = sessionmaker(bind=owner_engine(), expire_on_commit=False, future=True)
    return _owner_session_factory


@contextmanager
def tenant_session(tenant_id: str, *, factory: sessionmaker[Session] | None = None) -> Iterator[Session]:
    """Open a transaction with ``app.tenant_id`` bound to it.

    PostgreSQL RLS evaluates ``current_setting('app.tenant_id', true)``. When the
    setting is absent it returns NULL, so policies match no rows (fail closed).
    Using ``set_config(..., true)`` keeps the setting local to this transaction.
    """
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("tenant_id is required for a tenant-bound transaction")
    factory = factory or app_session_factory()
    with factory() as session:
        with session.begin():
            session.execute(
                text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                {"tenant_id": str(tenant_id)},
            )
            yield session


@contextmanager
def global_session(*, factory: sessionmaker[Session] | None = None) -> Iterator[Session]:
    """A transaction for platform tables (queue, model metering, runs).

    These tables contain no ticket or KB content. Tenant-owned tables are never
    read through this helper.
    """
    factory = factory or app_session_factory()
    with factory() as session:
        with session.begin():
            yield session


@contextmanager
def owner_tenant_session(tenant_id: str) -> Iterator[Session]:
    """Seed/maintenance writes as the schema owner, still RLS-bound.

    FORCE ROW LEVEL SECURITY applies to the owner as well, so seeding must bind
    the tenant context exactly like runtime work does.
    """
    with tenant_session(tenant_id, factory=owner_session_factory()) as session:
        yield session


def dispose_engines() -> None:
    global _engine, _owner_engine, _session_factory, _owner_session_factory
    if _engine is not None:
        _engine.dispose()
    if _owner_engine is not None:
        _owner_engine.dispose()
    _engine = None
    _owner_engine = None
    _session_factory = None
    _owner_session_factory = None
