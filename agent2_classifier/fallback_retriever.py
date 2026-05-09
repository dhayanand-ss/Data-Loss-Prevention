"""Structured-search fallback for Agent 2.

Activates when RAG returns weak results. Looks up policies in the
SQLite index by:

1. Pattern hits from ``pattern_detectors``
2. Recipient context (external vs internal-only) via ``applies_to``
3. Naive keyword tokenization of the subject + body

Returns ``PolicyMatch`` records with ``source="sql_fallback"`` and
``similarity_score=None`` — they came in via structured matching, not
vector retrieval, so similarity is undefined here.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from typing import Iterable

from shared.schemas import ParsedEmail, PolicyMatch

from agent2_classifier.pattern_detectors import detect_patterns


log = logging.getLogger(__name__)


_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")

# Trim very common English words that would otherwise match a lot of policies.
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "this", "that", "from", "have", "you",
        "your", "are", "but", "not", "all", "any", "can", "will", "was",
        "were", "has", "had", "they", "them", "their", "our", "out", "into",
        "about", "just", "what", "when", "how", "why", "who", "which", "get",
        "got", "let", "like", "want", "need", "send", "sent", "here", "there",
        "also", "only", "more", "than", "then", "now", "some", "thing",
        "things", "make", "made", "much", "very", "well", "would", "could",
        "should", "please", "thanks", "thank", "hey", "hi", "hello", "regards",
    }
)


def _tokenize(text: str) -> set[str]:
    return {
        m.group().lower()
        for m in _TOKEN_RE.finditer(text or "")
        if m.group().lower() not in _STOPWORDS
    }


def _is_internal(addr: str, domain: str) -> bool:
    return addr.lower().endswith("@" + domain.lower())


def _allowed_applies_to(parsed: ParsedEmail, company_domain: str) -> tuple[str, ...]:
    all_recipients = [*parsed.recipients, *parsed.cc, *parsed.bcc]
    if not all_recipients:
        # No recipients means we can't tell — be permissive.
        return ("all", "external_recipients", "internal_only")
    internal_only = all(_is_internal(r, company_domain) for r in all_recipients)
    if internal_only:
        return ("all", "internal_only")
    return ("all", "external_recipients")


def _row_to_match(row: sqlite3.Row, excerpt: str) -> PolicyMatch:
    return PolicyMatch(
        policy_id=row["policy_id"],
        policy_title=row["title"],
        similarity_score=None,
        excerpt=excerpt,
        source="sql_fallback",
    )


def _query_by_patterns(
    conn: sqlite3.Connection,
    patterns: Iterable[str],
    allowed_applies_to: tuple[str, ...],
) -> list[sqlite3.Row]:
    pat_list = list(patterns)
    if not pat_list:
        return []
    placeholders = ",".join("?" * len(pat_list))
    apply_placeholders = ",".join("?" * len(allowed_applies_to))
    sql = (
        f"SELECT DISTINCT p.* FROM policies p "
        f"JOIN policy_patterns pp ON pp.policy_id = p.policy_id "
        f"WHERE pp.pattern_name IN ({placeholders}) "
        f"AND p.applies_to IN ({apply_placeholders})"
    )
    return list(conn.execute(sql, (*pat_list, *allowed_applies_to)).fetchall())


def _query_by_keywords(
    conn: sqlite3.Connection,
    tokens: set[str],
    allowed_applies_to: tuple[str, ...],
    *,
    min_hits: int = 1,
) -> list[tuple[sqlite3.Row, int]]:
    if not tokens:
        return []
    placeholders = ",".join("?" * len(tokens))
    apply_placeholders = ",".join("?" * len(allowed_applies_to))
    sql = (
        f"SELECT p.*, COUNT(DISTINCT pk.keyword) AS hit_count FROM policies p "
        f"JOIN policy_keywords pk ON pk.policy_id = p.policy_id "
        f"WHERE pk.keyword IN ({placeholders}) "
        f"AND p.applies_to IN ({apply_placeholders}) "
        f"GROUP BY p.policy_id "
        f"HAVING hit_count >= ? "
        f"ORDER BY hit_count DESC"
    )
    rows = conn.execute(
        sql, (*tokens, *allowed_applies_to, min_hits)
    ).fetchall()
    return [(r, int(r["hit_count"])) for r in rows]


def fallback_retrieve(
    parsed_email: ParsedEmail,
    db_conn: sqlite3.Connection,
    rag_results: list[PolicyMatch],
    *,
    matched_patterns: list[str] | None = None,
    company_domain: str | None = None,
) -> list[PolicyMatch]:
    """Run the SQL fallback and return policies not already in ``rag_results``.

    The full policy body is included as the excerpt — fallback matches
    don't have a vector chunk, so we give the LLM the whole policy.
    """

    if company_domain is None:
        company_domain = os.environ.get("COMPANY_DOMAIN", "company.com")
    if matched_patterns is None:
        matched_patterns = detect_patterns(parsed_email)

    allowed = _allowed_applies_to(parsed_email, company_domain)

    pattern_rows = _query_by_patterns(db_conn, matched_patterns, allowed)

    tokens = _tokenize((parsed_email.subject or "") + " " + (parsed_email.body_plain or ""))
    keyword_rows = _query_by_keywords(db_conn, tokens, allowed)

    rag_ids = {m.policy_id for m in rag_results}

    seen: set[str] = set()
    matches: list[PolicyMatch] = []

    for row in pattern_rows:
        pid = row["policy_id"]
        if pid in rag_ids or pid in seen:
            continue
        seen.add(pid)
        matches.append(_row_to_match(row, row["full_text"]))

    for row, _hits in keyword_rows:
        pid = row["policy_id"]
        if pid in rag_ids or pid in seen:
            continue
        seen.add(pid)
        matches.append(_row_to_match(row, row["full_text"]))

    return matches


def merge_and_dedupe(
    rag_results: list[PolicyMatch],
    fallback_results: list[PolicyMatch],
) -> list[PolicyMatch]:
    """Combine RAG and fallback matches, keeping the first occurrence per policy_id.

    RAG results come first because they carry similarity scores. A
    duplicate ``policy_id`` from the fallback path is dropped — the spec
    is explicit that policies should not appear twice in the prompt.
    """

    seen: set[str] = set()
    out: list[PolicyMatch] = []
    for match in [*rag_results, *fallback_results]:
        if match.policy_id in seen:
            continue
        seen.add(match.policy_id)
        out.append(match)
    return out
