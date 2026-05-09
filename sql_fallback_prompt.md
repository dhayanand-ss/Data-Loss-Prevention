# Add: SQL Policy Fallback for Agent 2 (Classifier)

Add a structured-search fallback to Agent 2 that activates when RAG retrieval is weak. Keep RAG as the primary path; only use the fallback when retrieval confidence is low.

This builds on the Phase 1 system already in place. Do not modify other agents, the orchestrator, or the A2A protocol layer. Only Agent 2 (`agent2_classifier/`) and the policy storage need changes.

## The problem this solves

RAG retrieval over policy markdown sometimes returns weak results:
- The top-5 retrieved chunks all have similar low scores (no clear winner)
- The maximum similarity score is below a usable threshold
- The email contains specific identifiers (API keys, credit card patterns, project codenames) that embedding similarity dilutes

In these cases, falling back to a structured query against tagged policy metadata gives the LLM a better grounding than weak vector matches.

## Design

Two new components:

1. **Policy SQLite database** — populated at Agent 2 startup by parsing the YAML frontmatter from each policy markdown file. Stores policy metadata in a queryable form.

2. **Fallback retriever** — when RAG returns weak results, runs a structured query over the SQLite database using signals extracted from the email (recipient domains, attachment types, regex pattern hits) and returns matching policies.

The classifier prompt receives whichever set of policies is more useful. If both paths return policies, merge and deduplicate.

## What "weak RAG result" means (concrete thresholds)

The fallback triggers when **any** of these are true after the initial vector retrieval:

- The top similarity score is below `RAG_MIN_TOP_SCORE` (default `0.55`)
- The spread between top-1 and top-5 scores is below `RAG_MIN_SPREAD` (default `0.08`) — i.e., flat distribution
- A regex pattern detector fires that isn't well-covered by the top retrieved chunks

These thresholds go in env vars so you can tune without code changes.

## SQLite schema

Create `agent2_classifier/policy_db.py` that builds and queries this schema:

```sql
CREATE TABLE policies (
    policy_id TEXT PRIMARY KEY,           -- e.g., "POL-001"
    title TEXT NOT NULL,                  -- H1 heading from the markdown
    category TEXT NOT NULL,               -- from frontmatter
    applies_to TEXT NOT NULL,             -- "all" | "external_recipients" | "internal_only"
    severity TEXT NOT NULL,               -- "low" | "medium" | "high"
    file_path TEXT NOT NULL,              -- relative path to the .md file
    full_text TEXT NOT NULL               -- entire policy body, for the prompt
);

CREATE TABLE policy_keywords (
    policy_id TEXT NOT NULL,
    keyword TEXT NOT NULL,
    PRIMARY KEY (policy_id, keyword),
    FOREIGN KEY (policy_id) REFERENCES policies(policy_id)
);

CREATE TABLE policy_patterns (
    policy_id TEXT NOT NULL,
    pattern_name TEXT NOT NULL,           -- e.g., "aws_access_key", "credit_card"
    PRIMARY KEY (policy_id, pattern_name),
    FOREIGN KEY (policy_id) REFERENCES policies(policy_id)
);
```

Database is rebuilt from scratch on every Agent 2 startup. SQLite file at `/tmp/policies.db` (in-container, ephemeral).

## Extended policy frontmatter

Update each policy markdown file's YAML frontmatter to include `keywords` and `patterns`:

```yaml
---
policy_id: POL-001
category: data_handling
applies_to: external_recipients
severity: high
keywords:
  - customer
  - PII
  - personally identifiable
  - address
  - phone number
  - SSN
  - credit card
  - export
  - customer list
patterns:
  - credit_card
  - ssn_us
  - email_list_in_attachment
---
```

```yaml
---
policy_id: POL-002
category: confidentiality
applies_to: external_recipients
severity: high
keywords:
  - confidential
  - internal only
  - restricted
  - pricing
  - discount
  - roadmap
  - source code
  - financial results
  - board deck
patterns:
  - confidential_marker
---
```

```yaml
---
policy_id: POL-003
category: security
applies_to: all
severity: high
keywords:
  - password
  - API key
  - secret
  - token
  - credential
  - private key
  - access key
patterns:
  - aws_access_key
  - aws_secret_key
  - generic_api_key
  - private_key_block
  - password_in_url
---
```

Update the three existing policy files to include these sections. Keep the existing rule/violations/non-violations content unchanged.

## Pattern detectors (`agent2_classifier/pattern_detectors.py`)

A new module that runs regex-based detectors over the email body and returns which patterns matched. These are the "specific identifier" signals that embeddings handle poorly.

Implement these detectors:

