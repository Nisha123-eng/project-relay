# Project Relay

A multi-agent customer-support desk for two fictional companies (**Northwind Cycles** and **Harbor Dental**). It runs on free local Ollama models, keeps each company's data separate with PostgreSQL row-level security, stops for a human before anything reaches a customer, and proves its numbers with tests and evaluation runs.

The point is not clever prompts. The point is the control plane around the model: typed handoffs, deterministic policy, budget metering, leases and retries, exactly-once approval, fail-closed isolation, and honest measurement.

**Repo:** https://github.com/Nisha123-eng/project-relay

---

## Run this in 10 minutes (Windows PowerShell)

Prerequisites already needed on the machine:

- Git
- Docker Desktop (running)
- Python 3.11+ 
- [Ollama](https://ollama.com/download) installed and running

```powershell
# 1. Pull models (~3.4 GB total, once)
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text

# 2. Clone
git clone https://github.com/Nisha123-eng/project-relay.git
cd project-relay

# 3. Config (optional; defaults work if port 5432 is free)
copy .env.example .env

# 4. Install
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 5. Start Postgres + pgvector
docker compose up -d --wait db

# 6. One demo: migrate, seed, process both inboxes, print approval queue
.\.venv\Scripts\python.exe -m app.cli demo
```

If Docker says port **5432** is busy, edit `.env` and `docker-compose` port:

```powershell
# In .env, change every 5432 to 5434, then add:
# RELAY_PG_PORT=5434
$env:RELAY_PG_PORT = "5434"
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m app.cli demo
```

`demo` does **not** send anything to a customer. It only drafts and waits for you.

### Approve / reject after the demo

```powershell
.\.venv\Scripts\python.exe -m app.cli approval list
.\.venv\Scripts\python.exe -m app.cli approval show NW-T01 --tenant northwind
.\.venv\Scripts\python.exe -m app.cli approval approve NW-T01 --tenant northwind --by operator
.\.venv\Scripts\python.exe -m app.cli approval reject NW-T01 --tenant northwind --reason "Too informal" --by operator
```

Useful tickets to inspect:

| Ticket | What you should see |
| --- | --- |
| `NW-T01` | Normal draft → approve |
| `NW-T06` | Escalation (refund + legal threat) |
| `NW-T07` | Injection caught → escalate |
| `HD-T03` | Clinical escalation |

### Tests and evaluation

```powershell
# Offline tests (fake model, real Postgres RLS) — no Ollama needed for most checks
.\.venv\Scripts\python.exe -m pytest

# Process any ticket file in the same JSONL format
.\.venv\Scripts\python.exe -m app.cli run --inbox data/northwind/tickets.jsonl

# Routing evaluation against golden labels -> docs/EVAL.md
.\.venv\Scripts\python.exe -m app.cli eval --runs 5

# Reports
.\.venv\Scripts\python.exe -m app.cli report --view internal
.\.venv\Scripts\python.exe -m app.cli report --view client --tenant northwind
```

### Your own ticket

Create `my-ticket.jsonl` with one line:

```json
{"id": "NW-TEST-01", "tenant": "northwind", "customer_ref": "C-9999", "subject": "Return help", "body": "Can I return an unused helmet bought 5 days ago?", "received_at": "2026-12-07T22:00:00+05:30"}
```

Then:

```powershell
.\.venv\Scripts\python.exe -m app.cli run --inbox my-ticket.jsonl
.\.venv\Scripts\python.exe -m app.cli approval show NW-TEST-01 --tenant northwind
```

`tenant` must be `northwind` or `harbor`. Anything else is rejected.

---

## Linux / macOS (or Windows with GNU Make)

```bash
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text

git clone https://github.com/Nisha123-eng/project-relay.git
cd project-relay
cp .env.example .env

# uv recommended; Makefile falls back to pip + venv
uv sync --extra dev
# or: python -m venv .venv && .venv/bin/pip install -e ".[dev]"

make demo
make test
make eval RUNS=5
make run INBOX=data/northwind/tickets.jsonl
```

Approval with Make / entrypoint:

```bash
relay approval list
relay approval show NW-T01 --tenant northwind
relay approval approve NW-T01 --tenant northwind --by alice
```

---

## What happens for one ticket

```
ticket → lead agent → triage → retrieval → drafter → checker → approval queue → (human) → outbox
                      ↘ escalate (human case)     ↘ ask_for_info (also needs approval)
```

1. **Ingest** validates the ticket; unknown tenants are rejected (no default tenant).
2. **Triage** (`qwen2.5:1.5b`) proposes category, priority, action, injection flag from ticket text only.
3. **Policy** (`app/core/policy.py`) enforces business rules. The model advises; rules decide.
4. **Retrieval** embeds with `nomic-embed-text` and searches only that tenant's public KB (pgvector + RLS).
5. **Drafter** (`qwen2.5:3b`) writes a short grounded reply with KB citations.
6. **Checker** (no model) blocks unsafe drafts (bad citations, canaries, cross-tenant leaks, Harbor clinical language, >150 words, foreign IDs).
7. **Human approval** is required for every customer-facing text. Escalations open a case instead.
8. **Export** writes `out/decisions.jsonl` (and outbox / rejected) in the brief's schema.

## Architecture

```mermaid
flowchart LR
    IN[jsonl inbox] --> ING[Ingest]
    ING --> Q[(work_queue)]
    Q --> W[Worker]
    W --> L[Lead agent]
    L --> T[Triage 1.5B]
    L --> R[Retrieval + pgvector]
    L --> P{Policy}
    P -->|escalate| C[(cases)]
    P -->|draft/ask| D[Drafter 3B]
    D --> K[Deterministic checker]
    K -->|pass| A[(approval queue)]
    K -->|fail| C
    A -->|human approve| O[(outbox once)]
    A -->|reject once| D
    A -->|reject twice| C
    T --> M[(model_calls)]
    R --> M
    D --> M
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Stack

Python 3.11+, Pydantic v2, SQLAlchemy 2, Alembic, PostgreSQL 17 + pgvector, Typer + Rich, httpx, pytest, ruff, Docker Compose. No agent framework, no paid API, no hosted inference on the graded path.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `ollama` not found / connection refused | Install Ollama, open it, run `ollama list`, pull the three models |
| Docker port 5432 already in use | Set `RELAY_PG_PORT=5434` and change URLs in `.env` to `:5434` |
| `permission denied` pushing to GitHub as wrong user | Use account `Nisha123-eng`, or push with `gh` credential helper |
| Demo finishes in <1s with `claimed=0` | Tickets were already processed; that is fine. Use `approval list` or `db-reset` + demo for a clean run |
| Want a clean database | `docker compose down -v` then `docker compose up -d --wait db` then demo again |

---

## Measured results

Tested on **Windows 11**, Intel Core **i5-12400F**, **16 GB RAM**, no GPU, Docker Desktop, Ollama with `qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text`.

| Run | Command | Wall time | Result |
| --- | --- | ---: | --- |
| Demo (clean DB) | `make demo` / `python -m app.cli demo` | **~313.5 s** | 24 tickets, 17 pending, 7 escalated, 0 held |
| Tests | `pytest` | ~15–25 s | **60 passed** |
| Evaluation | `eval --runs 5` | **~247.6 s** | action/category/injection 100%, stability 100% |
| CI | GitHub Actions | ~30–40 s | lint + tests green |

Committed artifacts: `out/decisions.jsonl`, `out/outbox.jsonl`, `out/rejected.jsonl`, `eval/runs/run_1..5.jsonl`, `eval/summary.json`.

## Requirement status

| Requirement | Status | Where |
| --- | --- | --- |
| **C1** one-command clean run | Done | `make demo` / `python -m app.cli demo` |
| **C2** lead + sub-agents, typed handoffs, one repair, classified failure | Done | `app/agents/`, `app/core/contracts.py`, `app/gateway/model_gateway.py` |
| **C3** pgvector retrieval, current tenant only | Done | `app/agents/retrieval.py` |
| **C4** deterministic checker | Done | `app/agents/checker.py`, `tests/test_checker.py` |
| **C5** approval CLI, exactly-once outbox, audit, one redraft | Done | `app/services/approval.py`, `app/cli/main.py` |
| **C6** non-superuser RLS, FORCE, fail closed, proven by test | Done | `migrations/versions/0001_initial.py`, `tests/test_isolation.py` |
| **C7** Appendix B output, `run --inbox`, idempotent re-run | Done | `app/services/export.py`, `app/services/ingest.py` |
| **E1** metered gateway, budgets, `held_budget` | Done | `app/gateway/`, `tests/test_budget.py` |
| **E2** Postgres leases, retries, dead-letter cases | Done | `app/queue/worker.py`, `tests/test_queue.py` |
| **E3** 5-run eval + `docs/EVAL.md` | Done | `app/services/evaluation.py`, `docs/EVAL.md` |
| **E4** offline pytest suite | Done | `tests/` (60 tests) |
| **S1** circuit breaker, fallback, `CHAOS_FAIL_RATE` | Done | `app/gateway/circuit_breaker.py` |
| **S2** internal and client-safe reports | Done (CLI; no web page) | `app/services/reports.py` |
| **S3** GitHub Actions CI | Done | `.github/workflows/ci.yml` |
| **S4** 50-tenant scaling note | Done | [docs/DECISIONS.md](docs/DECISIONS.md) |

## Assumptions

- Tenant IDs are exactly `northwind` and `harbor`. Unknown tenants are rejected; there is no default.
- Every `draft_reply` and `ask_for_info` waits for human approval. Escalations draft nothing customer-facing.
- A pure thank-you is a courtesy `draft_reply` (`other` / `low`) with no policy claims.
- Wear-item warranty exclusions are answered from the KB; they do not ask for photos that cannot change eligibility.
- Evaluation scores routing (action / category / priority / injection), not draft wording quality.
- `MODEL_BACKEND=fake` is for tests only. Committed demo/eval numbers used real Ollama.
- Small-model output can vary across machines even at temperature 0 with seed 7. Eval reports stability honestly.

## Time spent

Assessment clock started with the empty `start` commit on the public repo. Work after that was committing the runnable system, wiring CI, fixing lint for Actions, and verifying demo / approval / custom tickets on this laptop. Wall-clock demo and eval times above are measured runs of the committed code.

## Repository map

```
app/
  agents/      lead, triage, retrieval, drafter, checker
  core/        config, contracts, policy, injection, state machine
  database/    models, RLS session helpers, repositories, bootstrap
  gateway/     Ollama, fake backend, budget, circuit breaker
  queue/       durable worker (leases, retries, dead letters)
  services/    ingest, seed, export, approval, evaluation, reports, demo
  cli/         Typer commands (`python -m app.cli ...`)
data/          KB + tickets + golden labels (Appendix A)
migrations/    schema + RLS
tests/         60 offline tests
out/           committed decisions / outbox / rejected
eval/          committed 5-run results
docs/          architecture, decisions, runbook, eval, AI usage, limitations
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Decisions](docs/DECISIONS.md)
- [Runbook](docs/RUNBOOK.md)
- [Evaluation](docs/EVAL.md)
- [AI usage](docs/AI_USAGE.md)
- [Limitations](docs/LIMITATIONS.md)

## Integrity

- Golden labels are used only by evaluation. They are never consulted in the decision path.
- Numbers in the docs come from running this repository.
- No paid API on the graded path, no fabricated logs, no hidden grader instructions.
- After `demo`, the outbox only gains rows when a human runs `approval approve`.
