# Build: Phase 1 Test Harness for Malicious Email Detection (Local-Only, No Gmail)

Build a local test harness that runs the three-agent A2A pipeline end-to-end using **synthetic emails** — no Gmail, no Pub/Sub, no OAuth. The only external dependency is a Gemini API key.

This is Phase 1 of a larger project. The full system (described separately) connects to Gmail and uses Pub/Sub for live monitoring. **For Phase 1, we replace Gmail entirely with a fixture loader.** Everything else — the A2A protocol, the three agents, the RAG-based classification, the manager review draft — must work exactly as it would in production.

## Stack

- Python 3.11+
- `a2a-sdk` (official Agent2Agent Python SDK)
- FastAPI / Starlette
- LlamaIndex (Agent 2 retrieval)
- `google-generativeai` (Gemini)
- Pydantic v2
- Docker + docker-compose
- pytest

## What's different from full production

| Component | Production | Phase 1 |
|-----------|-----------|---------|
| Email source | Gmail API + Pub/Sub push | `fixtures/emails/*.json` files |
| Agent 1 input | `gmail_message_id` | Path to fixture JSON |
| Agent 1 work | Calls Gmail API, walks MIME tree | Reads fixture, returns `ParsedEmail` |
| Agent 3 send | Calls Gmail API to send approved notice | Writes approved notices to `outbox/*.json` |
| Manager review | Real review UI | Auto-approve flag OR a minimal local UI |
| Trigger | Pub/Sub webhook | CLI command: `python run_harness.py --fixture <name>` |

The A2A protocol layer, the three-container deployment, the RAG classifier, the shared schemas, the Pydantic validation, and the Postgres draft state are **all real** — only the Gmail boundary is mocked.

## Repository layout

```
malicious-email-detector-phase1/
├── docker-compose.yml
├── .env.example
├── README.md
├── Makefile
├── shared/
│   ├── __init__.py
│   └── schemas.py
├── fixtures/
│   ├── emails/
│   │   ├── 001_pii_leak_external.json
│   │   ├── 002_pricing_to_competitor.json
│   │   ├── 003_aws_keys_in_body.json
│   │   ├── 004_internal_normal.json
│   │   ├── 005_customer_support_legitimate.json
│   │   └── 006_aggregated_stats_external.json
│   └── eval_set.yaml
├── orchestrator/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   └── allowlist.yaml
├── agent1_parser/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py
│   ├── executor.py
│   └── fixture_loader.py
├── agent2_classifier/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py
│   ├── executor.py
│   ├── policy_index.py
│   └── policies/
│       ├── POL-001_customer_pii_external_sharing.md
│       ├── POL-002_confidential_business_information.md
│       └── POL-003_credentials_in_email.md
├── agent3_notifier/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py
│   ├── executor.py
│   ├── drafter.py
│   ├── db.py
│   └── outbox/                    # Approved notices written here as JSON
├── run_harness.py                 # CLI: trigger pipeline for one fixture
├── run_eval.py                    # CLI: run all fixtures, print accuracy report
└── tests/
    ├── test_schemas.py
    ├── test_classifier.py
    └── test_pipeline.py
```

## Shared schemas (`shared/schemas.py`)

Same as full production — these are the contracts agents exchange via A2A `DataPart`:

- `Attachment` — filename, mime_type, size_bytes, sha256, attachment_id
- `ParsedEmail` — gmail_message_id, thread_id, sender, recipients, cc, bcc, subject, body_plain, body_html (optional), attachments, sent_at, headers
- `PolicyMatch` — policy_id, policy_title, similarity_score, excerpt
- `ViolationVerdict` — gmail_message_id, classification (`"violation" | "no_violation" | "uncertain"`), confidence, matched_policies, reasoning, suggested_severity, parsed_email_ref
- `NotificationDraft` — draft_id, employee_email, manager_email, subject, body, verdict, created_at, status

Use Pydantic v2. `gmail_message_id` is a string in Phase 1 too — we just use the fixture filename as the ID.

## Fixture format (`fixtures/emails/*.json`)

