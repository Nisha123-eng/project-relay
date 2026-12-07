# Project Relay

A multi-agent customer-support desk for two fictional tenants, built to the
Project Relay brief. It runs entirely on local Ollama models, keeps tenant data
separate with PostgreSQL row-level security, pauses every customer-facing text
for human approval, and proves its behaviour with a real queue, a deterministic
checker, a real evaluation set and an offline test suite.

The point is not the prompt. The point is the control plane around the model:
typed handoffs, deterministic policy, budget metering, leases and retries,
exactly-once approval, fail-closed isolation, and honest measurement.

## What it does

For each ticket in the input JSONL:

1. **Ingest** validates the contract and rejects unknown tenants (logged, never
   processed under a default).
2. **Triage** (`qwen2.5:1.5b`) proposes `category`, `priority`, `action` and an
   injection flag from ticket text only.
3. **Policy** (`app/core/policy.py`) enforces the brief's business rules. The
   model advises; deterministic rules decide.
4. **Retrieval** embeds the ticket with `nomic-embed-text` and searches only the
   current tenant's public KB through pgvector and RLS.
5. **Drafter** (`qwen2.5:3b`) writes a short reply grounded in the retrieved
   passages and cites KB IDs.
6. **Checker** (no model) enforces citations, word limit, canaries, internal
   text, cross-tenant names, Harbor clinical language and customer IDs.
7. **Human approval** is mandatory for `draft_reply` and `ask_for_info`.
   Escalations become cases with an owner, severity and reason. Approval writes
   the outbox exactly once.
8. **Export** scans every row for leaks and writes the Appendix B artifacts.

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

Full detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Stack

Python 3.12 (declares `>=3.11`), Pydantic v2, SQLAlchemy 2, Alembic,
PostgreSQL 17 + pgvector, Typer + Rich, httpx, pytest, ruff, Docker Compose,
GNU Make. No agent framework, no paid API, no hosted inference.

## Quickstart from a clean clone

