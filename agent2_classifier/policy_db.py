"""SQLite-backed structured index over the policy corpus.

Used as a fallback retriever when RAG returns weak results. The DB is a
*derived* index — the markdown files remain canonical. It is rebuilt
from scratch on every Agent 2 startup.

Schema (see ``CREATE TABLE`` statements below):

- ``policies``         — one row per policy file, includes full body
- ``policy_keywords``  — many keywords per policy
- ``policy_patterns``  — many regex pattern names per policy
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml


log = logging.getLogger(__name__)


_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


SCHEMA = """
CREATE TABLE IF NOT EXISTS policies (
    policy_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    applies_to TEXT NOT NULL,
    severity TEXT NOT NULL,
    file_path TEXT NOT NULL,
    full_text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policy_keywords (
    policy_id TEXT NOT NULL,
    keyword TEXT NOT NULL,
    PRIMARY KEY (policy_id, keyword),
    FOREIGN KEY (policy_id) REFERENCES policies(policy_id)
);

CREATE TABLE IF NOT EXISTS policy_patterns (
    policy_id TEXT NOT NULL,
    pattern_name TEXT NOT NULL,
    PRIMARY KEY (policy_id, pattern_name),
    FOREIGN KEY (policy_id) REFERENCES policies(policy_id)
);

CREATE INDEX IF NOT EXISTS idx_policy_keywords_keyword
    ON policy_keywords(keyword);

CREATE INDEX IF NOT EXISTS idx_policy_patterns_pattern
    ON policy_patterns(pattern_name);
"""


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a markdown file into (frontmatter dict, body string).

    Tries the optional ``python-frontmatter`` package first for the most
    forgiving parse, then falls back to a PyYAML-based regex split which
    is sufficient for our well-formed policy files.
    """

    try:  # pragma: no cover - import path depends on env
        import frontmatter  # type: ignore[import-not-found]

        post = frontmatter.loads(text)
        return dict(post.metadata or {}), post.content or ""
    except ImportError:
        pass

    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    fm_text, body = match.group(1), match.group(2)
    meta = yaml.safe_load(fm_text) or {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, body


def _extract_title(body: str, fallback: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return fallback


def _connect(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        # Drop any prior file so the rebuild starts clean.
        Path(db_path).unlink(missing_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def build_db(policies_dir: Path | str, db_path: str = "/tmp/policies.db") -> sqlite3.Connection:
    """Parse all .md files in ``policies_dir`` into the SQLite schema.

    Returns the open connection. Caller owns its lifecycle.
    """

    policies_path = Path(policies_dir)
    if not policies_path.exists():
        raise FileNotFoundError(f"Policies dir not found: {policies_path}")

    conn = _connect(db_path)
    inserted = 0

    for md_path in sorted(policies_path.glob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(text)

        policy_id = str(meta.get("policy_id") or meta.get("id") or md_path.stem)
        category = str(meta.get("category") or "uncategorized")
        applies_to = str(meta.get("applies_to") or "all")
        severity = str(meta.get("severity") or "medium")
        title = _extract_title(body, fallback=md_path.stem)

        conn.execute(
            "INSERT OR REPLACE INTO policies "
            "(policy_id, title, category, applies_to, severity, file_path, full_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (policy_id, title, category, applies_to, severity, str(md_path.name), body.strip()),
        )

        keywords = meta.get("keywords") or []
        if isinstance(keywords, list):
            for kw in keywords:
                if not kw:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO policy_keywords (policy_id, keyword) VALUES (?, ?)",
                    (policy_id, str(kw).strip().lower()),
                )

        patterns = meta.get("patterns") or []
        if isinstance(patterns, list):
            for pat in patterns:
                if not pat:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO policy_patterns (policy_id, pattern_name) VALUES (?, ?)",
                    (policy_id, str(pat).strip()),
                )

        inserted += 1

    conn.commit()
    log.info("policy_db_built", extra={"db_path": db_path, "policies": inserted})
    return conn