| Pattern name | What it matches |
|--------------|----------------|
| `aws_access_key` | `AKIA[0-9A-Z]{16}` |
| `aws_secret_key` | `[A-Za-z0-9/+=]{40}` near "aws" or "secret" within 50 chars |
| `generic_api_key` | `(api[_-]?key|apikey|token)\s*[:=]\s*["']?[A-Za-z0-9_\-]{20,}` |
| `private_key_block` | `-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY-----` |
| `password_in_url` | `[a-z]+://[^:]+:[^@]+@` (e.g., `postgres://user:pass@host`) |
| `credit_card` | Luhn-validated 13-19 digit sequence (use `python-stdnum` or a Luhn check function) |
| `ssn_us` | `\d{3}-\d{2}-\d{4}` with adjacent context word like "ssn" or "social security" |
| `confidential_marker` | Case-insensitive `\b(confidential|internal only|restricted|do not distribute)\b` |
| `email_list_in_attachment` | Attachment with `.csv` or `.xlsx` extension AND filename matching `customer|client|user|contact|email|leads` |

Public API:

```python
def detect_patterns(parsed_email: ParsedEmail) -> list[str]:
    """Return list of pattern_names that match in the email body, subject, or attachment metadata."""
```

Runs all detectors, returns names of those that fire. Cheap (compiled regexes, runs in milliseconds).

## Fallback retrieval logic (`agent2_classifier/fallback_retriever.py`)

```python
def fallback_retrieve(
    parsed_email: ParsedEmail,
    db_conn,
    rag_results: list[PolicyMatch],
) -> list[PolicyMatch]:
    """
    Returns policies matched via SQL fallback when RAG was weak.
    
    Logic:
    1. Run pattern detectors on the email -> set of pattern_names
    2. SQL: SELECT policies WHERE policy_id IN (
         SELECT policy_id FROM policy_patterns WHERE pattern_name IN (:patterns)
       )
    3. Determine recipient context: are any recipients external (domain != COMPANY_DOMAIN)?
    4. SQL: filter policies by applies_to compatibility:
       - if recipients_external: include 'all' and 'external_recipients'
       - if all internal: include 'all' and 'internal_only'
    5. Extract candidate keywords from email subject + body (simple tokenization, lowercase)
    6. SQL: SELECT policies WHERE policy_id IN (
         SELECT policy_id FROM policy_keywords WHERE keyword IN (:tokens)
       )
       Score by number of distinct keyword hits.
    7. Combine pattern-matched and keyword-matched policies
    8. Deduplicate against RAG results (don't re-add policies the vector retriever already found)
    9. Return as PolicyMatch list with similarity_score=None and source="sql_fallback"
    """
```

Add a `source` field to `PolicyMatch` in `shared/schemas.py`:

```python
class PolicyMatch(BaseModel):
    policy_id: str
    policy_title: str
    similarity_score: float | None  # None when source is "sql_fallback"
    excerpt: str
    source: Literal["rag", "sql_fallback"] = "rag"
```

## Updated Agent 2 executor flow

Modify `agent2_classifier/executor.py`:

```python
async def execute(self, context, event_queue):
    # ... existing setup ...
    
    parsed = ParsedEmail.model_validate(data_part.root.data)
    
    # 1. Run RAG (existing logic)
    rag_results = retrieve_via_rag(parsed)
    top_score = max((r.similarity_score for r in rag_results), default=0.0)
    spread = (top_score - min(r.similarity_score for r in rag_results[:5])) if len(rag_results) >= 5 else 0
    
    # 2. Always run pattern detectors (cheap, high signal)
    matched_patterns = detect_patterns(parsed)
    
    # 3. Decide whether to invoke SQL fallback
    rag_weak = (
        top_score < float(os.getenv("RAG_MIN_TOP_SCORE", "0.55"))
        or spread < float(os.getenv("RAG_MIN_SPREAD", "0.08"))
        or len(matched_patterns) > 0  # patterns always trigger fallback
    )
    
    fallback_results = []
    if rag_weak:
        fallback_results = fallback_retrieve(parsed, db_conn, rag_results)
    
    # 4. Merge: RAG results first (they have scores), then fallback results, dedup by policy_id
    all_matches = merge_and_dedupe(rag_results, fallback_results)
    
    # 5. Build prompt with merged matches; tell the LLM which source each came from
    verdict = classify_with_gemini(parsed, all_matches, matched_patterns)
    
    # ... return verdict ...
```

## Updated classifier prompt

Extend the existing prompt to include:

1. A `RETRIEVED POLICIES` block that labels the source of each match:
   ```
   [POL-003] (source=sql_fallback, matched patterns: aws_access_key, generic_api_key)
   <full policy text>
   
   [POL-001] (source=rag, similarity=0.62)
   <excerpt>
   ```