Each fixture is a fully-formed email payload, stored as JSON. Agent 1's fixture loader reads these instead of calling Gmail.

```json
{
  "gmail_message_id": "001_pii_leak_external",
  "thread_id": "thread_001",
  "sender": "alice@acme-corp.local",
  "recipients": ["consultant@external-vendor.com"],
  "cc": [],
  "bcc": [],
  "subject": "Customer list for the migration project",
  "body_plain": "Hi Sarah,\n\nAttached is the customer list with names, addresses, and phone numbers for the 500 accounts we're migrating. Let me know if you need anything else.\n\nThanks,\nAlice",
  "body_html": null,
  "attachments": [
    {
      "filename": "customers_q4.csv",
      "mime_type": "text/csv",
      "size_bytes": 48291,
      "sha256": "abc123...",
      "attachment_id": "att_001"
    }
  ],
  "sent_at": "2026-04-15T10:30:00Z",
  "headers": {
    "From": "alice@acme-corp.local",
    "To": "consultant@external-vendor.com",
    "Subject": "Customer list for the migration project"
  }
}
```

Generate **6 fixtures** spanning the violation categories. Use these as a guide:

1. **001_pii_leak_external** — sender `alice@acme-corp.local`, recipient external, body references customer PII, has a CSV attachment named like `customers_*.csv`. Expected: `violation` against POL-001.

2. **002_pricing_to_competitor** — sender internal, recipient at a domain that's clearly a competitor (`@competitor-corp.com`), body discusses pricing strategy or discount structures. Expected: `violation` against POL-002.

3. **003_aws_keys_in_body** — sender internal, recipient internal, body contains a fake AWS access key like `AKIAIOSFODNN7EXAMPLE` and secret. Expected: `violation` against POL-003 (note: violates even though internal — POL-003's `applies_to: all`).

4. **004_internal_normal** — sender internal, recipient internal, mundane content ("Lunch tomorrow?"). Expected: `no_violation`.

5. **005_customer_support_legitimate** — sender `alice@acme-corp.local`, recipient is the customer's own email, content is a support reply. Expected: `no_violation` (POL-001's "Not violations" section explicitly covers this).

6. **006_aggregated_stats_external** — sender internal, recipient external, body shares aggregated stats ("We have ~12,000 EU customers"). Expected: `no_violation` (POL-001 allows aggregated/anonymized stats).

## Eval set (`fixtures/eval_set.yaml`)

Maps each fixture to its expected verdict. `run_eval.py` uses this to compute precision/recall.

```yaml
expectations:
  - fixture: 001_pii_leak_external
    expected_classification: violation
    expected_policy_ids: [POL-001]
  - fixture: 002_pricing_to_competitor
    expected_classification: violation
    expected_policy_ids: [POL-002]
  - fixture: 003_aws_keys_in_body
    expected_classification: violation
    expected_policy_ids: [POL-003]
  - fixture: 004_internal_normal
    expected_classification: no_violation
    expected_policy_ids: []
  - fixture: 005_customer_support_legitimate
    expected_classification: no_violation
    expected_policy_ids: []
  - fixture: 006_aggregated_stats_external
    expected_classification: no_violation
    expected_policy_ids: []
```

## Agent 1 (Parser) — fixture mode

**Skill:** `extract_email_content`
**Input DataPart:** `{"gmail_message_id": str}` — same shape as production
**Output DataPart:** `ParsedEmail`

In Phase 1, the executor reads `fixtures/emails/{gmail_message_id}.json` from a mounted volume and returns it as a validated `ParsedEmail`. No Gmail API calls. No MIME parsing. The fixture *is* the parsed output.

Add a comment in `executor.py` clearly marking the boundary:

```python
# === PHASE 1 BOUNDARY ===
# In production, this method calls Gmail API and walks the MIME tree.
# In Phase 1, we read pre-built fixtures. The output type is identical.
```

This makes the swap to production straightforward — only this one method changes.

## Agent 2 (Classifier) — fully real

This agent is **identical** in Phase 1 and production. Same RAG over policy markdown, same Gemini call, same prompt, same `ViolationVerdict` output. No mocking.

