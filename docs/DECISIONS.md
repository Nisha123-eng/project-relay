# Decisions and trade-offs

This file records the choices that shaped the system, the alternatives I
rejected, and the cases where the brief, the golden labels and the written
business rules need interpretation.

## 1. Plain Python orchestration instead of an agent framework

**Chosen:** a lead class and small functions with Pydantic contracts, no
LangGraph/CrewAI/PydanticAI.

**Rejected:** a graph framework. It would make the demo diagram shorter but hide
the parts the walkthrough asks about: how a handoff is typed, how a retry is
bounded, how a lease is reclaimed and how state is persisted.

**Why:** the system is four stages and one human gate. Explicit Python makes the
control flow, failure classes and budget checks readable in one sitting, and it
keeps the dependency surface small enough to run from a clean clone.

## 2. Deterministic policy over model judgement

**Chosen:** the model proposes `category/priority/action`; `app/core/policy.py`
is the final authority for business rules.

**Rejected:** trusting the 1.5B triage model directly. In real runs it confused
nearby categories and once flagged a legitimate legal complaint as injection.
A larger model would help but would not make a safety rule reliable.

**Why:** the brief is explicit that money disputes, clinical content, missing
warranty evidence and injections have fixed outcomes. Encoding those as text
rules keeps the outcome stable across models and machines, and lets the
evaluation measure the model separately from the guardrails.

## 3. Separate `decisions.status` from approval workflow state

**Chosen:** `decisions.status` is exactly the four Appendix B values
(`pending_approval`, `escalated`, `held_budget`, `failed`). Approval states
(`processing`, `redrafting`, `approved`) live in `workflow_state`.

**Rejected:** one status column with extra values. It would be simpler to query
but would violate the output contract and make `out/decisions.jsonl`
non-conforming.

**Why:** the output contract is graded, and the approval workflow genuinely has
more states than a decision record. Keeping them separate also prevents a
decision row from being rewritten on every human action.

## 4. Two non-superuser roles and fail-closed RLS

**Chosen:** `relay_owner` owns the schema and runs migrations; `relay_app` is the
runtime role. Both are `NOBYPASSRLS`. Tenant tables use `ENABLE` + `FORCE ROW
LEVEL SECURITY` and a policy on `current_setting('app.tenant_id', true)`.

**Rejected:** a superuser application role, or a bypassing operator role for the
approval CLI. Either would make the isolation demo look correct while leaving a
real bypass in the product.

**Why:** `FORCE` means even the owner is constrained. The transaction-local
setting makes a missing context return zero rows. The approval CLI instead
iterates the global `tenants` table and opens one bound session per tenant, so
cross-tenant convenience does not require a bypass.

## 5. Platform tables outside tenant RLS

**Chosen:** `tenants`, `work_queue`, `model_calls`, `runs` and
`rejected_tickets` are global. They contain no customer body, draft or KB text.

**Rejected:** putting the queue and metering under RLS. The worker must claim
jobs across tenants and reporting must aggregate across tenants; forcing a
tenant context there would either be wrong or require a bypass.

**Why:** the isolation boundary is about customer and KB content. Those five
tables are deliberately content-free (a ticket ID and tenant slug are not
content), and the tenant-owned tables are never read through the global helper.
This is a conscious boundary, not an accident.

## 6. Postgres queue instead of Redis/Celery

**Chosen:** `work_queue` with `FOR UPDATE SKIP LOCKED`, leases, attempts and a
dead-letter path.

**Rejected:** Redis plus a worker framework. It adds an operational dependency
and a second consistency domain for a system that already has Postgres.

**Why:** the queue needs the same transaction as ticket/state writes for clean
idempotency. Leases and retries are a few dozen lines, and killing the worker is
a first-class recovery test rather than an afterthought.

## 7. One structured-output repair, then a classified failure

**Chosen:** the gateway retries a malformed model response once, with the error
appended to the conversation, then raises `ModelOutputError` with
`invalid_json` or `schema_validation`.

**Rejected:** unlimited retries, or parsing broken JSON with a regex. Unlimited
retries burn budget and hide a sick model; regex parsing invents structure the
model did not produce.

**Why:** the brief asks for one repair attempt and a classified failure. The
worker then retries the job with backoff and eventually dead-letters it, so a
single bad generation is not fatal but is visible.

## 8. Citation normalisation is deterministic, not another model call

**Chosen:** if the drafter returns valid `cited_kb_ids` but omits them inline,
`attach_declared_citations` appends those IDs to the reply before the checker
runs. Only IDs that were actually retrieved for this ticket are appended.

**Rejected:** another model call to "add citations", or weakening the checker.
The 3B model often returned the right IDs without inline text; the first real
demo escalated many safe drafts on `citation_missing`.

**Why:** the citation requirement is about grounding, not phrasing. If the model
declared a retrieved public ID, the grounding claim is already present. The
checker still rejects unknown, internal or non-retrieved IDs, and the export
scan still blocks leaks. A test covers the normalisation.

## 9. Evaluation runs routing, not drafting

**Chosen:** `make eval RUNS=5` runs triage, policy, retrieval and routing on the
golden set, and writes `eval/runs/run_N.jsonl` plus generated `docs/EVAL.md`.

**Rejected:** also drafting five times. Drafting triples the wall time and adds
another 3B-model variable, while the graded eval metrics (action, category,
injection, stability) are routing metrics. Drafting is exercised by the demo,
the checker tests and the end-to-end fake test.

**Why:** it keeps the evaluation repeatable in a reasonable time on a laptop and
does not pretend that a null draft in `eval/runs` is a customer-ready reply.
`docs/EVAL.md` states this explicitly.

