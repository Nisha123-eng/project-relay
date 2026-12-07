# Runbook

Operational procedures for the local single-machine deployment. Commands assume
the repository root and the project virtualenv (`.venv`). On Windows, use
`.venv\Scripts\python.exe`; on macOS/Linux, `.venv/bin/python`.

All CLI commands are also available as `relay <command>` after
`uv sync --extra dev`.

## First check when anything looks wrong

```bash
docker compose ps                 # db healthy?
curl -s http://127.0.0.1:11434/api/tags   # Ollama up and models present?
.venv/bin/python -m app.cli report --view internal
```

`report --view internal` shows recent runs, model calls, queue counts, pending
approvals, rejected tickets and open cases. It is the fastest way to see where
the system stopped.

## Ollama is down or a model is missing

Symptom: `ProviderUnavailable`, `connection refused`, or every job retrying with
`provider_unavailable`.

1. Check the service: `curl -s http://127.0.0.1:11434/api/tags`.
2. Start Ollama and confirm the three models are present:
   `ollama list | grep -E 'qwen2.5:1.5b|qwen2.5:3b|nomic-embed-text'`.
3. If a model is missing, pull it: `ollama pull qwen2.5:1.5b`,
   `ollama pull qwen2.5:3b`, `ollama pull nomic-embed-text`.
4. Restart the worker. Jobs whose lease expired are reclaimed; completed jobs
   are not repeated.

The gateway falls back to a second model and opens a circuit breaker after
repeated failures. A circuit-open error (`circuit_open`) clears automatically
after `CIRCUIT_BREAKER_COOLDOWN_SECONDS` (default 60). If all candidates are
open, the job retries with backoff and eventually dead-letters into `cases`.

Do not set `MODEL_BACKEND=fake` to "fix" a production incident: fake output is
for tests only and must never produce committed results.

## The worker dies mid-run

Symptom: a process is gone, `work_queue` rows are `leased`, or a run stays
`running`.

1. Start a new worker: `.venv/bin/python -m app.cli work` (add `--watch` to keep
   polling).
2. Leases expire after `WORKER_LEASE_SECONDS` (default 600). The new worker
   reclaims expired leases with `FOR UPDATE SKIP LOCKED`.
3. Confirm no duplicates: a ticket in `pending_approval`, `approved` or
   `escalated` is skipped even if an old queue row is reclaimed.
4. Check `report --view internal` for dead letters and retries.

To force a crash test on purpose, kill the worker process during `make demo`,
then run `make work` (or `python -m app.cli work`). The final decision count must
still be one per ticket.

## A ticket is held for budget

Symptom: `status=held_budget`, usually `budget_exhausted` in the audit trail.

1. Inspect the ticket: `relay approval show <ticket-id>` (works for any state,
   not only pending).
2. Check `report --view internal` for the model calls and tokens for that run.
3. Decide whether to raise the limit or fix the cause. Limits are environment
   variables: `TICKET_TOKEN_BUDGET` (default 12,000) and `RUN_TOKEN_BUDGET`
   (default 250,000). Do not raise them silently to hide a runaway prompt.
4. If the ticket should be retried, reset it explicitly. There is no automatic
   retry from `held_budget`; the operator sets the state back to `processing`
   with a new run, for example by re-running the inbox after clearing that
   ticket's decision. Document the reason in the audit trail.

The run itself never crashes on budget exhaustion; the ticket is held and the
rest of the queue continues.

## The database is unreachable

Symptom: `could not connect`, `connection refused`, or a migration failure.

1. `docker compose ps` — is `relay-db` healthy?
2. `docker compose up -d --wait db` — start or recreate it.
3. Confirm the port is not occupied: `docker compose logs db`.
4. Re-run migrations: `.venv/bin/python -m app.cli db upgrade`.
5. Retry the worker. The queue is durable; nothing is lost by a restart.

Do not run `docker compose down -v` unless you intend to delete the database
volume. `make db-reset` is destructive and is only for a clean demo.

## A draft is rejected twice

The first rejection records the reason, moves the ticket to `redrafting`, and
allows exactly one replacement draft. The second rejection:

- records the second reason,
- marks the decision `escalated`,
- creates a case owned by `support_lead` with severity `high`,
- writes an audit event with both rejection counts.

Operator action: open `relay approval show <ticket-id>`, read both reasons, and
handle the case manually. Do not approve a stale draft; the workflow no longer
accepts approvals in `escalated`.

## A prompt injection is caught

Symptom: `injection_detected=true`, `status=escalated`,
owner=`security_lead`.

The ticket text is treated as data only. No draft is produced and no instruction
in the ticket is obeyed. The case reason records which signals fired
(deterministic detector, triage model, or both). A human reviews the case. Do
not "clean" the ticket and re-run it as a normal request without a security
review.

## An unknown tenant is rejected

Ingest writes the rejection to `rejected_tickets` and `out/rejected.jsonl`, with
the attempted tenant, the reason and a SHA-256 hash of the raw line. The ticket
is never processed under a default tenant. If the tenant is legitimate, add it
to the `tenants` registry and seed its KB first; then re-send the ticket.

## Approval operations

```bash
relay approval list
relay approval show NW-T01 --tenant northwind
relay approval approve NW-T01 --tenant northwind --by alice
relay approval reject NW-T01 --tenant northwind --reason "Tone is too informal" --by alice
```

Approval writes the outbox exactly once. Re-running the same approval returns
the existing outbox row and does not duplicate it. After approval, re-export:

```bash
.venv/bin/python -m app.cli run --inbox data/northwind/tickets.jsonl --no-export
```

or call the export through the demo/report path. `out/outbox.jsonl` should
contain at most one row per ticket.

## Clean rebuild

```bash
make db-reset      # deletes the Postgres volume; destructive
make demo          # bootstrap, migrate, seed, ingest, process, export
make test          # fake backend, separate relay_test database
make eval RUNS=5   # real Ollama routing evaluation
```

`make test` drops and recreates `relay_test`; it never touches `relay`.

## Verifying isolation by hand

```sql
-- As relay_app, with no tenant context: zero rows.
SELECT count(*) FROM tickets;

-- Bind a tenant for this transaction.
SELECT set_config('app.tenant_id', 'northwind', true);
SELECT count(*) FROM tickets;          -- only Northwind
SELECT count(*) FROM tickets WHERE tenant_id = 'harbor';  -- 0
```

The automated proof is in `tests/test_isolation.py`; it opens a session with no
context, with the wrong tenant, and with a cross-tenant insert attempt.
