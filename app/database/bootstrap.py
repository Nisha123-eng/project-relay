from __future__ import annotations

import logging
from dataclasses import dataclass

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RoleSpec:
    name: str
    password: str


def _dsn(url: str, database: str | None = None) -> str:
    parsed = make_url(url)
    if database is not None:
        parsed = parsed.set(database=database)
    return parsed.set(drivername="postgresql").render_as_string(hide_password=False)


def _role_from_url(url: str) -> RoleSpec:
    parsed = make_url(url)
    return RoleSpec(name=parsed.username or "relay_app", password=parsed.password or "")


def _ensure_database(admin_url: str, database: str) -> None:
    base = _dsn(admin_url, "postgres")
    with psycopg.connect(base, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
        if cur.fetchone() is None:
            logger.info("Creating database %s", database)
            cur.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database))
            )


def _ensure_role(cur: psycopg.Cursor, spec: RoleSpec) -> None:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (spec.name,))
    exists = cur.fetchone() is not None
    if not exists:
        cur.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(spec.name), sql.Literal(spec.password))
        )
    else:
        cur.execute(
            sql.SQL(
                "ALTER ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(spec.name), sql.Literal(spec.password))
        )


def bootstrap_database(
    *,
    admin_url: str | None = None,
    owner_url: str | None = None,
    app_url: str | None = None,
    create_database: bool = True,
) -> str:
    """Idempotently create the database, roles, extension and ownership.

    The admin connection is used only here. It is never loaded by the agent,
    queue or approval CLI processes.
    """
    settings = get_settings()
    admin_url = admin_url or settings.admin_database_url
    owner_url = owner_url or settings.owner_database_url
    app_url = app_url or settings.database_url

    parsed = make_url(admin_url)
    database = parsed.database or "relay"
    if create_database:
        _ensure_database(admin_url, database)

    owner = _role_from_url(owner_url)
    app = _role_from_url(app_url)

    with psycopg.connect(_dsn(admin_url, database), autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        _ensure_role(cur, owner)
        _ensure_role(cur, app)
        cur.execute(
            sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
                sql.Identifier(database), sql.Identifier(owner.name)
            )
        )
        cur.execute(
            sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(owner.name))
        )
        cur.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                sql.Identifier(database), sql.Identifier(owner.name), sql.Identifier(app.name)
            )
        )
        cur.execute(
            sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(app.name))
        )

    logger.info("Database %s ready (owner=%s, app=%s)", database, owner.name, app.name)
    return database
