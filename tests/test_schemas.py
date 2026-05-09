"""Roundtrip every shared schema through model_dump/model_validate."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from shared.schemas import (
    Attachment,
    DraftAck,
    NotificationDraft,
    ParsedEmail,
    PolicyMatch,
    ViolationVerdict,
)


def _roundtrip(model_cls, instance):
    dumped = instance.model_dump(mode="json")
    rebuilt = model_cls.model_validate(dumped)
    assert rebuilt == instance


def test_attachment_roundtrip(sample_attachment):
    _roundtrip(Attachment, sample_attachment)


def test_parsed_email_roundtrip(sample_parsed_email):
    _roundtrip(ParsedEmail, sample_parsed_email)


def test_violation_verdict_roundtrip(sample_violation_verdict):
    _roundtrip(ViolationVerdict, sample_violation_verdict)


def test_notification_draft_roundtrip(sample_notification_draft):
    _roundtrip(NotificationDraft, sample_notification_draft)


def test_policy_match_score_bounds():
    with pytest.raises(ValidationError):
        PolicyMatch(
            policy_id="x", policy_title="X", similarity_score=1.5, excerpt="..."
        )


def test_violation_verdict_classification_enum(sample_parsed_email):
    with pytest.raises(ValidationError):
        ViolationVerdict(
            gmail_message_id="m",
            classification="not-a-real-class",  # type: ignore[arg-type]
            confidence=0.5,
            matched_policies=[],
            reasoning="",
            suggested_severity=None,
            parsed_email_ref=sample_parsed_email,
        )


def test_attachment_rejects_extra_fields():
    with pytest.raises(ValidationError):
        Attachment(
            filename="x.txt",
            mime_type="text/plain",
            size_bytes=1,
            sha256=None,
            gmail_attachment_id="x",
            secret_blob_field="bytes",  # type: ignore[call-arg]
        )


def test_draft_ack_default_status():
    ack = DraftAck(draft_id="abc")
    assert ack.status == "pending_review"
