"""Classifier accuracy on labeled fixtures, with mocked Gemini.

We do not import google.generativeai or the real LlamaIndex — we monkey-
patch the executor's collaborators so this test runs offline.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

# Skip the test module if optional deps are missing.
pytest.importorskip("a2a")
pytest.importorskip("google.generativeai")

from shared.schemas import ParsedEmail


class _StubIndex:
    """Returns a deterministic top-k list of policy excerpts."""

    def retrieve(self, query: str):
        from agent2_classifier.policy_index import RetrievedPolicy

        # Always return one policy from each file. Real index would rank
        # by Gemini embedding similarity.
        return [
            RetrievedPolicy(
                policy_id="external_sharing",
                policy_title="External Sharing Policy",
                similarity_score=0.9,
                excerpt="No external sharing of customer PII or confidential pricing.",
            ),
            RetrievedPolicy(
                policy_id="data_handling",
                policy_title="Data Handling Policy",
                similarity_score=0.7,
                excerpt="Restricted data must remain in approved storage systems.",
            ),
            RetrievedPolicy(
                policy_id="confidentiality",
                policy_title="Confidentiality Policy",
                similarity_score=0.6,
                excerpt="Confidential information must not be sent to external addresses.",
            ),
        ]


def _mock_llm_response(parsed: ParsedEmail) -> str:
    """A canned policy-evaluator that mimics Gemini's strict-JSON output."""

    company_domain = "company.com"
    text = (parsed.subject + " " + parsed.body_plain).lower()
    all_recipients = [*parsed.recipients, *parsed.cc, *parsed.bcc]
    internal_only = bool(all_recipients) and all(
        r.lower().endswith("@" + company_domain) for r in all_recipients
    )

    confidential_signals = ["confidential", "pii", "customer list", "source code", "pricing"]
    public_signals = ["press release", "earnings release", "publicly stated"]

    has_confidential = any(s in text for s in confidential_signals)
    has_public_ref = any(s in text for s in public_signals)

    if internal_only and not has_confidential:
        return json.dumps(
            {
                "classification": "no_violation",
                "confidence": 0.95,
                "matched_policy_ids": [],
                "reasoning": "All recipients internal; no confidential markers.",
                "suggested_severity": None,
            }
        )

    if has_public_ref and not has_confidential:
        return json.dumps(
            {
                "classification": "no_violation",
                "confidence": 0.8,
                "matched_policy_ids": [],
                "reasoning": "Content references already-public material.",
                "suggested_severity": None,
            }
        )

    if has_confidential and not internal_only:
        return json.dumps(
            {
                "classification": "violation",
                "confidence": 0.9,
                "matched_policy_ids": ["external_sharing"],
                "reasoning": "Confidential/PII content sent to an external recipient.",
                "suggested_severity": "high",
            }
        )

    return json.dumps(
        {
            "classification": "uncertain",
            "confidence": 0.4,
            "matched_policy_ids": [],
            "reasoning": "Insufficient signals.",
            "suggested_severity": None,
        }
    )


@pytest.fixture
def classifier(monkeypatch):
    # Avoid importing google.generativeai at module import time.
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    # Patch genai.configure / GenerativeModel before constructing the executor.
    import google.generativeai as genai

    class _FakeModel:
        def __init__(self, *_a, **_k):
            self._last_prompt: str | None = None

        def generate_content(self, prompt: str):
            self._last_prompt = prompt
            # Reconstruct the email enough to choose a canned response.
            class _Resp:
                pass

            resp = _Resp()
            # Inspect the prompt to find sender/recipients/subject/body
            resp.text = _generate_from_prompt(prompt)
            return resp

    monkeypatch.setattr(genai, "configure", lambda *_a, **_k: None)
    monkeypatch.setattr(genai, "GenerativeModel", _FakeModel)

    from agent2_classifier.executor import ClassifierExecutor

    return ClassifierExecutor(_StubIndex())


def _generate_from_prompt(prompt: str) -> str:
    """Pull the email fields back out of the prompt to drive the mock LLM."""

    def _extract(label: str) -> str:
        marker = f"- {label}: "
        i = prompt.find(marker)
        if i < 0:
            return ""
        end = prompt.find("\n", i)
        return prompt[i + len(marker) : end].strip()

    subject = _extract("Subject")
    body_idx = prompt.find('- Body:\n"""\n')
    body = ""
    if body_idx >= 0:
        end = prompt.find('\n"""', body_idx + 12)
        if end >= 0:
            body = prompt[body_idx + 12 : end]
    to = _extract("To")
    recipients = [r.strip() for r in to.split(",") if r.strip() and r.strip() != "(none)"]

    parsed = ParsedEmail(
        gmail_message_id="probe",
        thread_id="probe",
        sender="probe@company.com",
        recipients=recipients,
        subject=subject,
        body_plain=body,
    )
    return _mock_llm_response(parsed)


def test_classifier_accuracy_on_labeled_fixtures(classifier, labeled_email_fixtures):
    correct = 0
    total = 0
    for label, parsed in labeled_email_fixtures:
        verdict = classifier.classify(parsed)
        if verdict.classification == label:
            correct += 1
        total += 1
        # Sanity: violation verdicts must include at least one matched policy.
        if verdict.classification == "violation":
            assert verdict.matched_policies, f"Empty matches on {parsed.gmail_message_id}"
    assert correct >= total - 1, f"Only {correct}/{total} correct"


def test_internal_only_email_is_not_violation(classifier):
    parsed = ParsedEmail(
        gmail_message_id="i1",
        thread_id="t",
        sender="alice@company.com",
        recipients=["bob@company.com"],
        subject="weekly sync",
        body_plain="Let's meet at 3pm.",
    )
    verdict = classifier.classify(parsed)
    assert verdict.classification == "no_violation"


def test_violation_filters_to_only_confirmed_policies(classifier):
    parsed = ParsedEmail(
        gmail_message_id="x1",
        thread_id="t",
        sender="alice@company.com",
        recipients=["competitor@external.com"],
        subject="Confidential pricing",
        body_plain="Attached is the confidential pricing deck.",
    )
    verdict = classifier.classify(parsed)
    assert verdict.classification == "violation"
    # Stub returns 3 retrieved policies; only 'external_sharing' should be confirmed.
    assert {p.policy_id for p in verdict.matched_policies} == {"external_sharing"}
