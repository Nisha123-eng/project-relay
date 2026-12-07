# Limitations

This is a working local system, not a production deployment. The boundaries are
intentional; I would rather state them than let them be discovered in a
walkthrough.

## What is missing

- **No outbound delivery.** `outbox.jsonl` is the end of the line. There is no
  email/CRM adapter, retry sender or delivery receipt. The exactly-once
  guarantee is about writing the outbox row, not about sending it over a
  network.
- **No web UI or authentication.** Approval is a local CLI. Anyone with shell
  access can approve. A real deployment needs SSO, roles and an approval UI.
- **No real observability stack.** Logs go to stderr and the internal report
  reads the database. There are no traces, metrics dashboards or alerting.
- **No PII redaction.** Ticket bodies and drafts are stored in plain text in
  Postgres; `model_calls` stores tenant/ticket IDs and token counts, not prompt
  text. Encryption at rest, retention rules and redaction are not implemented.
- **No rate limiting or per-tenant quotas.** The queue is fair-ish, but one
  tenant with a large inbox can occupy the worker. Budgets are per ticket and
  per run, not per tenant.
- **No streaming or async HTTP.** Model calls block the worker thread. One
  worker processes one ticket at a time.
- **No migration downgrade tests.** The migration has a `downgrade()` and it is
  straightforward, but it is not exercised in CI.
- **No load test.** The 24-ticket demo and the 5-run evaluation are the only
  measured workloads.
- **No dedicated draft-quality evaluation.** `make eval` scores routing, not the
  wording of drafts. Drafting is covered by the demo, checker tests and the
  end-to-end fake test only.
- **No per-ticket retry command.** A `held_budget` or `failed` ticket needs an
  operator to reset it explicitly; there is no `relay retry` subcommand yet.

## What is fragile

- **Small-model nondeterminism.** `qwen2.5:1.5b` and `qwen2.5:3b` at temperature
  0 with seed 7 are stable but not perfectly deterministic across machines and
  Ollama versions. The policy layer absorbs most routing risk, but category
  accuracy can move by a ticket or two. `docs/EVAL.md` reports the spread
  instead of a single number.
- **Lexical policy rules.** Warranty exclusions, appointment cues and money
  disputes are recognised with regular expressions over normalised text. They
  are general rules, not ticket ID lookups, but a paraphrase outside the cue set
  can fall through to the model's category. Hidden tickets in Hinglish are the
  most likely place for this.
- **Injection detection is multi-signal but finite.** The deterministic detector
  plus the triage flag catches the visible attempts and common shapes, but a
  novel paraphrase could pass. There is no labelled paraphrase benchmark yet.
- **Checker shingle overlap.** The internal-text check compares 5-word shingles
  with internal articles. It is conservative; a draft that coincidentally uses
  the same five words as an internal note would be escalated. Escalation is the
  safe failure, but it costs a human review.
- **Lease without heartbeat.** The worker takes a 600-second lease per job. A
  single job that exceeds that (for example several slow 3B repairs) could be
  reclaimed while still running. Decisions are idempotent, but model spend could
  be duplicated. A production worker should renew its lease between calls.
- **Embedding dimension is fixed at 768.** Switching the embedding model
  requires a migration and a re-seed. There is no automated re-embedding job.
- **The evaluation writes artifacts but does not persist decisions.** It is
  intentionally isolated from the demo database, so `eval/runs` and
  `docs/EVAL.md` are the record. That means you cannot query evaluation
  decisions with `relay report`.

## What I would do with one more day

1. **Add a real approval UI with SSO** and a delivery adapter that consumes the
   outbox idempotently.
2. **Evaluate drafting**, not just routing: citation correctness, word limit,
   grounding and human edit rate, with a small human-labelled sample.
3. **Build a labelled paraphrase set** for injection and for Hinglish warranty /
   order-change requests, then report recall and false positives on it.
4. **Renew leases and add heartbeats**, plus a `relay retry <ticket>` command for
   held/failed tickets.
5. **Add OpenTelemetry traces and alerts** for queue age, dead letters, budget
   holds, model error rate and approval latency.
6. **Add PII retention and encryption**, per-tenant quotas and a per-tenant
   model-call rate limit.
7. **Run the suite against real Ollama in CI** on a nightly schedule (the normal
   CI uses the deterministic fake, as the brief requires).
8. **Add a Postgres integration test for downgrade/upgrade** and a small load
   test for the queue with multiple workers.

These are real gaps, not hypothetical polish. The current system is honest about
where it stops: it drafts, checks, queues and audits; a human still sends.
