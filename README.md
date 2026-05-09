# Malicious Email Detection — A2A Multi-Agent DLP

Defensive DLP system that monitors outgoing email from an allowlist of
employees, classifies each message against a static policy corpus, and
routes confirmed violations through a manager-approval review UI before
notifying the employee.

The three agents communicate via the **Agent2Agent (A2A) protocol** using
the official `a2a-sdk`.

```
Gmail Pub/Sub ─▶ Orchestrator ─▶ Agent 1 (Parser)
                                  └─▶ Agent 2 (Classifier)
                                       └─▶ Agent 3 (Notifier) ─▶ Manager Review UI ─▶ Employee
```

## Quick start

1. **Install Docker Desktop** (or Docker Engine + Compose v2).
2. **Copy and edit env**

   ```bash
   cp .env.example .env
   # set GEMINI_API_KEY, COMPANY_DOMAIN, GMAIL_PUBSUB_TOPIC
   ```

3. **Copy the example configs** (the live versions are gitignored — they
   contain real employee/manager addresses for your deployment):

   ```bash
   cp orchestrator/allowlist.example.yaml      orchestrator/allowlist.yaml
   cp agent3_notifier/manager_map.example.yaml agent3_notifier/manager_map.yaml
   # edit both with your real monitored senders and reporting graph
   ```