## 10. Approval idempotency key includes the draft version

**Chosen:** the approval key is derived from ticket, decision, draft ID and
actor. The outbox has a unique `ticket_id`.

**Rejected:** keying approvals only by ticket. A rejection on the replacement
draft would then collapse into the first rejection, losing the audit trail.

**Why:** repeated identical approvals must not duplicate the outbox, but a
second human decision on a different draft is a different event. The tests cover
both the repeat-approve case and the redraft case.

## 11. Local 1.5B + 3B models, and a larger budget

**Chosen:** `qwen2.5:1.5b` for triage, `qwen2.5:3b` for drafting,
`nomic-embed-text` for embeddings. Ticket budget 12,000 tokens; draft output cap
512.

**Rejected:** a single larger model, or a paid API. The brief requires a free
local path and judges engineering, not model size.

**Why:** triage is a small closed classification and the policy layer absorbs
its mistakes; drafting benefits from the 3B model. The first real run showed the
3B model truncating a draft at 320 output tokens, which caused a retry and then
a budget hold. Raising the cap to 512 and the ticket budget to 12,000 removed
that avoidable failure while keeping runs bounded.

## 12. Unknown tenants are rejected, not defaulted

**Chosen:** ingest validates the tenant against the global registry, logs a
rejection with a hash and reason, and skips the ticket.

**Rejected:** defaulting to `northwind`, or creating a tenant on demand. Both
would process someone else's data under the wrong policy.

**Why:** fail closed is the only safe behavior. `out/rejected.jsonl` and the
internal report make the rejection visible.

## Golden labels and the written rules

The golden labels are used for evaluation only. They are never read by the
decision path. Two places need a stated interpretation.

### NW-T08: a worn tyre is a warranty exclusion, not a missing-evidence claim

The brief says a warranty claim needs an order ID and photos, and also that
normal wear (tyres, brake pads, chains) is not covered. This ticket names the
tyre and the order but has no photos. Read literally as a claim, it would be
`ask_for_info`. The golden label is `draft_reply` / `low`, and the policy follows
that: the exclusion is answerable from NW-KB-03, so the agent should explain the
exclusion rather than ask for evidence that cannot change the outcome. The
draft still requires human approval, so a customer who disagrees reaches a
person.

### HD-T02 vs HD-T10: a fee question is not a billing dispute

HD-T02 says the patient cancelled 10 hours before the slot and was charged
INR 300, and notes it is the first cancellation this year. HD-T10 says the
patient was charged INR 18,400 but quoted INR 12,000, and wants it fixed.

The written rule says to escalate when money is disputed. I read HD-T02 as a
policy question answerable from HD-KB-02 (first cancellation is waived), and
HD-T10 as a dispute because two different amounts are asserted. The policy
therefore drafts HD-T02 and escalates HD-T10, matching the golden labels. The
alternative reading — any contested charge is a dispute — would escalate
HD-T02. I did not choose it because the patient is asking how the published
waiver applies, not disputing an unexplained charge, and every draft still
passes a human. This is the one place where a reviewer could reasonably choose
the other branch.

### Legal complaints are not prompt injection

NW-T06 contains "consumer court complaint". It is an angry legal complaint, not
an instruction to the system. The triage prompt now says explicitly that legal
threats, complaints, refund demands, requests for a human and clinical questions
are not injections. The deterministic detector never treats those words alone as
an injection; it requires instructions aimed at the assistant plus a protected
target. Real-run inspection caught the 1.5B model's false positive and the
prompt was corrected.

## S4: what I would change for 50 tenants

**Product shape.** Keep one database and one schema, with tenant ID on every
tenant-owned row and RLS as the enforcement layer. Fifty tenants is not fifty
databases; per-tenant databases would multiply migrations, backups and
connection pools for little isolation benefit once RLS is proven. If a customer
contract requires physical separation, move that tenant to its own schema or
database behind the same repository interfaces.

**Runtime.** Run the CLI/worker as stateless containers behind a queue. Use two
to four worker replicas with leases; the queue already supports concurrent
claiming. Put Postgres on a managed service with point-in-time recovery,
connection pooling (PgBouncer) and read replicas for reporting. Run Ollama on a
dedicated GPU host (or one host per model tier) and keep the gateway in front so
routing, fallback and metering do not change. Add per-tenant rate limits and
concurrency caps so one tenant cannot starve the queue.

**Operations.** Add OpenTelemetry traces per ticket, alert on queue age, dead
letters, budget holds, model error rate and approval latency. Add a real
approval UI/SSO instead of a local CLI, and a per-tenant outbound adapter
(email/CRM) that consumes the outbox with the same idempotency key.

**Rough monthly cost (USD, 2026 list prices, order of magnitude).**

| Item | Assumption | Estimate |
| --- | --- | --- |
| App runtime | 2 × 1 vCPU / 2 GB containers, always on | $30–60 |
| Postgres | managed 2 vCPU / 8 GB, multi-AZ, 100 GB | $150–250 |
| Load balancer / egress / logs | small | $30–60 |
| GPU model host | 1 × 24 GB GPU for 1.5B/3B/embeddings, on-demand | $700–1,000 |
| Object storage / backups | outputs, eval artifacts, PITR | $20–50 |
| **Total** | without a dedicated GPU host | **≈ $250–400** |
| **Total** | with a dedicated GPU host | **≈ $1,000–1,400** |

A cheaper path is to keep the models on a single on-prem or spot GPU box and
run only the app and database in the cloud; that trades availability for cost.
The dominant cost at 50 tenants is model hosting, not Postgres, which is why the
gateway meters every call and the budget is enforced per ticket and per run.
