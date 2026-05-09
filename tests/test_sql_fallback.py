"""Unit tests for the SQL fallback path in Agent 2.

Covers:
- regex pattern detectors (positive + negative cases per detector)
- SQL fallback retrieval against a real (in-memory) SQLite DB built from
  the actual policy markdown files
- merge_and_dedupe between RAG results and fallback results
- threshold gating (RAG_MIN_TOP_SCORE / RAG_MIN_SPREAD)

Fully offline — no Gemini, Pinecone, or HTTP calls.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from shared.schemas import Attachment, ParsedEmail, PolicyMatch

from agent2_classifier.fallback_retriever import (
    fallback_retrieve,
    merge_and_dedupe,
)
from agent2_classifier.pattern_detectors import detect_patterns
from agent2_classifier.policy_db import build_db


POLICIES_DIR = Path(__file__).resolve().parents[1] / "agent2_classifier" / "policies"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _email(
    *,
    subject: str = "",
    body: str = "",
    recipients: list[str] | None = None,
    attachments: list[Attachment] | None = None,
    sender: str = "alice@company.com",
) -> ParsedEmail:
    return ParsedEmail(
        gmail_message_id="t-" + (subject or "x")[:16],
        thread_id="thr",
        sender=sender,
        recipients=recipients or [],
        subject=subject,
        body_plain=body,
        attachments=attachments or [],
    )


@pytest.fixture(scope="module")
def policy_db() -> sqlite3.Connection:
    return build_db(POLICIES_DIR, db_path=":memory:")


# ---------------------------------------------------------------------------
# Pattern detector tests — one positive, one negative per detector
# ---------------------------------------------------------------------------


class TestPatternDetectors:
    def test_aws_access_key_positive(self):
        e = _email(body="Access Key: AKIAIOSFODNN7EXAMPLE — keep secret.")
        assert "aws_access_key" in detect_patterns(e)

    def test_aws_access_key_negative(self):
        e = _email(body="No keys here, just normal copy. AKIA is too short.")
        assert "aws_access_key" not in detect_patterns(e)

    def test_aws_secret_key_positive(self):
        # 40 chars near the word "aws"
        e = _email(
            body="aws secret: wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        )
        assert "aws_secret_key" in detect_patterns(e)

    def test_aws_secret_key_negative_no_context(self):
        # 40-char base64 with no nearby 'aws' or 'secret' is not a hit.
        e = _email(body="checksum: " + "A" * 40 + " for the build artifact")
        assert "aws_secret_key" not in detect_patterns(e)

    def test_generic_api_key_positive(self):
        e = _email(body='api_key="abcdef1234567890ABCDEF1234"')
        assert "generic_api_key" in detect_patterns(e)

    def test_generic_api_key_negative(self):
        e = _email(body="The API was the key to success.")
        assert "generic_api_key" not in detect_patterns(e)

    def test_private_key_block_positive(self):
        e = _email(
            body="-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----"
        )
        assert "private_key_block" in detect_patterns(e)

    def test_private_key_block_negative(self):
        e = _email(body="Please rotate the private key in the vault.")
        assert "private_key_block" not in detect_patterns(e)

    def test_password_in_url_positive(self):
        e = _email(body="DB URL: postgres://admin:hunter2@db.example.com:5432/app")
        assert "password_in_url" in detect_patterns(e)

    def test_password_in_url_negative(self):
        e = _email(body="https://example.com/path?query=value is fine.")
        assert "password_in_url" not in detect_patterns(e)

    def test_credit_card_positive_luhn_valid(self):
        # 4111 1111 1111 1111 — canonical Luhn-valid Visa test number.
        e = _email(body="card on file: 4111 1111 1111 1111 expires 12/29")
        assert "credit_card" in detect_patterns(e)

    def test_credit_card_negative_luhn_invalid(self):
        e = _email(body="invoice number 1234 5678 9012 3456 not a real card")
        assert "credit_card" not in detect_patterns(e)

    def test_ssn_us_positive_with_context(self):
        e = _email(body="SSN on file: 123-45-6789")
        assert "ssn_us" in detect_patterns(e)

    def test_ssn_us_negative_without_context(self):
        # Three-two-four digit pattern but no SSN context word.
        e = _email(body="ticket #123-45-6789 was closed")
        assert "ssn_us" not in detect_patterns(e)

    def test_confidential_marker_positive(self):
        e = _email(subject="Confidential — do not distribute", body="...")
        assert "confidential_marker" in detect_patterns(e)

    def test_confidential_marker_negative(self):
        e = _email(body="just a normal email")
        assert "confidential_marker" not in detect_patterns(e)

    def test_email_list_in_attachment_positive(self):
        att = Attachment(
            filename="customer_emails_export.csv",
            mime_type="text/csv",
            size_bytes=4096,
            attachment_id="a1",
        )
        e = _email(body="see attached", attachments=[att])
        assert "email_list_in_attachment" in detect_patterns(e)

    def test_email_list_in_attachment_negative_wrong_extension(self):
        att = Attachment(
            filename="customers.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            attachment_id="a2",
        )
        e = _email(attachments=[att])
        assert "email_list_in_attachment" not in detect_patterns(e)

    def test_email_list_in_attachment_negative_wrong_name(self):
        att = Attachment(
            filename="quarterly_report.csv",
            mime_type="text/csv",
            size_bytes=1024,
            attachment_id="a3",
        )
        e = _email(attachments=[att])
        assert "email_list_in_attachment" not in detect_patterns(e)


# ---------------------------------------------------------------------------
# Database build sanity
# ---------------------------------------------------------------------------


class TestPolicyDb:
    def test_build_loads_three_policies(self, policy_db):
        rows = policy_db.execute(
            "SELECT policy_id, category, applies_to, severity FROM policies"
        ).fetchall()
        ids = {r["policy_id"] for r in rows}
        assert ids == {"POL-001", "POL-002", "POL-003"}

    def test_pol_003_has_aws_pattern(self, policy_db):
        row = policy_db.execute(
            "SELECT 1 FROM policy_patterns "
            "WHERE policy_id = ? AND pattern_name = ?",
            ("POL-003", "aws_access_key"),
        ).fetchone()
        assert row is not None

    def test_pol_001_has_pii_keywords(self, policy_db):
        rows = policy_db.execute(
            "SELECT keyword FROM policy_keywords WHERE policy_id = ?",
            ("POL-001",),
        ).fetchall()
        keywords = {r["keyword"] for r in rows}
        assert "customer" in keywords
        assert "ssn" in keywords or "credit card" in keywords


# ---------------------------------------------------------------------------
# Fallback retrieval tests
# ---------------------------------------------------------------------------


class TestFallbackRetrieve:
    def test_aws_key_routes_to_pol_003(self, policy_db):
        e = _email(
            subject="prod settings",
            body="here are the prod settings:\nAccess Key: AKIAIOSFODNN7EXAMPLE",
            recipients=["bob@company.com"],
        )
        matches = fallback_retrieve(e, policy_db, rag_results=[])
        ids = {m.policy_id for m in matches}
        assert "POL-003" in ids
        for m in matches:
            assert m.source == "sql_fallback"
            assert m.similarity_score is None

    def test_dedup_against_rag_results(self, policy_db):
        e = _email(
            body="AWS key AKIAIOSFODNN7EXAMPLE",
            recipients=["bob@company.com"],
        )
        # Pretend RAG already returned POL-003.
        rag = [
            PolicyMatch(
                policy_id="POL-003",
                policy_title="Credentials in Email",
                similarity_score=0.65,
                excerpt="...",
                source="rag",
            )
        ]
        matches = fallback_retrieve(e, policy_db, rag_results=rag)
        assert all(m.policy_id != "POL-003" for m in matches)

    def test_external_recipient_filters_internal_only_policies(self, policy_db):
        # No matched policy should have applies_to='internal_only' when
        # there's an external recipient. (POL-* don't have internal_only,
        # but the filter must still respect the constraint.)
        e = _email(
            subject="Confidential pricing",
            body="confidential pricing deck attached",
            recipients=["partner@external.com"],
        )
        matches = fallback_retrieve(e, policy_db, rag_results=[])
        ids = {m.policy_id for m in matches}
        # POL-002 (confidentiality, applies_to=external_recipients) should
        # come through via the confidential_marker pattern + keyword hits.
        assert "POL-002" in ids


# ---------------------------------------------------------------------------
# Merge / dedupe
# ---------------------------------------------------------------------------


class TestMergeAndDedupe:
    def test_rag_wins_when_both_have_same_id(self):
        rag = [
            PolicyMatch(
                policy_id="POL-003",
                policy_title="Credentials in Email",
                similarity_score=0.7,
                excerpt="rag-excerpt",
                source="rag",
            )
        ]
        fb = [
            PolicyMatch(
                policy_id="POL-003",
                policy_title="Credentials in Email",
                similarity_score=None,
                excerpt="full-body-text",
                source="sql_fallback",
            )
        ]
        out = merge_and_dedupe(rag, fb)
        assert len(out) == 1
        # First-occurrence wins; RAG was passed in first.
        assert out[0].source == "rag"
        assert out[0].excerpt == "rag-excerpt"

    def test_distinct_ids_kept(self):
        rag = [
            PolicyMatch(
                policy_id="POL-001",
                policy_title="t",
                similarity_score=0.9,
                excerpt="...",
                source="rag",
            )
        ]
        fb = [
            PolicyMatch(
                policy_id="POL-003",
                policy_title="t",
                similarity_score=None,
                excerpt="...",
                source="sql_fallback",
            )
        ]
        out = merge_and_dedupe(rag, fb)
        assert {m.policy_id for m in out} == {"POL-001", "POL-003"}


# ---------------------------------------------------------------------------
# Threshold gating — exercises ClassifierExecutor.classify directly with
# a stub index so we control the RAG scores.
# ---------------------------------------------------------------------------


pytest.importorskip("a2a")
pytest.importorskip("google.generativeai")


class _FlatScoreIndex:
    """Returns 5 results with scores exactly equal to ``score`` (zero spread)."""

    def __init__(self, score: float) -> None:
        self.score = score

    def retrieve(self, query: str):
        from agent2_classifier.policy_index import RetrievedPolicy

        return [
            RetrievedPolicy(
                policy_id=f"NOISE-{i}",
                policy_title=f"Noise {i}",
                similarity_score=self.score,
                excerpt="irrelevant",
            )
            for i in range(5)
        ]


def _build_executor(monkeypatch, index, policy_db, *, captured_prompts: list[str]):
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    import google.generativeai as genai

    canned = (
        '{"classification": "no_violation", "confidence": 0.5, '
        '"matched_policy_ids": [], "reasoning": "stub", '
        '"suggested_severity": null}'
    )

    class _FakeModel:
        def __init__(self, *_a, **_k):
            pass

        def generate_content(self, prompt: str):
            captured_prompts.append(prompt)

            class _R:
                text = canned

            return _R()

    monkeypatch.setattr(genai, "configure", lambda *_a, **_k: None)
    monkeypatch.setattr(genai, "GenerativeModel", _FakeModel)

    from agent2_classifier.executor import ClassifierExecutor

    return ClassifierExecutor(index, policy_db=policy_db)


def test_high_threshold_forces_fallback(monkeypatch, policy_db):
    """RAG_MIN_TOP_SCORE=0.99 with strong RAG scores still triggers fallback."""

    monkeypatch.setenv("RAG_MIN_TOP_SCORE", "0.99")
    monkeypatch.setenv("RAG_MIN_SPREAD", "0.0")

    captured: list[str] = []
    index = _FlatScoreIndex(score=0.9)
    executor = _build_executor(monkeypatch, index, policy_db, captured_prompts=captured)

    e = _email(
        subject="discount roadmap",
        body="please review the pricing discount on the next product roadmap",
        recipients=["partner@external.com"],
    )
    executor.classify(e)
    assert captured, "executor never called LLM"
    # Fallback should fire (top_score 0.9 < 0.99) and surface POL-002 via
    # keyword matching (pricing/discount/roadmap).
    retrieved_block = captured[0].split("RETRIEVED POLICIES", 1)[1]
    assert "source=sql_fallback" in retrieved_block


def test_low_threshold_no_patterns_skips_fallback(monkeypatch, policy_db):
    """RAG_MIN_TOP_SCORE=0.0 with strong scores and no patterns: no fallback."""

    monkeypatch.setenv("RAG_MIN_TOP_SCORE", "0.0")
    # spread=0 satisfies "spread < RAG_MIN_SPREAD" only when MIN_SPREAD > 0,
    # so set MIN_SPREAD=0.0 too.
    monkeypatch.setenv("RAG_MIN_SPREAD", "0.0")

    captured: list[str] = []
    index = _FlatScoreIndex(score=0.9)
    executor = _build_executor(monkeypatch, index, policy_db, captured_prompts=captured)

    e = _email(
        subject="lunch",
        body="want to grab lunch tomorrow",
        recipients=["bob@company.com"],
    )
    executor.classify(e)
    assert captured
    # The system prompt itself mentions ``source=sql_fallback`` in the
    # rules block. Check the RETRIEVED POLICIES section specifically.
    retrieved_block = captured[0].split("RETRIEVED POLICIES", 1)[1]
    assert "source=sql_fallback" not in retrieved_block


def test_pattern_hit_always_triggers_fallback(monkeypatch, policy_db):
    """An AWS key in the body forces fallback even with a generous threshold."""

    monkeypatch.setenv("RAG_MIN_TOP_SCORE", "0.0")
    monkeypatch.setenv("RAG_MIN_SPREAD", "0.0")

    captured: list[str] = []
    index = _FlatScoreIndex(score=0.95)
    executor = _build_executor(monkeypatch, index, policy_db, captured_prompts=captured)

    e = _email(
        subject="prod settings",
        body="Access Key: AKIAIOSFODNN7EXAMPLE",
        recipients=["bob@company.com"],
    )
    executor.classify(e)
    assert captured
    prompt = captured[0]
    assert "POL-003" in prompt
    assert "aws_access_key" in prompt
    assert "sql_fallback" in prompt
