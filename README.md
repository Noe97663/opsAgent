<div align="center">

# 🛡️ OpsAgent

**An internal AI operations agent that turns a messy back-office workflow into a reliable internal product.**

Multi-agent reasoning · RAG-grounded policy checks · human-approval gate · safe action boundaries · immutable audit trail.

</div>

---

## Why this exists

The hard part of back-office automation is **not** getting an LLM to suggest a disposition.
It is making the system *trustworthy*:

- no action commits without authorization,
- every decision is explainable and **grounded in a cited policy**,
- re-running never double-acts,
- and the whole chain of events can be **audited after the fact**.

OpsAgent is built for *that*. The first domain is **Finance invoice/expense triage**, but the
engine — workflow, action broker, approval queue, audit log, ingestion, RAG, eval — is
**domain-agnostic**. A second team can add a new domain by implementing one interface.

> 💡 The entire pipeline runs with the **`mock`** adapter and **no API key**, so the system is
> provable end-to-end without spending a cent.

---

## Architecture at a glance

```
            ┌─────────┐   ┌──────────────────────── workflow (state machine) ───────────────────────┐
 sample/    │ ingest  │   │  validator → policy(RAG) → decision → router                              │
 source ───▶│ + QC +  │──▶│      │          │            │          │                                 │
 adapter    │ lineage │   │      ▼          ▼            ▼          ▼                                 │
            └─────────┘   │  AgentDecision per step (structured output, input digest, citations)     │
                          └───────────────────────────────┬──────────────────────────────────────────┘
                                                          ▼
                          ┌───────────────── ActionBroker (safety core) ─────────────────┐
                          │ 1 allowlist  2 dry-run  3 authorization  4 idempotency  5 retries│
                          └───────┬───────────────────────────────────────┬───────────────┘
                                  │ within auto-approve envelope?          │ outside envelope
                                  ▼                                        ▼
                            commit → mock ledger                    approval queue (RBAC)
                                  │                                        │ approve/reject
                                  └──────────────┬─────────────────────────┘
                                                 ▼
                       append-only, hash-chained AUDIT LOG  ──  verify() detects any tampering
```

Every step writes an audit event. Every state-changing action is a no-op until `commit()`,
which refuses without authorization and is idempotent on a deterministic key.

---

## Quickstart (mock path — no secrets)

```bash
# 1. Install
make setup                      # or: pip install -e ".[dev]"

# 2. Run the whole pipeline, deterministically, with NO API key
opsagent ingest --domain finance_invoices --source sample_items
opsagent run    --all --adapter mock

# 3. Inspect
opsagent cases list
opsagent cases show <case_id>          # full reasoning, citations, lineage, status
opsagent approvals list

# 4. Approve something that needs a human, then commit it
opsagent approvals approve <action_id> --as bob     # bob is an 'approver'
opsagent commit <action_id> --as bob                # broker-executed, idempotent

# 5. Audit + integrity
opsagent audit <case_id> --verify       # prints the chain; --verify checks the hash chain

# 6. Regression eval + metrics
opsagent eval    --domain finance_invoices
opsagent metrics
```

Or drive it over HTTP:

```bash
make serve        # uvicorn on :8000
curl -s localhost:8000/health
curl -s -X POST localhost:8000/ingest -H 'content-type: application/json' -d '{}'
curl -s -X POST localhost:8000/run    -H 'content-type: application/json' -d '{}'
# approval/commit require a bearer token:
curl -s -X POST localhost:8000/approvals/<id>/approve \
     -H 'authorization: Bearer approver-token' -H 'content-type: application/json' -d '{}'
```

---

## The safety core, concretely

The **ActionBroker** enforces five guarantees, in order, for every state-changing action:

| # | Guarantee | What it means |
|---|-----------|---------------|
| 1 | **Allowlist** | An action whose `type` isn't in `DomainPack.allowlist()` is rejected outright. |
| 2 | **Dry-run by default** | `propose()` produces a `ProposedAction(dry_run=True)` with **no side effects**. Side effects happen only in `commit()`. |
| 3 | **Authorization** | `commit()` refuses unless the action is **within the auto-approve envelope** *or* a valid `ApprovalRecord` (by an `approver`/`admin`) exists. |
| 4 | **Idempotency** | `commit()` is keyed on a deterministic `idempotency_key`. A repeat commit returns the prior result and performs **no second side effect**. |
| 5 | **Retries + rate limits** | Outbound tool calls use exponential backoff + jitter, honour `Retry-After`/429, and stay idempotent under retries. |

State-changing tools (only `schedule_payment`) write to a **mock ledger** — nothing ever
leaves the system.

The **audit log** is append-only and hash-chained:
`hash = sha256(prev_hash + canonical(payload) + seq + timestamp)`. There is deliberately
**no mutate or delete path**. `verify()` recomputes the chain and detects any tampering.

The **policy step is RAG-grounded**: limits and prohibitions are read from *retrieved* policy
chunks and every policy decision carries citations. If no relevant policy is retrieved, the
case **escalates** — it never hallucinates policy.

---

## Repository layout