Prerequisites: Git, Docker, Python 3.11+, GNU Make, and
[Ollama](https://ollama.com/download) running locally.

```bash
# 1. Models (about 3.4 GB total)
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text

# 2. Clone and enter
git clone <your-repo-url> project-relay
cd project-relay

# 3. Optional: copy defaults. The app runs without this file.
cp .env.example .env

# 4. Install (uv recommended; pip/venv fallback is in the Makefile)
uv sync --extra dev

# 5. One command: Postgres, migrations, seed, both inboxes, queue, export
make demo
```

`make demo` starts PostgreSQL with pgvector, creates the two non-superuser roles,
runs migrations, seeds both KBs with embeddings, ingests both inboxes, runs the
queue worker, exports `out/`, and prints the approval queue. It does **not**
approve anything; the outbox stays empty until a human acts.

Then:

```bash
make test                 # offline fake backend + real PostgreSQL RLS tests
make eval RUNS=5          # real Ollama routing evaluation -> docs/EVAL.md
make run INBOX=data/northwind/tickets.jsonl   # any file in the same format
make report ARGS="--view internal"
make report ARGS="--view client --tenant northwind"
```

Approval:

```bash
relay approval list
relay approval show NW-T01 --tenant northwind
relay approval approve NW-T01 --tenant northwind --by alice
relay approval reject  NW-T01 --tenant northwind --reason "Too informal" --by alice
```

On Windows without GNU Make on `PATH`, use `C:\msys64\usr\bin\make.exe` from
PowerShell after adding `C:\msys64\usr\bin` to `PATH`, or run the underlying
commands directly:

```powershell
docker compose up -d --wait db
.venv\Scripts\python.exe -m app.cli demo
.venv\Scripts\python.exe -m pytest
```

The tested Windows path used Python 3.12.16 from uv and Docker Desktop.

## Measured results

Tested on **Windows 11 Pro**, Intel Core **i5-12400F** (6 cores / 12 threads),
**16 GB RAM**, no GPU, Docker Desktop, Ollama serving the three models above.

| Run | Command | Wall time | Result |
| --- | --- | ---: | --- |
| Demo (clean DB) | `make demo` | **313.5 s** | 24 tickets, 24 decisions, 17 pending, 7 escalated, 0 held, 0 outbox |
| Tests | `make test` | (test runtime) | **60 passed**, ruff clean |
| Evaluation | `make eval RUNS=5` | **247.6 s** total (~48.7 s per run) | action=100% category=100% priority=100% injection_recall=100% injection_FP=0% stability=100% |

The demo's own measured wall time excludes the one-time Docker image pull but
includes migrations, embedding, all 24 tickets and export. A cold `uv sync` and
image pull add time on a first run. The machine was not otherwise idle. The
clean demo had one worker retry: NW-T02's 3B draft returned malformed JSON on
its first attempt, the queue retried it with backoff, and the retry succeeded.
There were no dead letters, no duplicates and no budget holds.

Real output is committed in `out/decisions.jsonl`, `out/outbox.jsonl`,
`out/rejected.jsonl`, `eval/runs/run_1..5.jsonl` and `eval/summary.json`. The
outbox contains only rows a human explicitly approved after the demo.

## Requirement status

| Requirement | Status | Where |
| --- | --- | --- |
| **C1** one-command clean run | Done | `make demo` |
| **C2** lead + sub-agents, typed handoffs, one repair, classified failure | Done | `app/agents/`, `app/core/contracts.py`, `app/gateway/model_gateway.py` |
| **C3** pgvector retrieval, current tenant only | Done | `app/agents/retrieval.py`, `kb.search_public` |
| **C4** deterministic checker (all listed rules) | Done | `app/agents/checker.py`, `tests/test_checker.py` |
| **C5** approval CLI, exactly-once outbox, audit, one redraft | Done | `app/services/approval.py`, `app/cli/main.py` |
| **C6** non-superuser RLS, FORCE, fail closed, proven by test | Done | `migrations/versions/0001_initial.py`, `tests/test_isolation.py` |
| **C7** Appendix B output, `make run INBOX=...`, idempotent re-run | Done | `app/services/export.py`, `app/services/ingest.py` |
| **E1** metered gateway, per-ticket/per-run budget, `held_budget` | Done | `app/gateway/`, `tests/test_budget.py` |
| **E2** Postgres leases, retries/backoff, dead-letter cases | Done | `app/queue/worker.py`, `tests/test_queue.py` |
| **E3** 5-run eval, stability, errors, `docs/EVAL.md` | Done | `app/services/evaluation.py`, `docs/EVAL.md` |
| **E4** offline pytest suite (isolation, checker, idempotency, approval, budget) | Done | `tests/` (60 tests) |
| **S1** circuit breaker, fallback, `CHAOS_FAIL_RATE` | Done | `app/gateway/circuit_breaker.py`, `app/gateway/model_gateway.py` |
| **S2** internal and client-safe reports | Done (CLI; no web page) | `app/services/reports.py` |
| **S3** GitHub Actions CI | Partial. Workflow is written at `.github/workflows/ci.yml`, but this GitHub token cannot push Actions files until it has the `workflow` scope. | `.github/workflows/ci.yml` |
| **S4** 50-tenant scaling note and cost | Done | [docs/DECISIONS.md](docs/DECISIONS.md) |

## Assumptions

- The two tenant IDs are exactly `northwind` and `harbor`. Any other value is
  rejected and logged; there is no default tenant.
- `decisions.status` may only contain the four Appendix B values. Approval
  workflow states are stored separately in `workflow_state`.
- Every `draft_reply` and `ask_for_info` needs human approval, including a
  question back. Escalations draft nothing.
- A pure thank-you is a courtesy acknowledgement (`other`, `low`, `draft_reply`)
  even if its words resemble a nearby category. It cites nothing and makes no
  policy claim.
- A warranty claim for a wear item or crash damage is answered as an exclusion
  from the KB rather than asking for photos that cannot change eligibility.
- A first-cancellation fee question is a policy question; a quoted-vs-charged
  mismatch is a money dispute. See [docs/DECISIONS.md](docs/DECISIONS.md).
- The evaluation scores routing only. Draft quality is covered by the demo,
  checker tests and the end-to-end fake test, not by `docs/EVAL.md`.
- `MODEL_BACKEND=fake` exists for tests and is never used for committed numbers.
- Local model output can vary across machines even at temperature 0 with a fixed
  seed. The eval reports per-run spread and stability rather than hiding it.

## Time spent

The four-hour assessment clock was deliberately **not started** in this
workspace, so I am not claiming a four-hour figure. Development was interactive
across several sessions; the numbers in the table above are measured wall-clock
runs of the committed code, not estimates. The git history (once the repository
is initialised and committed) will show the order of work.

## Repository map

```
app/
  agents/      lead, triage, retrieval, drafter, deterministic checker
  core/        config, contracts, policy, injection, state machine, text
  database/    models, session/RLS helpers, repositories, bootstrap
  gateway/     model gateway, Ollama client, fake backend, budget, breaker
  queue/       Postgres lease worker with retries and dead letters
  services/    ingest, seed, export, approval, evaluation, reports, demo
  cli/         Typer commands
data/          exact seed KBs, tickets and golden labels
migrations/    initial schema, RLS policies and grants
tests/         offline test suite (60 tests)
out/           committed final decisions/outbox/rejections
eval/          committed 5-run results and summary
docs/          architecture, decisions, runbook, eval, AI usage, limitations
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md) — agents, contracts, data model, state
  machine, isolation.
- [Decisions](docs/DECISIONS.md) — trade-offs, golden-label interpretations, 50
  tenant scaling and cost.
- [Runbook](docs/RUNBOOK.md) — Ollama down, worker death, budget hold, DB down,
  double rejection.
- [Evaluation](docs/EVAL.md) — real numbers, errors and next steps.
- [AI usage](docs/AI_USAGE.md) — tools used and cases where the assistant was
  wrong.
- [Limitations](docs/LIMITATIONS.md) — what is missing and what I would do next.

## Integrity

- Golden labels are read only by `app/services/evaluation.py`. No ticket ID,
  golden label or seed answer appears in the decision path.
- Every number in the docs comes from running the committed code on this
  machine.
- No hidden reviewer instructions, no paid API, no fabricated logs.
- The outbox is empty after `make demo` by design. A human must approve.
