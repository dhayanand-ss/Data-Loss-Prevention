"""Regex-based detectors for high-precision identifier patterns.

These run cheaply over the email subject, body, and attachment metadata
and emit the names of patterns that fire. They feed into the SQL
fallback retriever — patterns that match are looked up in
``policy_patterns`` to surface the policies they implicate.

Precision is favored over recall. A false positive here causes an
unrelated policy to enter the LLM prompt; a false negative just falls
back to RAG. So the detectors check context (e.g., the word "aws" near
a 40-char base64 string) rather than firing on shape alone.
"""

from __future__ import annotations

import re
from typing import Callable

from shared.schemas import ParsedEmail


# -- Compiled regexes ---------------------------------------------------------

_AWS_ACCESS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_AWS_SECRET_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9/+=]{40}\b")
_GENERIC_API_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|token)\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{20,}"
)
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |)PRIVATE KEY-----"
)
_PASSWORD_IN_URL_RE = re.compile(r"\b[a-z][a-z0-9+\-.]*://[^\s:/@]+:[^\s@]+@")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_SSN_CONTEXT_RE = re.compile(r"(?i)\b(ssn|social\s+security)\b")
_CONFIDENTIAL_MARKER_RE = re.compile(
    r"(?i)\b(confidential|internal only|restricted|do not distribute)\b"
)
_CC_CANDIDATE_RE = re.compile(r"(?:\d[ -]?){12,18}\d")

_ATTACHMENT_NAME_RE = re.compile(r"(?i)(customer|client|user|contact|email|leads)")
_ATTACHMENT_EXT_RE = re.compile(r"(?i)\.(csv|xlsx)$")


# -- Helpers ------------------------------------------------------------------

def _luhn_valid(number: str) -> bool:
    """Validate a numeric string with the Luhn checksum algorithm."""

    digits = [int(c) for c in number if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for idx, digit in enumerate(reversed(digits)):
        if idx % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _has_proximity(text: str, span: tuple[int, int], needles: tuple[str, ...], radius: int) -> bool:
    """Return True if any needle appears within ``radius`` chars of ``span``."""

    start, end = span
    window = text[max(0, start - radius) : min(len(text), end + radius)].lower()
    return any(needle in window for needle in needles)


# -- Individual detectors -----------------------------------------------------

def _detect_aws_access_key(text: str, _email: ParsedEmail) -> bool:
    return bool(_AWS_ACCESS_KEY_RE.search(text))


def _detect_aws_secret_key(text: str, _email: ParsedEmail) -> bool:
    for m in _AWS_SECRET_CANDIDATE_RE.finditer(text):
        if _has_proximity(text, m.span(), ("aws", "secret"), radius=50):
            return True
    return False


def _detect_generic_api_key(text: str, _email: ParsedEmail) -> bool:
    return bool(_GENERIC_API_KEY_RE.search(text))


def _detect_private_key_block(text: str, _email: ParsedEmail) -> bool:
    return bool(_PRIVATE_KEY_BLOCK_RE.search(text))


def _detect_password_in_url(text: str, _email: ParsedEmail) -> bool:
    return bool(_PASSWORD_IN_URL_RE.search(text))


def _detect_credit_card(text: str, _email: ParsedEmail) -> bool:
    for m in _CC_CANDIDATE_RE.finditer(text):
        if _luhn_valid(m.group()):
            return True
    return False


def _detect_ssn_us(text: str, _email: ParsedEmail) -> bool:
    if not _SSN_RE.search(text):
        return False
    return bool(_SSN_CONTEXT_RE.search(text))


def _detect_confidential_marker(text: str, _email: ParsedEmail) -> bool:
    return bool(_CONFIDENTIAL_MARKER_RE.search(text))


def _detect_email_list_in_attachment(_text: str, email: ParsedEmail) -> bool:
    for att in email.attachments:
        name = att.filename or ""
        if _ATTACHMENT_EXT_RE.search(name) and _ATTACHMENT_NAME_RE.search(name):
            return True
    return False


# -- Public API ---------------------------------------------------------------

DETECTORS: dict[str, Callable[[str, ParsedEmail], bool]] = {
    "aws_access_key": _detect_aws_access_key,
    "aws_secret_key": _detect_aws_secret_key,
    "generic_api_key": _detect_generic_api_key,
    "private_key_block": _detect_private_key_block,
    "password_in_url": _detect_password_in_url,
    "credit_card": _detect_credit_card,
    "ssn_us": _detect_ssn_us,
    "confidential_marker": _detect_confidential_marker,
    "email_list_in_attachment": _detect_email_list_in_attachment,
}


def detect_patterns(parsed_email: ParsedEmail) -> list[str]:
    """Return the list of pattern names that match in this email.

    Scans the subject, plain-text body, and attachment metadata. Returns
    a deterministically ordered list of matched pattern names.
    """

    text = "\n".join([parsed_email.subject or "", parsed_email.body_plain or ""])
    matched: list[str] = []
    for name, detector in DETECTORS.items():
        try:
            if detector(text, parsed_email):
                matched.append(name)
        except Exception:  # noqa: BLE001 - never let a regex bug break classification
            continue
    return matched
