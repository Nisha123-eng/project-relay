# Architecture

Project Relay is a small multi-agent support desk for two tenants, but the
design is deliberately the shape of a larger system: one orchestrator, narrow
sub-agents, deterministic safety gates, a durable queue, metered model calls and
a human approval boundary.

## System diagram

```mermaid
flowchart LR
    IN[jsonl inbox] --> ING[Ingest\nvalidate + reject unknown tenant]
    ING --> Q[(work_queue\nPostgres lease queue)]
    Q --> W[Queue worker]
    W --> L[Lead agent]
    L --> T[Triage agent\nqwen2.5:1.5b]
    L --> R[Retrieval agent\nnomic-embed-text + pgvector]
    L --> P{Deterministic\npolicy}
    P -->|escalate| C[(cases)]
    P -->|draft / ask| D[Drafter\nqwen2.5:3b]
    D --> K[Deterministic checker]
    K -->|fail after 1 repair| C
    K -->|pass| A[(approval queue\npending_approval)]
    A -->|human approve| O[(outbox\nexactly once)]
    A -->|human reject| D
    A -->|second reject| C
    ING --> X[(rejected_tickets)]
    T --> M[(model_calls\nmetering)]
    R --> M
    D --> M
```

## Agents and typed handoffs

Every handoff is a Pydantic model in `app/core/contracts.py`. No agent parses
free text with regular expressions to recover structured fields.

| Stage | Sees | Returns | Cannot see |
| --- | --- | --- | --- |
| Lead (`app/agents/lead.py`) | Ticket, policy outcome, retrieval hits, budget, workflow state | `DecisionRecord` plus persistence side effects | Golden labels |
| Triage (`app/agents/triage.py`) | Ticket text only | `TriageResult` (`category`, `priority`, `action`, `injection_detected`) | KB, other tenants |
| Retrieval (`app/agents/retrieval.py`) | Ticket, tenant-bound DB session | `list[RetrievalHit]` (`kb_id`, `title`, `text`, `score`) | Internal articles |
| Drafter (`app/agents/drafter.py`) | Ticket, public passages, action, missing-detail reason | `DraftResult` (`reply_text`, `cited_kb_ids`) | Internal articles, other tenants |
| Checker (`app/agents/checker.py`) | Draft, ticket, public passages, tenant article metadata | `CheckResult(passed, failures, word_count)` | Models (it is deterministic) |
| Human (`relay approval ...`) | Approval queue, draft, case, audit trail | approve / reject with reason | Model internals |

The lead is the only component that writes the final decision. Sub-agents return
data; they do not change workflow state themselves.

## Data model

Tenant-owned tables (RLS enforced with `FORCE ROW LEVEL SECURITY`):

| Table | Purpose |
| --- | --- |
| `kb_articles` | Tenant KB, 768-d pgvector embedding, `internal` flag |
| `tickets` | Validated inbox rows |
| `retrieval_results` | Ranked public passages used for each ticket/run |
| `drafts` | Versioned drafts; version 2 exists only after one human rejection |
| `decisions` | Appendix B output, one row per ticket |
| `workflow_state` | Approval state machine, draft version, rejection count |
| `approvals` | Every human approve/reject event, unique idempotency key |
| `outbox` | Approved customer text, at most one row per ticket |
| `cases` | Escalations and dead letters with owner, severity, reason |
| `audit_events` | Who / when / what / why for every state change |

Platform tables (no customer or KB content, intentionally outside tenant RLS):

| Table | Purpose |
| --- | --- |
| `tenants` | Tenant registry; the only global table read by the CLI to discover tenants |
| `work_queue` | Durable queue with lease, attempts and idempotency key |
| `model_calls` | One row per model call: task, model, tokens in/out, latency, status, attempt |
| `runs` | Run-level metering and configuration |
| `rejected_tickets` | Rejected input with hash and reason (no body content) |

`decisions.status` is constrained by the database to the four Appendix B values:
`pending_approval`, `escalated`, `held_budget`, `failed`. Approval workflow
states such as `approved`, `redrafting` and `processing` live in
`workflow_state`, so the output contract stays exact.

## Ticket state machine

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> processing
    processing --> pending_approval: draft passed checker
    processing --> escalated: policy / checker / injection / dead letter
    processing --> held_budget: budget exhausted
    processing --> failed: classified model failure
    processing --> queued: worker retry
    pending_approval --> approved: human approve
    pending_approval --> redrafting: first human reject
    pending_approval --> escalated: second human reject
    redrafting --> pending_approval: replacement passed checker
    redrafting --> escalated: checker rejected replacement
    redrafting --> held_budget: budget exhausted
    redrafting --> failed: classified model failure
    held_budget --> processing: explicit retry
    failed --> processing: explicit retry
    approved --> [*]
    escalated --> [*]