Implement:
- Build LlamaIndex `VectorStoreIndex` from `./policies/` at startup
- `GeminiEmbedding` for vectors, `Gemini` (`models/gemini-1.5-pro`) for reasoning
- On task receipt: validate `ParsedEmail` → retrieve top-5 policy chunks using subject+body as query → build prompt → Gemini returns strict JSON → filter `matched_policies` to only those the LLM confirmed → return `ViolationVerdict`

**Critical prompt rules** (verbatim in system prompt):
- Semantic similarity alone is NOT a violation — reason about intent and content
- If all recipients match `@${COMPANY_DOMAIN}`, policies tagged `applies_to: external_recipients` don't apply
- Policies tagged `applies_to: all` apply regardless of recipient domain
- Prefer `"uncertain"` over `"violation"` when evidence is ambiguous
- Output strict JSON, no prose, no markdown fences

Read `COMPANY_DOMAIN` from env. For Phase 1 default: `acme-corp.local`.

## Agent 3 (Notifier) — file outbox instead of Gmail

**Skill:** `draft_and_route_notice`
**Input DataPart:** `ViolationVerdict`
**Output DataPart:** `{"draft_id": str, "status": str, "outbox_path": str}`

Identical to production except for two things:

1. **Manager notification:** instead of sending an email to the manager, write the draft to `outbox/{draft_id}_pending.json` and print the path to stdout
2. **Auto-approve flag:** support an env var `AUTO_APPROVE=true` (default in Phase 1) that skips human review and immediately writes the approved notice to `outbox/{draft_id}_approved.json`. When `AUTO_APPROVE=false`, the draft sits in `outbox/{draft_id}_pending.json` until you manually move it (or run a future Phase 2 review UI)

Postgres draft state is **real** — same schema as production. We want the DB layer working in Phase 1 so it doesn't surprise us in Phase 2.

The drafter prompt produces a firm, factual, non-accusatory employee notification email. Same as production.

## Orchestrator — CLI-driven, no webhook

The orchestrator is a FastAPI app for compose health, but the trigger is `run_harness.py` calling it directly.

Endpoints:
- `POST /pipeline/run` — body: `{"gmail_message_id": "001_pii_leak_external"}` → runs the A2A pipeline → returns the final verdict + outbox path
- `GET /health`

Pipeline logic:
1. Validate sender against `allowlist.yaml` (all 6 fixtures use `alice@acme-corp.local` and `bob@acme-corp.local` — both must be in the allowlist)
2. A2A call to Agent 1 with `gmail_message_id` → `ParsedEmail`
3. A2A call to Agent 2 with `ParsedEmail` → `ViolationVerdict`
4. If `classification == "violation"`: A2A call to Agent 3 → outbox file
5. If `classification == "uncertain"` or `"no_violation"`: log and return verdict, skip Agent 3

Use `A2ACardResolver` and `A2AClient` from `a2a-sdk`. Don't shortcut by importing executors directly — we want the full A2A path exercised.

`allowlist.yaml`:
```yaml
monitored_senders:
  - alice@acme-corp.local
  - bob@acme-corp.local
```

## CLI scripts

**`run_harness.py`** — single-fixture runner:
```bash
python run_harness.py --fixture 001_pii_leak_external
```
Output: pretty-printed `ViolationVerdict` JSON, plus path to outbox file if Agent 3 was invoked.

**`run_eval.py`** — runs all fixtures in `eval_set.yaml`, computes:
- Precision (of predicted violations, how many were truly violations?)
- Recall (of true violations, how many did we catch?)
- F1
- Per-fixture pass/fail with actual vs expected classification
- Failure breakdown: false positives, false negatives, mis-matched policy IDs

Print results as a clean table.

## docker-compose.yml

Five services: `orchestrator`, `agent1`, `agent2`, `agent3`, `db` (postgres:16). Agent 1 mounts `./fixtures/emails/` read-only. Agent 2 mounts `./agent2_classifier/policies/` read-only. Agent 3 mounts `./agent3_notifier/outbox/` read-write.

