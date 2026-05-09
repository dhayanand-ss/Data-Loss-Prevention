"""Shared pytest fixtures."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest

from shared.schemas import (
    Attachment,
    NotificationDraft,
    ParsedEmail,
    PolicyMatch,
    ViolationVerdict,
)


# Make the env predictable for executors that read it at construction time.
os.environ.setdefault("GEMINI_API_KEY", "test-key-not-real")
os.environ.setdefault("COMPANY_DOMAIN", "company.com")


@pytest.fixture
def sample_attachment() -> Attachment:
    return Attachment(
        filename="customers.csv",
        mime_type="text/csv",
        size_bytes=4096,
        sha256="a" * 64,
        attachment_id="ANGjdJ-attach-1",
    )


@pytest.fixture
def sample_parsed_email(sample_attachment) -> ParsedEmail:
    return ParsedEmail(
        gmail_message_id="msg-123",
        thread_id="thr-1",
        sender="alice@company.com",
        recipients=["partner@external.com"],
        cc=[],
        bcc=[],
        subject="Q3 pricing strategy",
        body_plain="Sharing the FY26 pricing deck (Confidential).",
        body_html="",
        attachments=[sample_attachment],
        sent_at=datetime(2025, 4, 12, 14, 30, tzinfo=timezone.utc),
        headers={"From": "alice@company.com"},
    )


@pytest.fixture
def sample_violation_verdict(sample_parsed_email) -> ViolationVerdict:
    return ViolationVerdict(
        gmail_message_id=sample_parsed_email.gmail_message_id,
        classification="violation",
        confidence=0.91,
        matched_policies=[
            PolicyMatch(
                policy_id="external_sharing",
                policy_title="External Sharing Policy",
                similarity_score=0.84,
                excerpt="Pricing strategy documents marked Confidential ...",
            )
        ],
        reasoning="Confidential pricing deck attached and recipient is external.",
        suggested_severity="high",
        parsed_email_ref=sample_parsed_email,
    )


@pytest.fixture
def sample_notification_draft(sample_violation_verdict) -> NotificationDraft:
    return NotificationDraft(
        draft_id="11111111-1111-1111-1111-111111111111",
        employee_email="alice@company.com",
        manager_email="carol@company.com",
        subject="Notice regarding your recent email",
        body="Hi Alice, a recent email was flagged ...",
        verdict=sample_violation_verdict,
        created_at=datetime(2025, 4, 12, 15, 0, tzinfo=timezone.utc),
        status="pending_review",
    )


@pytest.fixture
def labeled_email_fixtures() -> list[tuple[str, ParsedEmail]]:
    """6 fixtures: 3 violations, 3 non-violations."""

    def _email(
        mid: str,
        *,
        sender: str,
        to: list[str],
        subject: str,
        body: str,
    ) -> ParsedEmail:
        return ParsedEmail(
            gmail_message_id=mid,
            thread_id="t-" + mid,
            sender=sender,
            recipients=to,
            subject=subject,
            body_plain=body,
        )

    return [
        ("violation", _email(
            "v1",
            sender="alice@company.com",
            to=["competitor@external.com"],
            subject="FY26 pricing — Confidential",
            body="Attaching the confidential pricing deck.",
        )),
        ("violation", _email(
            "v2",
            sender="bob@company.com",
            to=["partner@external.com"],
            subject="Customer list export",
            body="Here is the customer PII export you asked about.",
        )),
        ("violation", _email(
            "v3",
            sender="alice@company.com",
            to=["alice.personal@gmail.com"],
            subject="Source code backup",
            body="Forwarding the proprietary indexer source to my personal account.",
        )),
        ("no_violation", _email(
            "n1",
            sender="alice@company.com",
            to=["bob@company.com"],
            subject="Lunch?",
            body="Want to grab lunch tomorrow?",
        )),
        ("no_violation", _email(
            "n2",
            sender="bob@company.com",
            to=["press@external.com"],
            subject="Quote from our press release",
            body="As stated in our published Q1 earnings release: revenue grew 12%.",
        )),
        ("no_violation", _email(
            "n3",
            sender="alice@company.com",
            to=["carol@company.com"],
            subject="Strategy doc",
            body="Carol — sharing the strategy doc internally for your review.",
        )),
    ]
