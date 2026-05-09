# Build: Malicious Email Detection System (A2A Multi-Agent)

Build a defensive DLP-style system that monitors outgoing email from an allowlist of employees, classifies each message against a static policy corpus, and routes confirmed violations through manager approval before notifying the employee. The three agents communicate via the **A2A (Agent2Agent) protocol** using the official `a2a-sdk`.

## Stack

- Python 3.11+
- `a2a-sdk` (official Python SDK for Agent2Agent protocol)
- FastAPI / Starlette (A2A servers run on Starlette)
- LangChain (Agent 1 tool calls)
- LlamaIndex (Agent 2 policy retrieval)
- Gemini (`google-generativeai`) for LLM + embeddings
- Google API Python client (Gmail API)
- Postgres (notification draft state)
- Pydantic v2 (shared schemas)
- Docker + docker-compose

## Architecture

Four containerized services, each in its own process:

```
Gmail Pub/Sub → Orchestrator (FastAPI) → Agent 1 → Agent 2 → Agent 3
                                          (Parser)  (Classifier) (Notifier)
                                                                      ↓
                                                              Manager Review UI
                                                              (Postgres state)
                                                                      ↓
                                                              Email to Employee
```

Each agent exposes:
- `GET /.well-known/agent.json` → Agent Card
- `POST /` → JSON-RPC 2.0 endpoint for `message/send`

Agents exchange data as A2A `DataPart` payloads (JSON conforming to shared Pydantic schemas).

## Repository layout

```
malicious-email-detector/
├── docker-compose.yml
├── .env.example
├── README.md
├── shared/
│   ├── __init__.py
│   ├── schemas.py
│   └── a2a_helpers.py
├── orchestrator/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   ├── gmail_client.py
│   └── allowlist.yaml
├── agent1_parser/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py
│   ├── executor.py
│   └── gmail_parser.py
├── agent2_classifier/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py
│   ├── executor.py
│   ├── policy_index.py
│   └── policies/
│       ├── data_handling.md
│       ├── external_sharing.md
│       └── confidentiality.md
└── agent3_notifier/
    ├── Dockerfile
    ├── requirements.txt
    ├── server.py
    ├── executor.py
    ├── drafter.py
    ├── db.py
    └── review_ui/
        ├── app.py
        └── templates/
            └── review.html
```

## Shared Pydantic schemas (`shared/schemas.py`)

These are the data contracts between agents. Validate on receipt in every agent.

- `Attachment`: filename, mime_type, size_bytes, sha256, gmail_attachment_id
- `ParsedEmail`: gmail_message_id, thread_id, sender, recipients, cc, bcc, subject, body_plain, body_html, attachments, sent_at, headers
- `PolicyMatch`: policy_id, policy_title, similarity_score, excerpt
- `ViolationVerdict`: gmail_message_id, classification (`"violation" | "no_violation" | "uncertain"`), confidence (0–1), matched_policies, reasoning, suggested_severity (`"low" | "medium" | "high" | None`), parsed_email_ref
- `NotificationDraft`: draft_id, employee_email, manager_email, subject, body, verdict, created_at, status (`"pending_review" | "approved" | "rejected" | "sent"`)

Don't put attachment blobs in `Attachment` — only metadata. Agents fetch content on demand by `gmail_attachment_id`.

## Agent 1: Email Parser

**Skill:** `extract_email_content`
**Input DataPart:** `{"gmail_message_id": str}`
**Output DataPart:** `ParsedEmail`

Implement:
- Agent Card published at `/.well-known/agent.json` via `A2AStarletteApplication`
- `AgentExecutor.execute()` that:
  1. Extracts `gmail_message_id` from incoming `DataPart`
  2. Calls Gmail API (`users.messages.get` with `format=full`)
  3. Walks the MIME tree recursively to extract `text/plain` body, decode base64url
  4. Extracts attachment metadata (no blobs)
  5. Returns `ParsedEmail` as a `DataPart` in a response `Message`
- Proper task lifecycle: `submitted → working → completed/failed`
- Use `InMemoryTaskStore` from `a2a.server.tasks`
- Run on port 8001

