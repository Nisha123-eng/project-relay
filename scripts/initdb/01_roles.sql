-- Local-development bootstrap. Runs once when the Postgres volume is created.
-- The application bootstrap command is idempotent and repeats these statements
-- for existing volumes and for CI/test databases.
CREATE EXTENSION IF NOT EXISTS vector;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'relay_owner') THEN
        CREATE ROLE relay_owner LOGIN PASSWORD 'relay_owner'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'relay_app') THEN
        CREATE ROLE relay_app LOGIN PASSWORD 'relay_app'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

ALTER ROLE relay_owner NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
ALTER ROLE relay_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

ALTER DATABASE relay OWNER TO relay_owner;
ALTER SCHEMA public OWNER TO relay_owner;

GRANT CONNECT ON DATABASE relay TO relay_owner, relay_app;
GRANT USAGE ON SCHEMA public TO relay_app;