```
opsagent/
  config.py            # env-driven settings, thresholds, local auth tokens
  models.py            # pydantic contracts + SQLAlchemy tables + DomainPack protocol
  db.py / store.py     # engine/session; case load/save
  service.py           # shared orchestration for CLI + API
  api.py  cli.py       # FastAPI service + Typer CLI
  registry.py          # domain-pack discovery
  engine/
    workflow.py        # orchestrator: validate → policy → decide → route
    steps.py           # the four steps (structured output + audit per step)
    broker.py          # ActionBroker — the safety core
    approvals.py       # approval queue + RBAC
    audit.py           # append-only hash-chained log + verify()
    rag.py             # chunk / embed / retrieve with citations
    ingest.py          # source → validate → quality checks → lineage
    metrics.py         # metrics summary + golden regression eval
  adapters/
    llm_base/mock/openai      # structured-output LLM adapters (mock needs no key)
    embed_base/mock/openai    # embedding adapters
    source_dir.py             # the mock directory source
domains/finance_invoices/     # the fully worked domain pack
  domain.py schema.py quality_checks.py tools.py decision_rubric.md
  policy_corpus/  golden/  sample_items/
tests/                        # engine + domain unit/integration tests
```

---

## How a case flows

1. **Ingest** — validate against the payload schema; on failure, an `error` case is recorded
   (the batch never crashes). Run quality checks (required fields, amount sanity, known
   currency, future-date, missing-receipt, **duplicate detection**). Record lineage.
2. **Validate** — completeness/quality; incomplete items route to `request_info`.
3. **Policy (RAG)** — retrieve relevant policy, judge compliance **with citations**; escalate
   if no policy matches.
4. **Decide** — propose a disposition (`approve` / `reject` / `request_info` / `escalate`)
   with a rationale, confidence, and cited chunk ids.
5. **Route** — map to a `ProposedAction`; compute the auto-approve envelope.
6. **Commit or queue** — inside the envelope → auto-commit through the broker; outside →
   approval queue; prohibited / no-policy → escalate.

Read any case and its trail with `opsagent cases show <id>` and `opsagent audit <id> --verify`.

---

## Adding a new domain pack

The engine touches no domain internals. To add e.g. People-onboarding, implement the
`DomainPack` protocol (`opsagent/models.py`) and register it:

```python
class PeopleOnboardingPack:
    name = "people_onboarding"
    PayloadModel = OnboardingPayload
    def quality_checks(self, payload, *, existing_keys): ...
    def policy_corpus_path(self): ...
    def tools(self): ...            # ToolSpec list; mark state_changing correctly
    def allowlist(self): ...
    def auto_approve(self, case, decision): ...   # (ok, reason)
    def decision_rubric(self): ...
    def dedupe_key(self, payload): ...
    def action_params(self, case, action_type): ...
    def execute_tool(self, name, params): ...     # side effects go to a mock ledger
```

No changes to the workflow, broker, approvals, audit, RAG, or eval are required.

---

## The real path (Postgres + pgvector, real model)

The mock path is the default. To run for real:

```bash
# 1. Bring up Postgres + pgvector
docker-compose up -d

# 2. Point at it + supply a key (read from env; never stored in the repo)
export OPSAGENT_DATABASE_URL="postgresql+psycopg://opsagent:opsagent@localhost:5432/opsagent"
export OPENAI_API_KEY="sk-..."        # or ANTHROPIC_API_KEY

# 3. One real-model pass over the sample set
opsagent ingest --domain finance_invoices --source sample_items
opsagent run    --all --adapter openai

# 4. Regenerate the demo from the real run
python scripts/generate_demo.py
```

Storage and adapters are selected purely from environment variables — no code changes.

---

## Configuration (all via env, no secrets in the repo)

| Variable | Default | Purpose |
|----------|---------|---------|
| `OPSAGENT_DATABASE_URL` | `sqlite:///opsagent.db` | SQLite fallback or Postgres+pgvector. |
| `OPSAGENT_LLM_ADAPTER` | `mock` | `mock` / `openai` / `anthropic`. |
| `OPSAGENT_EMBED_ADAPTER` | `mock` | Embedding adapter. |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | — | Only needed for the real path. |
| `OPSAGENT_TOKENS` | demo tokens | `token:user:role,...` bearer-token → user+role map. |

Default local demo identities: `alice` (submitter), `bob` (approver), `carol` (admin).

---

## Development

```bash
make lint      # ruff check + ruff format --check + mypy
make test      # pytest
make lint-test # both (the consolidated gate)
make eval      # golden regression eval
make demo      # regenerate DEMO.md from a mock run
```

CI (`.github/workflows/ci.yml`) runs lint, types, the full test suite, and a key-free
mock-pipeline smoke test on every push/PR.

---

## Design choices & non-goals

- **No real payment execution** — `schedule_payment` writes a mock ledger.
- **No production front end** — the CLI + API are the interface.
- **No secrets required to build or verify** — `mock` source + `mock` LLM run the whole pipeline.
- **Embeddings on the fallback path** are deterministic (hashed distinctive-token vectors) and
  stored as JSON, so the RAG/vector path is fully exercised on SQLite; pgvector is wired in
  `docker-compose` for the real path at scale.

---

<div align="center">
<sub>Built for trustworthiness first. Every commit is authorized, every decision is cited, every event is auditable.</sub>
</div>
