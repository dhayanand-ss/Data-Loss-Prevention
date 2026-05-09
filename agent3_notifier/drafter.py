"""LLM-driven employee notification drafter.

Tone constraint: factual, firm, NON-accusatory. The notification is a
heads-up that a policy concern was flagged — not a verdict of misconduct.

Example output (used in tests):
    Subject: Notice regarding your recent email to partner@external.com

    Hi Alice,

    A recent email you sent on 2025-04-12 (subject: "Q3 pricing deck")
    was flagged by our DLP system because it appears to share a document
    marked "Confidential" with a recipient outside the company domain.
    The relevant policy is "External Sharing Policy".

    No action has been taken yet. Your manager will follow up with you
    directly. If you believe this was flagged in error, please reply to
    this thread.

    — Information Security
"""

from __future__ import annotations

import logging
import os

import google.generativeai as genai

from shared.schemas import ViolationVerdict


log = logging.getLogger(__name__)


DRAFTER_PROMPT = """You write a notification email to an employee whose
outgoing email was flagged by a DLP system. Tone rules:
- Firm, factual, NON-accusatory. Do not accuse the employee of misconduct.
- State only what was observed and which policy was matched.
- Make clear no action has been taken yet, and the manager will follow up.
- Invite the employee to reply if this was flagged in error.
- 4-7 sentences. Plain text. No markdown.

Output strict JSON:
{{
  "subject": "...",
  "body": "..."
}}

Verdict context:
- Original message ID: {gmail_message_id}
- Email subject: {subject}
- Sender: {sender}
- Recipients: {recipients}
- Reasoning: {reasoning}
- Matched policies: {policy_titles}
- Severity: {severity}
"""


class Drafter:
    def __init__(self, model_name: str = "models/gemini-2.5-flash") -> None:
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            genai.configure(api_key=api_key)
        self._model = genai.GenerativeModel(model_name)

    def draft(self, verdict: ViolationVerdict) -> tuple[str, str]:
        parsed = verdict.parsed_email_ref
        prompt = DRAFTER_PROMPT.format(
            gmail_message_id=verdict.gmail_message_id,
            subject=parsed.subject,
            sender=parsed.sender,
            recipients=", ".join(parsed.recipients) or "(none)",
            reasoning=verdict.reasoning,
            policy_titles=", ".join(p.policy_title for p in verdict.matched_policies) or "(none)",
            severity=verdict.suggested_severity or "n/a",
        )

        response = self._model.generate_content(prompt)
        text = getattr(response, "text", None) or ""

        # Tolerate fenced JSON
        text = text.strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()

        import json

        try:
            payload = json.loads(text)
            subject = str(payload.get("subject", "")).strip()
            body = str(payload.get("body", "")).strip()
            if subject and body:
                return subject, body
        except json.JSONDecodeError:
            log.warning("drafter_non_json_fallback", extra={"raw_len": len(text)})

        # Fallback: deterministic, safe template if the LLM mis-formats.
        subject = f"Notice regarding your recent email (msg {verdict.gmail_message_id[:8]})"
        body = (
            f"Hi,\n\nAn outgoing email you sent (subject: \"{parsed.subject}\") was flagged "
            f"by our DLP system. Reason: {verdict.reasoning}\n\nNo action has been taken yet. "
            f"Your manager will follow up shortly. If you believe this was flagged in error, "
            f"please reply.\n\n— Information Security"
        )
        return subject, body