```

Invalid transitions raise `InvalidStateError` and are rejected before any row is
written. The database also enforces the four decision statuses with a check
constraint.

## Deterministic policy is the authority

The triage model proposes a category, priority and action. `app/core/policy.py`
then enforces the brief's business rules against the ticket text and tenant:

- prompt injection always escalates before anything else;
- pure gratitude is a courtesy acknowledgement, checked before clinical routing;
- Harbor clinical content always escalates and is never drafted;
- Harbor records require identity/consent and become `ask_for_info`;
- money disputes, refund pressure and legal threats escalate;
- Northwind warranty claims need an order ID and photos, while wear/crash
  exclusions are answered from the KB;
- Northwind address/pincode corrections are normalised to `order_change`, and
  Harbor appointment/opening-hours questions to `appointments`, even when the
  small model files them elsewhere;
- unsupported "other" requests escalate;
- a draft with no retrieved public article escalates instead of inventing policy.

The model can be wrong; the policy layer keeps the final action safe. This is
also why the evaluation can score routing without a drafting model.

## Isolation

Two non-superuser roles are used:

- `relay_owner` owns the schema, runs migrations and seeds. It is
  `NOBYPASSRLS`.
- `relay_app` is the runtime role. It is `NOBYPASSRLS` and has only the grants it
  needs.

Every tenant-owned table has `ENABLE` and `FORCE ROW LEVEL SECURITY`. The policy
is:

```sql
USING (tenant_id = current_setting('app.tenant_id', true))
WITH CHECK (tenant_id = current_setting('app.tenant_id', true))
```

The application binds `app.tenant_id` for the current transaction with
`set_config(..., true)`. If the setting is missing, `current_setting(..., true)`
returns NULL and the predicate matches no rows, so the system fails closed.
Because the setting is transaction-local, a pooled connection cannot leak one
tenant's context into the next request. Seeding still binds a tenant context
because `FORCE` applies to the owner too.

The approval CLI discovers tenants from the global `tenants` table and opens one
tenant-bound transaction per tenant. It never uses a bypassing operator role to
read customer data in bulk.

Ingest rejects any tenant not present in `tenants`, logs the rejection to
`rejected_tickets`, and never falls back to a default tenant.

Internal KB rows are filtered out of retrieval explicitly (`internal = FALSE`) in
addition to being tenant-bound. The checker and the export safety scan both
refuse to emit internal IDs, internal wording or canaries.

## Model gateway

All model calls pass through `app/gateway/model_gateway.py`:

- task-based routing: `qwen2.5:1.5b` for triage, `qwen2.5:3b` for drafting,
  `nomic-embed-text` for embeddings;
- one structured-output repair attempt, then a classified
  `ModelOutputError` (`invalid_json` or `schema_validation`);
- provider failure fallback to a second model, with a circuit breaker;
- every attempt recorded in `model_calls` with tokens and latency;
- per-ticket and per-run budgets read from persisted usage, so a restarted
  worker still sees what was spent;
- budget exhaustion becomes `held_budget`, not a crash.

`MODEL_BACKEND=fake` swaps in a deterministic backend for the test suite. The
fake implements the same gateway interface and is never used for committed eval
numbers.

## Queue and exactly-once behaviour

`work_queue` is claimed with `FOR UPDATE SKIP LOCKED`, leased to a worker, and
retried with exponential backoff plus jitter. Exhausted jobs create a case with
an owner, severity and reason. A restarted worker does not duplicate decisions:
ticket, decision, approval and outbox inserts are all idempotent by primary or
unique key.

Approval writes the outbox and the approval row inside one transaction. The
approval idempotency key includes the draft version, so repeated identical
decisions collapse while a rejection on a later draft is recorded separately.
The outbox has a unique `ticket_id`, so a ticket can appear at most once.

## Outputs and export safety

`export_outputs` scans every decision and outbox row before writing anything. It
refuses the whole export if it finds a canary, staff-only wording, an internal
article ID or body overlap, or another tenant's name. Writes are atomic. This
means a safety bug fails loudly instead of publishing a leak.

`out/decisions.jsonl`, `out/outbox.jsonl` and `out/rejected.jsonl` follow
Appendix B. `eval/runs/run_N.jsonl` uses the same decision shape with a null
draft.
