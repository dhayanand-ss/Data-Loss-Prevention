"""Shared Pydantic v2 schemas exchanged between A2A agents.

These types form the data contract between the orchestrator, parser,
classifier, and notifier. Every agent revalidates the payload it receives.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


Classification = Literal["violation", "no_violation", "uncertain"]
Severity = Literal["low", "medium", "high"]
DraftStatus = Literal["pending_review", "approved", "rejected", "sent"]


class Attachment(BaseModel):
    """Metadata-only description of a Gmail attachment.

    Blob bytes are never put on the wire — fetch by ``gmail_attachment_id``
    when needed.
    """

    model_config = ConfigDict(extra="forbid")

    filename: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    sha256: Optional[str] = None
    attachment_id: str


class ParsedEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gmail_message_id: str
    thread_id: str
    sender: str
    recipients: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    subject: str = ""
    body_plain: str = ""
    body_html: str = ""
    attachments: list[Attachment] = Field(default_factory=list)
    sent_at: Optional[datetime] = None
    headers: dict[str, str] = Field(default_factory=dict)


class PolicyMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str
    policy_title: str
    similarity_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    excerpt: str
    source: Literal["rag", "sql_fallback"] = "rag"


class ViolationVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gmail_message_id: str
    classification: Classification
    confidence: float = Field(ge=0.0, le=1.0)
    matched_policies: list[PolicyMatch] = Field(default_factory=list)
    reasoning: str
    suggested_severity: Optional[Severity] = None
    parsed_email_ref: ParsedEmail

    @field_validator("matched_policies")
    @classmethod
    def _require_match_for_violation(cls, v, info):  # type: ignore[no-untyped-def]
        # Permissive — we don't reject empty matches, but downstream agents
        # may treat a "violation" with zero matches as suspicious.
        return v


class NotificationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str
    employee_email: EmailStr
    manager_email: EmailStr
    subject: str
    body: str
    verdict: ViolationVerdict
    created_at: datetime
    status: DraftStatus = "pending_review"


class DraftAck(BaseModel):
    """Response from Agent 3 once a draft is persisted and queued for review."""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    status: str = "pending_review"
    outbox_path: Optional[str] = None