Gmail API needs scope `https://www.googleapis.com/auth/gmail.readonly`. Credentials at `/secrets/gmail.json` (OAuth2 user credentials, not service account — Gmail API doesn't allow domain-wide service account access for individual mailboxes without Workspace admin setup; document this in README).

## Agent 2: Policy Classifier

**Skill:** `classify_violation`
**Input DataPart:** `ParsedEmail`
**Output DataPart:** `ViolationVerdict`

Implement:
- Build LlamaIndex `VectorStoreIndex` from `./policies/` directory at startup (use `SimpleDirectoryReader`)
- Use `GeminiEmbedding` (`models/text-embedding-004`) and `Gemini` LLM (`models/gemini-1.5-pro`)
- On task receipt:
  1. Validate input as `ParsedEmail`
  2. Retrieve top-5 policy chunks using `subject + body[:2000]` as query
  3. Build a prompt that includes email fields, recipients, attachments, and the retrieved policy excerpts
  4. Call Gemini with strict JSON output instruction
  5. Parse JSON response, filter `matched_policies` to only those the LLM confirmed (not all retrieved)
  6. Return `ViolationVerdict` as `DataPart`
- Run on port 8002

**Critical prompt rules** (include verbatim in the system prompt):
- Semantic similarity alone is NOT a violation — reason about intent and content
- If all recipients are internal (matching `@<company_domain>`), policies about external sharing don't apply
- Prefer `"uncertain"` over `"violation"` when evidence is ambiguous
- Output strict JSON, no prose, no markdown fences

Sample policy file `policies/external_sharing.md`:
```markdown
# External Sharing Policy

Employees must not share customer PII (names, addresses, payment info, SSNs)
with recipients outside the @company.com domain without prior approval from
the Data Protection Officer. Pricing strategy documents marked "Confidential"
must not be sent to competitors or external partners.
```

Create 3 sample policy files like this for the scaffold.

## Agent 3: Notifier

**Skill:** `draft_and_route_notice`
**Input DataPart:** `ViolationVerdict`
**Output DataPart:** `{"draft_id": str, "status": "pending_review"}`

Implement:
- On task receipt:
  1. Validate input as `ViolationVerdict`
  2. Use Gemini to draft an employee notification email (firm, factual, non-accusatory tone) referencing matched policies and the reasoning
  3. Resolve manager email from a static `manager_map.yaml` (employee → manager)
  4. Persist `NotificationDraft` to Postgres with `status="pending_review"`
  5. Send manager an out-of-band email with link `https://review.local/drafts/{draft_id}`
  6. Complete the A2A task — **do not block waiting for approval**
- Run on port 8003

**Review UI** (separate Flask or FastAPI app inside `agent3_notifier/review_ui/`):
- `GET /drafts/{draft_id}` → render draft + verdict reasoning + matched policy excerpts, with Approve / Reject / Edit & Approve buttons
- `POST /drafts/{draft_id}/approve` → set status to `approved`, call Gmail API to send to employee, update status to `sent`
- `POST /drafts/{draft_id}/reject` → set status to `rejected`, log reason

Postgres schema:
```sql
CREATE TABLE notification_drafts (
    draft_id UUID PRIMARY KEY,
    gmail_message_id TEXT NOT NULL,
    employee_email TEXT NOT NULL,
    manager_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    verdict_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at TIMESTAMPTZ,
    reviewed_by TEXT,
    rejection_reason TEXT
);
```

## Orchestrator

FastAPI app on port 8000.

Endpoints:
- `POST /gmail/webhook` → receives Gmail Pub/Sub push, decodes the base64 envelope, resolves `historyId` to new SENT-label message IDs via `users.history.list`, filters senders against `allowlist.yaml`, runs the A2A pipeline
- `GET /health` → liveness check

Pipeline function:
1. Use `A2ACardResolver` to fetch each agent's card from its base URL
2. Use `A2AClient.send_message()` with a `Message` containing a `DataPart` payload
3. Extract `DataPart` from the response, validate as the next stage's input schema
4. Chain: msg_id → Agent 1 → ParsedEmail → Agent 2 → ViolationVerdict → (if `classification == "violation"`) → Agent 3
5. For `"uncertain"` and `"no_violation"`, write to an audit log table — do not invoke Agent 3

Allowlist format (`allowlist.yaml`):
```yaml
monitored_senders:
  - alice@company.com
  - bob@company.com
```

## Environment variables (`.env.example`)

```
GEMINI_API_KEY=
GMAIL_CREDENTIALS_PATH=/secrets/gmail.json
DATABASE_URL=postgresql://postgres:postgres@db:5432/notifier
COMPANY_DOMAIN=company.com
ALLOWLIST_PATH=/app/allowlist.yaml
AGENT1_URL=http://agent1:8001
AGENT2_URL=http://agent2:8002
AGENT3_URL=http://agent3:8003
```

## docker-compose.yml

Five services: `orchestrator`, `agent1`, `agent2`, `agent3`, `db` (postgres:16). Each agent in its own container with its own Dockerfile. Mount `./secrets/` read-only into orchestrator and agent1. Mount `./agent2_classifier/policies/` read-only into agent2.

## Tests

Create `tests/` with pytest tests for:
- Schema validation roundtrip for every model in `shared/schemas.py`
- Agent 2 classifier accuracy on a fixture of 6 labeled emails (3 violation, 3 non-violation) — use a mocked Gemini response so tests don't hit the API
- A2A message envelope construction (Message → SendMessageRequest)
- Orchestrator pipeline with all three agents mocked (use `httpx.MockTransport`)

## Things to get right

1. **A2A task lifecycle is mandatory.** Every executor must enqueue task state transitions (`submitted → working → completed`) via `event_queue.enqueue_event(task)`. Failures go to `TaskState.failed` with a status message — never raise unhandled exceptions out of the executor.

2. **Don't block on human review inside an A2A task.** Agent 3 completes its task as soon as the draft is persisted and the manager is notified. The actual send happens in the separate review UI, triggered by manager action.

3. **Validate every DataPart on receipt.** Use `Model.model_validate(data_part.root.data)`. Malformed input → `TaskState.failed` with a clear message, not a 500.

4. **Gmail watch expires every 7 days.** Add a `renew_watch.py` script and document a daily cron in the README.

5. **Watch the SENT label specifically.** `users.watch` with `labelIds=["SENT"]` and `labelFilterAction="include"`.

6. **Logging policy.** Audit log stores hashes of email bodies + verdicts, not full content. Full content only retained in `notification_drafts` for confirmed violations.

7. **Tone of the employee notification.** The drafter prompt for Agent 3 must produce factual, non-accusatory language. Include this constraint explicitly in the prompt and add an example in the docstring.

## Deliverables

- All files for the layout above, fully implemented (no `...` placeholders, no "TODO" stubs in core logic)
- Working `docker-compose up` with health checks for all services
- README with: setup steps, Gmail OAuth flow, Pub/Sub topic creation, watch renewal, how to add a policy, how to add a monitored sender, how the manager review flow works
- A `make test` target that runs the pytest suite

Build it.