4. **Drop Gmail OAuth credentials into `./secrets/`**

   See [Gmail OAuth flow](#gmail-oauth-flow) below. You need:

   - `secrets/gmail.json` — OAuth user credentials with the
     `gmail.readonly` scope (used by the orchestrator and Agent 1).
   - `secrets/gmail_send.json` — same OAuth flow but with the
     `gmail.send` scope, for the review UI to send approved emails.

5. **Bring everything up**

   ```bash
   docker compose up --build -d
   docker compose ps           # all services should be healthy
   ```

6. **Smoke test the pipeline** (bypassing Pub/Sub):

   ```bash
   curl -X POST http://localhost:8000/debug/process/<gmail_message_id>
   ```

7. **Run the tests**

   ```bash
   make test
   ```

## Repository layout

```
.
├── docker-compose.yml
├── Makefile                  # `make test`, `make up`, ...
├── .env.example
├── shared/                   # Pydantic schemas + A2A helpers
├── orchestrator/             # FastAPI Pub/Sub webhook + pipeline
├── agent1_parser/            # Gmail message → ParsedEmail (port 8001)
├── agent2_classifier/        # LlamaIndex + Gemini + Pinecone classifier (port 8002)
│   └── policies/             # Markdown policy corpus
├── agent3_notifier/          # Drafts + persists + manager review (8003)
│   └── review_ui/            # Flask review UI (8004)
└── tests/                    # pytest suite (mocked Gemini + Gmail)
```

## Gmail OAuth flow

Gmail's API does **not** allow service-account access to individual user
mailboxes outside a Google Workspace with domain-wide delegation. For
this scaffold we use OAuth user credentials (the canonical "Desktop app"
flow):

1. In the [Google Cloud Console](https://console.cloud.google.com)
   create a project, enable the **Gmail API**, and create an
   OAuth 2.0 Client ID of type **Desktop app**.
2. Download the client JSON (e.g. `client_secret_xxx.json`).
3. Run the standard `google-auth-oauthlib` flow once on a workstation
   with a browser to mint an authorized user file. A minimal helper:

   ```python
   from google_auth_oauthlib.flow import InstalledAppFlow
   flow = InstalledAppFlow.from_client_secrets_file(
       "client_secret_xxx.json",
       scopes=["https://www.googleapis.com/auth/gmail.readonly"],
   )
   creds = flow.run_local_server(port=0)
   open("secrets/gmail.json", "w").write(creds.to_json())
   ```

4. Repeat with `gmail.send` to produce `secrets/gmail_send.json`. In a
   real deployment the *send* identity should be a separate service
   mailbox (e.g. `dlp-notifier@company.com`), not the monitored
   employee's own account.

The credentials are mounted **read-only** into the orchestrator and
Agent 1 / Agent 3 containers via `./secrets/`.

## Pub/Sub topic creation

1. Create a Pub/Sub topic, e.g. `gmail-dlp-events`, and a
   **push subscription** whose endpoint is your orchestrator's
   `/gmail/webhook` URL (publicly reachable — use Cloud Run, ngrok, or a
   load balancer).
2. Grant `gmail-api-push@system.gserviceaccount.com` the
   `roles/pubsub.publisher` role on that topic.
3. Set `GMAIL_PUBSUB_TOPIC=projects/<project>/topics/<topic>` in `.env`.
4. Call `users.watch` once (and renew daily — see below).

## Watch renewal

Gmail's `users.watch` registration expires after 7 days. The
orchestrator ships a `renew_watch.py` script:

```bash
docker compose exec orchestrator python -m orchestrator.renew_watch
```

Schedule this **daily** via cron / systemd timer / Cloud Scheduler:

```cron
17 6 * * *  docker compose exec -T orchestrator python -m orchestrator.renew_watch
```

`users.watch` is called with `labelIds=["SENT"]` and
`labelFilterAction="include"` so you only receive history events for
outbound mail.

## Adding a policy

Drop a new Markdown file into `agent2_classifier/policies/`. The first
heading line (`# Title`) becomes the policy title surfaced to the
classifier and review UI.

The corpus is embedded with Gemini `text-embedding-004` and stored in a
**Pinecone serverless** index (`PINECONE_INDEX_NAME`, default
`dlp-policies`). On boot Agent 2 attaches to the existing index; it only
re-embeds and upserts when the index is empty or when you ask for it.
After editing a policy, set `PINECONE_REINDEX=true` for one boot:

```bash
PINECONE_REINDEX=true docker compose up -d agent2
# once it's healthy, flip it back so subsequent restarts are cheap
docker compose up -d agent2
```

You can also inspect the index from the [Pinecone console](https://app.pinecone.io)
to confirm vector count after policy changes.

## Adding a monitored sender

Edit `orchestrator/allowlist.yaml` and either restart the orchestrator
or wait for it to reload (the file is read on every webhook request).

```yaml
monitored_senders:
  - alice@company.com
  - bob@company.com
  - new.hire@company.com   # add here
```

While you're at it, add the new hire to
`agent3_notifier/manager_map.yaml` so violations route to the right
reviewer.

## Manager review flow

1. Agent 3 receives a `ViolationVerdict`, drafts a notice, and persists
   it to Postgres with `status='pending_review'`.
2. The manager (resolved from `manager_map.yaml`) receives an
   out-of-band email with a link:
   `${REVIEW_BASE_URL}/drafts/{draft_id}`.
3. The manager opens the link and sees the verdict, retrieved policy
   excerpts, and an editable draft.
4. **Approve & send** posts to `/drafts/{draft_id}/approve`. The UI
   updates the row to `approved`, sends the (possibly edited) draft to
   the employee via Gmail, and on success transitions the row to
   `sent`. Send failures leave the row in `approved`.
5. **Reject** posts to `/drafts/{draft_id}/reject`, sets
   `status='rejected'`, and records the manager's reason. No mail is
   sent.

The notifier task **does not block** waiting for approval. It returns
`{draft_id, status: pending_review}` as soon as the row is persisted
and the manager email is queued.

## How the SQL fallback works

RAG over the policy corpus is the primary retrieval path, but vector
similarity has predictable failure modes:

1. **Buried identifiers.** A short AWS access key inside an otherwise
   innocuous email (`"here are the prod settings"`) doesn't move the
   embedding much — the email is mostly logistics text.
2. **Flat distributions.** Top-5 results all score within a narrow band,
   so there's no clear winner to confidently surface.
3. **Below-threshold top score.** Nothing in the corpus is a strong
   semantic match.

To cover these, Agent 2 maintains a **SQLite index** built from the
policy markdown frontmatter at startup (`policy_db.py`). The index is
queryable by:

- **regex pattern hits** (`AKIA...`, Luhn-valid card numbers, RSA private
  key blocks, etc. — see `pattern_detectors.py`)
- **recipient context** (`applies_to: external_recipients` /
  `internal_only` / `all`)
- **keyword tokens** in the email subject and body

The fallback fires when *any* of these hold after the initial vector
retrieval:

- top similarity score `< RAG_MIN_TOP_SCORE` (default `0.55`)
- spread between top-1 and top-5 `< RAG_MIN_SPREAD` (default `0.08`)
- at least one regex pattern detector matched

Tuning: lower `RAG_MIN_TOP_SCORE` to trust RAG more (less fallback
activity); raise it to use the fallback more aggressively. Pattern
detectors always trigger fallback regardless of threshold.

### Worked example

Email body: *"Hey Bob, here are the prod settings. Access Key:
AKIAIOSFODNN7EXAMPLE."*

1. RAG returns 5 chunks at scores 0.42 / 0.41 / 0.39 / 0.39 / 0.38 — top
   score below `0.55` and spread under `0.08`.
2. `aws_access_key` pattern detector fires.
3. Fallback queries `policy_patterns WHERE pattern_name = 'aws_access_key'`
   → POL-003 (Credentials in Email).
4. POL-003 enters the LLM prompt labelled `source=sql_fallback,
   matched patterns: aws_access_key`, with the full policy body (not a
   chunk-level excerpt).
5. The classifier prompt rule about credential patterns tells the LLM to
   trust the detector — verdict: violation, POL-003.

The fallback is cheap: SQLite + compiled regexes adds ~10–20 ms per
classification and zero additional LLM calls.

The SQLite DB is a *derived* index. The markdown files remain canonical
and the DB is rebuilt from scratch on every Agent 2 startup.

## Logging policy

The orchestrator's audit log records:
- `gmail_message_id`
- `classification`
- `confidence`
- `body_sha256` (never the body itself)

Full body content is only persisted to the `notification_drafts` table
for confirmed violations. `no_violation` and `uncertain` results are
hashed-only.

## Testing

```bash
make test
```

The suite covers:
- Schema roundtrip for every model in `shared/schemas.py`
- Agent 2 classifier verdict logic on 6 labeled fixtures, with Gemini
  responses mocked
- A2A `Message` / `SendMessageRequest` envelope construction
- Orchestrator pipeline driven against `httpx.MockTransport`-stubbed
  agents
- SQL fallback components: each regex pattern detector (positive and
  negative cases), the SQLite policy index build, fallback retrieval
  against a real in-memory DB, RAG/fallback merge & dedupe, and
  threshold gating

No tests hit Gmail or Gemini — they're fully offline.