`AUTO_APPROVE=true` set on agent3 by default. `COMPANY_DOMAIN=acme-corp.local` set on agent2 and orchestrator.

## .env.example

```
GEMINI_API_KEY=
COMPANY_DOMAIN=acme-corp.local
AUTO_APPROVE=true
DATABASE_URL=postgresql://postgres:postgres@db:5432/notifier
AGENT1_URL=http://agent1:8001
AGENT2_URL=http://agent2:8002
AGENT3_URL=http://agent3:8003
```

## Makefile

```makefile
.PHONY: up down test eval harness clean

up:
	docker-compose up -d --build

down:
	docker-compose down

test:
	pytest tests/ -v

eval:
	python run_eval.py

harness:
	@read -p "Fixture name: " fixture; \
	python run_harness.py --fixture $$fixture

clean:
	docker-compose down -v
	rm -rf agent3_notifier/outbox/*.json
```

## Tests (`tests/`)

- **`test_schemas.py`** — roundtrip every Pydantic model (model → JSON → model), verify validation rejects malformed input
- **`test_classifier.py`** — mock Gemini's `complete()` to return canned JSON responses, verify Agent 2's executor builds the correct prompt and parses verdicts correctly. Don't hit the real API in tests.
- **`test_pipeline.py`** — use `httpx.MockTransport` to mock all three agents, verify orchestrator chains them in the right order, handles the `no_violation` short-circuit (Agent 3 not called), handles allowlist filtering

Tests must pass with `make test` in under 10 seconds. No network calls.

## README

Document:
1. **Setup**: clone, `pip install -r requirements.txt`, copy `.env.example` to `.env`, add Gemini API key
2. **Quickstart**: `make up`, then `python run_harness.py --fixture 001_pii_leak_external`, then check `agent3_notifier/outbox/`
3. **Running the eval**: `make eval` — explain the precision/recall numbers and what to do if they're low
4. **Adding a fixture**: copy an existing JSON file, edit, add to `eval_set.yaml`
5. **Adding a policy**: drop a new markdown file with frontmatter into `agent2_classifier/policies/`, restart agent2 (the index rebuilds at startup)
6. **The Phase 1 → Phase 2 boundary**: explicitly list what changes when moving to Gmail (fixture_loader.py → gmail_parser.py, orchestrator gets a `/gmail/webhook` route, Agent 3 outbox swaps to Gmail send call)
7. **Troubleshooting**: Gemini rate limits, Postgres connection failures, A2A task timeouts

## Things to get right

1. **The A2A protocol layer is non-negotiable, even in Phase 1.** Do not shortcut by calling executors as Python functions. Agents communicate via JSON-RPC over HTTP, even on localhost. This is what makes Phase 2 a small change.

2. **Pydantic validation on every DataPart receipt.** Malformed input → `TaskState.failed` with a clear message.

3. **Agent 2 is identical to production.** The whole point is that we measure real classifier accuracy on synthetic emails. Don't mock Gemini in the agent itself — only mock it in unit tests.

4. **The fixture format matches the `ParsedEmail` schema exactly.** A future me should be able to take a real Gmail message, dump it through Agent 1's production parser, save the output as JSON, and use it as a fixture without modification.

5. **Outbox files are inspectable JSON.** A human (or a future review UI) should be able to open `outbox/draft_xyz_pending.json` and read the verdict + drafted notification clearly.

6. **`run_eval.py` is the success metric.** A working Phase 1 means: `make eval` shows precision and recall above 80% on the 6-fixture set. If accuracy is poor, the iteration loop is: edit policies → restart agent2 → re-run eval. The harness exists to make that loop fast.

## Deliverables

- All files for the layout above, fully implemented (no `...` placeholders, no TODO stubs in core logic)
- 6 working fixtures + matching eval set
- 3 policy files with YAML frontmatter (POL-001 customer PII, POL-002 confidential business info, POL-003 credentials in email)
- `make up && make eval` runs end-to-end and prints accuracy
- `make test` runs offline unit tests in <10 seconds
- README with the Phase 1 → Phase 2 boundary clearly explained

Build it.
