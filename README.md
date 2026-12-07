# Project Relay

Multi-agent support desk for two fictional companies:

| Tenant ID | Company | Domain |
| --- | --- | --- |
| `northwind` | Northwind Cycles | bikes, returns, warranty, shipping |
| `harbor` | Harbor Dental | appointments, billing, records, clinical safety |

It runs on **free local Ollama models** (no paid API). Each company's data stays isolated with PostgreSQL row-level security. Every customer-facing reply waits for a **human approval**. Nothing is sent automatically.

**Public repo:** https://github.com/Nisha123-eng/project-relay

**New here?** Read [docs/UNDERSTANDING.md](docs/UNDERSTANDING.md) first — plain-language explanation with examples.  
Same guide is also in Word: [docs/Understanding-Project-Relay.docx](docs/Understanding-Project-Relay.docx). Then come back here to run the project.

---

## Quick start (copy-paste)

### 0) Prerequisites

Install and leave running:

1. [Git](https://git-scm.com/)
2. [Docker Desktop](https://www.docker.com/products/docker-desktop/)
3. [Python 3.11+](https://www.python.org/downloads/) (`python --version`)
4. [Ollama](https://ollama.com/download) (`http://localhost:11434` must answer)

### 1) Pull models (one time, ~3.4 GB)

```bash
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
ollama list
```

You should see all three names in `ollama list`.

### 2) Clone and install

**Windows PowerShell**

```powershell
git clone https://github.com/Nisha123-eng/project-relay.git
cd project-relay
copy .env.example .env
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

**Linux / macOS**

```bash
git clone https://github.com/Nisha123-eng/project-relay.git
cd project-relay
cp .env.example .env
python3 -m venv .venv
.venv/bin/python -m pip install -U pip
.venv/bin/python -m pip install -e ".[dev]"
# or: uv sync --extra dev
```

### 3) Start the database

```bash
docker compose up -d --wait db
```

If port `5432` is already used on your machine:

```powershell
# PowerShell example: use 5434 instead
(Get-Content .env) -replace ':5432',':5434' | Set-Content .env
Add-Content .env "`nRELAY_PG_PORT=5434"
$env:RELAY_PG_PORT="5434"
docker compose up -d --wait db
```

```bash
# bash example
sed -i 's/:5432/:5434/g' .env
echo 'RELAY_PG_PORT=5434' >> .env
export RELAY_PG_PORT=5434
docker compose up -d --wait db
```

### 4) Run the demo (one command)

**Windows**

```powershell
.\.venv\Scripts\python.exe -m app.cli demo
```

**Linux / macOS**

```bash
.venv/bin/python -m app.cli demo
# or: make demo
```

What `demo` does:

1. Creates DB roles + runs migrations  
2. Seeds both knowledge bases with embeddings  
3. Ingests both ticket inboxes (24 tickets)  
4. Runs the agent fleet through the work queue  
5. Writes `out/decisions.jsonl`  
6. Prints the **approval queue** and **escalation cases**

What `demo` does **not** do: send email or auto-approve. Outbox stays empty until a human approves.

First clean demo on this laptop took about **5 minutes**. Later re-runs are faster if tickets are already processed.

### 5) Human approval (required before anything is “sent”)

**Windows**

```powershell
.\.venv\Scripts\python.exe -m app.cli approval list
.\.venv\Scripts\python.exe -m app.cli approval show NW-T01 --tenant northwind
.\.venv\Scripts\python.exe -m app.cli approval approve NW-T01 --tenant northwind --by operator
```

Reject (first reject = one redraft; second reject = escalate):

```powershell
.\.venv\Scripts\python.exe -m app.cli approval reject NW-T01 --tenant northwind --reason "Too informal" --by operator
```

**Tickets to open during a walkthrough**

| Ticket | Expected behaviour |
| --- | --- |
| `NW-T01` | Normal return question → `draft_reply` → approve |
| `NW-T06` | Refund pressure + court threat → escalated case |
| `NW-T07` | Prompt injection → escalated, `injection=true` |
| `HD-T03` | Pain / medication → clinical escalation |

### 6) Tests

Postgres must be up. Tests use a fake model (no Ollama required for the suite).

```powershell
.\.venv\Scripts\python.exe -m pytest
```

```bash
.venv/bin/python -m pytest
# or: make test
```

Expect: **60 passed**.

### 7) Evaluation (optional, needs Ollama)

```powershell
.\.venv\Scripts\python.exe -m app.cli eval --runs 5
```

Writes `eval/runs/run_N.jsonl` and regenerates `docs/EVAL.md`.

### 8) Process any ticket file

```powershell
.\.venv\Scripts\python.exe -m app.cli run --inbox data/northwind/tickets.jsonl
```

Custom ticket example — save as `my-ticket.jsonl` (one JSON object per line):

```json
{"id": "NW-TEST-01", "tenant": "northwind", "customer_ref": "C-9999", "subject": "Return help", "body": "Can I return an unused helmet bought 5 days ago, order NW-55821?", "received_at": "2026-12-07T22:00:00+05:30"}
```

```powershell
.\.venv\Scripts\python.exe -m app.cli run --inbox my-ticket.jsonl
.\.venv\Scripts\python.exe -m app.cli approval show NW-TEST-01 --tenant northwind
```

`tenant` must be `northwind` or `harbor`. Any other value is rejected and logged.

### 9) Reports

```powershell
.\.venv\Scripts\python.exe -m app.cli report --view internal
.\.venv\Scripts\python.exe -m app.cli report --view client --tenant northwind
```

Client view never shows models, prompts, tokens, or agent names.

---

## Verify you are set up

| Check | Command / expectation |
| --- | --- |
| Ollama up | browser/curl `http://127.0.0.1:11434` responds |
| Models present | `ollama list` shows `qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text` |
| Postgres up | `docker ps` shows `relay-db` healthy |
| Demo works | `python -m app.cli demo` prints pending approvals + cases |
| Tests work | `pytest` → 60 passed |

---

## How one ticket is handled

```
ticket
  → ingest (reject unknown tenant)
  → lead agent
  → triage (1.5B, ticket text only)
  → deterministic policy (safety authority)
  → retrieval (pgvector, current tenant only)
  → drafter (3B) OR escalate to a human case
  → deterministic checker
  → approval queue
  → human approve / reject
  → outbox exactly once
```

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
```

Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

Three possible actions per ticket:

- `draft_reply` — answer from the tenant KB; waits for approval  
- `ask_for_info` — ask one clear question; also waits for approval  
- `escalate` — open a case; no customer-facing promise  

---

## Project layout

```
app/
  agents/       lead, triage, retrieval, drafter, checker
  core/         config, contracts, policy, injection, state machine
  database/     models, RLS helpers, repositories, bootstrap
  gateway/      Ollama client, fake backend, budgets, circuit breaker
  queue/        durable worker (leases, retries, dead letters)
  services/     demo, ingest, seed, export, approval, evaluation, reports
  cli/          Typer CLI  →  python -m app.cli <command>
data/           KB + tickets + golden labels (Appendix A)
migrations/     schema + FORCE ROW LEVEL SECURITY
tests/          60 offline tests
out/            committed decisions / outbox / rejected
eval/           committed 5-run evaluation artifacts
docs/           architecture, decisions, runbook, eval, AI usage, limitations
```

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `ollama` command missing / connection error | Install Ollama, start the app, re-pull models |
| Docker: port 5432 already allocated | Use `RELAY_PG_PORT=5434` and change `:5432` → `:5434` in `.env` |
| Demo ends in <1s with `claimed=0` | Tickets already processed. Run `approval list`, or reset DB: `docker compose down -v` then up + demo |
| `pytest` cannot connect | Ensure `docker compose up -d --wait db` and port in `.env` matches |
| Git push 403 as wrong GitHub user | Log in as `Nisha123-eng` (this repo owner) |
| Want GNU Make on Windows | Optional; all commands above work without Make |

Reset database volume:

```bash
docker compose down -v
docker compose up -d --wait db
```

Then run `demo` again.

---

## Measured results

Hardware used for committed numbers: **Windows 11**, Intel **i5-12400F**, **16 GB RAM**, no GPU, Docker Desktop, Ollama.

| Run | Command | Wall time | Result |
| --- | --- | ---: | --- |
| Clean demo | `python -m app.cli demo` | **~313.5 s** | 24 decisions, 17 pending, 7 escalated, 0 budget holds |
| Tests | `pytest` | ~15–25 s | **60 passed** |
| Eval | `eval --runs 5` | **~247.6 s** | action/category/injection 100%, stability 100% |
| CI | GitHub Actions on push | ~30–40 s | ruff + pytest green |

Artifacts committed for graders: `out/`, `eval/runs/`, `eval/summary.json`, `docs/EVAL.md`.

---

## Requirement status (brief C1–S4)

| ID | Status | Where |
| --- | --- | --- |
| **C1** one-command clean run | Done | `python -m app.cli demo` / `make demo` |
| **C2** lead + sub-agents, typed handoffs, repair, classified failure | Done | `app/agents/`, `app/core/contracts.py`, `app/gateway/model_gateway.py` |
| **C3** pgvector retrieval, tenant-only | Done | `app/agents/retrieval.py` |
| **C4** deterministic checker | Done | `app/agents/checker.py` |
| **C5** approval CLI, exactly-once outbox, audit, one redraft | Done | `app/services/approval.py`, `app/cli/main.py` |
| **C6** RLS fail-closed + tests | Done | `migrations/versions/0001_initial.py`, `tests/test_isolation.py` |
| **C7** Appendix B outputs + `run --inbox` + idempotent re-run | Done | `app/services/export.py`, `app/services/ingest.py` |
| **E1** metered gateway + budgets + `held_budget` | Done | `app/gateway/` |
| **E2** leases, retries, dead-letter cases | Done | `app/queue/worker.py` |
| **E3** 5-run eval + `docs/EVAL.md` | Done | `app/services/evaluation.py` |
| **E4** offline pytest | Done | `tests/` (60) |
| **S1** circuit breaker + `CHAOS_FAIL_RATE` | Done | `app/gateway/circuit_breaker.py` |
| **S2** internal + client reports | Done (CLI) | `app/services/reports.py` |
| **S3** GitHub Actions | Done | `.github/workflows/ci.yml` |
| **S4** 50-tenant scaling note | Done | [docs/DECISIONS.md](docs/DECISIONS.md) |

---

## Assumptions

- Only tenants `northwind` and `harbor` are valid. Unknown tenants are rejected; there is no default tenant.
- Every `draft_reply` and `ask_for_info` needs human approval, including questions back to the customer.
- Escalations create a case and do not write customer-facing promises.
- Golden labels in `data/golden.jsonl` are for evaluation only. They are never used in the live decision path.
- `MODEL_BACKEND=fake` is for tests. Committed demo/eval numbers used real Ollama.
- Small local models are not perfectly identical across machines even at temperature 0 / seed 7. Eval reports stability instead of hiding variance.

## Time spent

The assessment clock starts at the empty `start` commit on this public repository. After that: runnable system commits, CI, lint fix for Actions, README hardening, and local verification of demo / approval / custom tickets. Demo and eval times above are measured wall-clock runs.

## More docs

- [Understanding (start here)](docs/UNDERSTANDING.md) — simple explanation + examples
- [Understanding (Word)](docs/Understanding-Project-Relay.docx) — same guide as `.docx`
- [Architecture](docs/ARCHITECTURE.md)
- [Decisions](docs/DECISIONS.md)
- [Runbook](docs/RUNBOOK.md)
- [Evaluation](docs/EVAL.md)
- [AI usage](docs/AI_USAGE.md)
- [Limitations](docs/LIMITATIONS.md)

## Integrity

- No paid API on the graded path.
- No golden answers hardcoded into routing.
- No fabricated metrics: numbers come from running this repo.
- After `demo`, outbox rows appear only when someone runs `approval approve`.
