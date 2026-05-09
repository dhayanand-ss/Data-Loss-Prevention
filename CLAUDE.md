# Malicious Email Detection — A2A Multi-Agent DLP

Defensive DLP system that monitors outgoing email from an allowlist of employees, classifies each message against a static policy corpus, and routes confirmed violations through a manager-approval review UI before notifying the employee. The three agents communicate via the **Agent2Agent (A2A) protocol** using the official `a2a-sdk`.

## Architecture

```
Gmail Pub/Sub ─▶ Orchestrator ─▶ Agent 1 (Parser)
                                  └─▶ Agent 2 (Classifier)
                                       └─▶ Agent 3 (Notifier) ─▶ Manager Review UI ─▶ Employee
```

| Service | Port | Role |
|---|---|---|
| `orchestrator` | 8005→8000 | FastAPI Pub/Sub webhook + pipeline driver |
| `agent1_parser` | 8001 | Gmail message → `ParsedEmail` |
| `agent2_classifier` | 8002 | LlamaIndex + Gemini + Pinecone policy classifier |
| `agent3_notifier` | 8003 | Drafts + persists violation notices |
| `agent3_notifier/review_ui` | 8004 | Flask manager-approval UI |
| `db` | 5433→5432 | Postgres 16 (notifier drafts) |

## Repository layout

```
.
├── docker-compose.yml
├── Makefile                  # make test | up | down | eval | harness | clean
├── .env / .env.example
├── shared/                   # Pydantic schemas + A2A helpers
├── orchestrator/             # FastAPI Pub/Sub webhook + pipeline
│   ├── main.py
│   ├── gmail_client.py
│   ├── renew_watch.py        # daily cron — renews Gmail users.watch
│   └── allowlist.yaml        # monitored senders (hot-reloaded per webhook)
├── agent1_parser/            # Gmail message → ParsedEmail
├── agent2_classifier/
│   ├── policy_index.py       # Pinecone serverless index
│   └── policies/             # Markdown policy corpus (first `# Title` = policy name)
├── agent3_notifier/
│   ├── drafter.py
│   ├── db.py
│   ├── manager_map.yaml      # employee → manager routing
│   ├── outbox/               # JSON drafts (persisted)
│   └── review_ui/            # Flask app
├── secrets/                  # gmail.json, gmail_send.json (mounted :ro)
├── fixtures/emails/          # test fixtures used by harness
├── tests/                    # pytest, fully offline (Gemini + Gmail mocked)
├── run_eval.py
└── run_harness.py
```

## Common commands

```bash
make up          # docker compose up -d
make down
make test        # pytest tests/ -v
make eval        # python run_eval.py
make harness     # interactive: python run_harness.py --fixture <name>
make logs        # tail orchestrator logs
make clean       # down -v + remove __pycache__ + outbox/*.json

# Smoke test the pipeline (bypasses Pub/Sub):
curl -X POST http://localhost:8005/debug/process/<gmail_message_id>

# Renew Gmail watch (must run daily — watch expires in 7 days):
docker compose exec orchestrator python -m orchestrator.renew_watch
```

## Required environment

Set in `.env` (see `.env.example`):

- `GEMINI_API_KEY` — Google Gemini (used by Agent 2 classifier + Agent 3 drafter)
- `PINECONE_API_KEY`, `PINECONE_INDEX_NAME` (default `dlp-policies`), `PINECONE_CLOUD`, `PINECONE_REGION`
- `PINECONE_REINDEX=true` for one boot after editing policies, then flip back to `false`
- `GMAIL_PUBSUB_TOPIC=projects/<project>/topics/<topic>`
- `COMPANY_DOMAIN`
- `DATABASE_URL` (defaults to compose Postgres)
- `REVIEW_BASE_URL` (default `http://localhost:8004`)

## Gmail OAuth

Gmail's API does not allow service-account access to user mailboxes outside Workspace with domain-wide delegation. Use the **Desktop app** OAuth flow:

1. GCP Console → enable Gmail API → create OAuth 2.0 Client ID (Desktop app).
2. Download `client_secret_*.json`.
3. Run `google_auth_oauthlib.InstalledAppFlow.from_client_secrets_file(...).run_local_server(port=0)` once with scope `gmail.readonly`, write `secrets/gmail.json`.
4. Repeat with scope `gmail.send` → `secrets/gmail_send.json` (in production, this should be a separate service mailbox like `dlp-notifier@company.com`, not the monitored employee's account).

`./secrets/` is mounted **read-only** into orchestrator, agent1, and agent3.

## Pub/Sub setup

1. Create topic (e.g. `gmail-dlp-events`) and a **push subscription** pointing at the orchestrator's `/gmail/webhook` URL (publicly reachable — Cloud Run / ngrok / LB).
2. Grant `gmail-api-push@system.gserviceaccount.com` the `roles/pubsub.publisher` role on the topic.
3. Set `GMAIL_PUBSUB_TOPIC` in `.env`.
4. Call `users.watch` once with `labelIds=["SENT"]`, `labelFilterAction="include"` so you only receive outbound history events. Renew daily (cron / Cloud Scheduler).

## Manager review flow

1. Agent 3 receives a `ViolationVerdict`, drafts a notice, persists it with `status='pending_review'`.
2. Manager (resolved via `manager_map.yaml`) gets an out-of-band email linking to `${REVIEW_BASE_URL}/drafts/{draft_id}`.
3. **Approve & send** (`POST /drafts/{draft_id}/approve`) → status `approved` → Gmail send → status `sent`. Send failures leave the row at `approved`.
4. **Reject** (`POST /drafts/{draft_id}/reject`) → status `rejected` with manager's reason. No mail sent.

The notifier task **does not block** on approval — it returns `{draft_id, status: pending_review}` as soon as the row is persisted and the manager email is queued.

## Logging policy

Orchestrator audit log records: `gmail_message_id`, `classification`, `confidence`, `body_sha256`. **Never** the body itself.

Full body content is persisted to `notification_drafts` only for confirmed violations. `no_violation` and `uncertain` results are hashed-only.

## Adding things

- **New policy** → drop a Markdown file in `agent2_classifier/policies/` (first `# Heading` becomes the title). Set `PINECONE_REINDEX=true` for one boot of agent2, then flip back.
- **New monitored sender** → edit `orchestrator/allowlist.yaml` (hot-reloaded per webhook). Also add to `agent3_notifier/manager_map.yaml` for routing.

## Testing

`make test` — fully offline. Covers schema roundtrips, Agent 2 classifier verdict logic against 6 labeled fixtures (Gemini mocked), A2A envelope construction, and orchestrator pipeline against `httpx.MockTransport`-stubbed agents.

## Conventions

- Python with `ruff` (line-length 100), pytest with `asyncio_mode = "auto"`.
- Secrets live in `./secrets/` (gitignored) and are mounted read-only into containers.
- Never commit anything from `secrets/` or any `client_secret_*.json` files.