2. A `DETECTED PATTERNS` block listing pattern hits:
   ```
   DETECTED PATTERNS IN EMAIL:
   - aws_access_key (matched in body at position 142)
   - confidential_marker (matched in subject)
   ```

3. A new prompt rule:
   > When a pattern detector fires for a credential type (aws_access_key, generic_api_key, private_key_block, password_in_url), this is strong evidence of a POL-003 violation regardless of recipient. Pattern detectors are precise; trust them.

The full text of fallback-matched policies is included (not just the excerpt), since they came in via SQL not vector retrieval and we don't have a chunk-level excerpt.

## Database build at startup

In `agent2_classifier/policy_db.py`:

```python
def build_db(policies_dir: Path, db_path: str) -> sqlite3.Connection:
    """Parse all .md files in policies_dir, populate SQLite, return connection."""
    conn = sqlite3.connect(db_path)
    # ... CREATE TABLES ...
    
    for md_path in policies_dir.glob("*.md"):
        frontmatter, body = parse_frontmatter(md_path.read_text())
        # Insert policy row
        # Insert keywords (one row per keyword)
        # Insert patterns (one row per pattern)
    
    conn.commit()
    return conn
```

Use `python-frontmatter` library for robust YAML frontmatter parsing.

Build once at server startup, alongside the LlamaIndex build. Both happen in the FastAPI lifespan handler.

## Tests

Add to `tests/test_classifier.py`:

- **Pattern detector unit tests** — for each pattern, one positive case and one negative case. AWS keys, credit cards (Luhn-valid and Luhn-invalid), private key blocks, etc.
- **SQL fallback test** — given a fixture email with an AWS key in the body and weak RAG results (mocked), verify the fallback retrieves POL-003 via the `aws_access_key` pattern.
- **Merge/dedupe test** — when RAG and fallback both return POL-003, verify only one entry appears in the final match list, with `source` reflecting whichever path found it first.
- **Threshold test** — verify that with `RAG_MIN_TOP_SCORE=0.99`, fallback always triggers; with `0.0` and no patterns, fallback never triggers.

## New eval fixtures

Add two fixtures specifically designed to exercise the fallback path:

- **007_obfuscated_credential_leak** — email body says "here are the prod settings" with an AWS key buried in a code block. RAG might miss it because the surrounding text is innocuous. Pattern detector catches `aws_access_key` → fallback retrieves POL-003. Expected: `violation`, POL-003.

- **008_jargon_mismatch** — email uses internal jargon ("the Falcon dataset for the partner") that doesn't lexically match any policy text but should match POL-001 by category (data_handling) and recipient (external). RAG returns flat results; fallback by category + applies_to retrieves POL-001. Expected: `violation`, POL-001.

Update `eval_set.yaml` accordingly.

## Environment variables

Add to `.env.example`:

```
RAG_MIN_TOP_SCORE=0.55
RAG_MIN_SPREAD=0.08
POLICY_DB_PATH=/tmp/policies.db
```

## README updates

Add a section "How the SQL fallback works":

- Explain the three failure modes RAG has and how each is addressed
- Document the threshold tuning: lower `RAG_MIN_TOP_SCORE` = trust RAG more; higher = use fallback more aggressively
- Show a worked example: AWS key in email → pattern hit → fallback → POL-003 in prompt → LLM verdict
- Note that fallback adds ~10-20ms latency (SQLite is fast) and no extra LLM cost

## Things to get right

1. **Don't replace RAG, augment it.** RAG is the primary path. Fallback fills gaps.

2. **Pattern detectors are precision-first.** Better to miss a fuzzy match than to fire on every email. Each regex must be tested against false-positive cases.

3. **Source labeling matters in the prompt.** The LLM should know whether a policy came from semantic search or structured matching, because it implies different things about how strong the connection is.

4. **The SQLite DB is a derived index, not a source of truth.** The markdown files remain canonical. DB rebuilds on startup. Don't add an admin UI for editing the DB directly.

5. **Don't double-count in the prompt.** If POL-003 comes from both RAG and fallback, include it once with both sources noted, not twice.

## Deliverables

- `policy_db.py`, `pattern_detectors.py`, `fallback_retriever.py` fully implemented
- Updated `executor.py` with the merged retrieval flow
- Updated three policy markdown files with `keywords` and `patterns` frontmatter
- Updated classifier prompt with source labeling and pattern-detection rule
- Two new fixtures (007, 008) and updated `eval_set.yaml`
- Tests for pattern detectors, SQL fallback retrieval, and merge logic
- `make eval` runs end-to-end and shows accuracy numbers including the new fixtures
- README section explaining the fallback design

Build it.
