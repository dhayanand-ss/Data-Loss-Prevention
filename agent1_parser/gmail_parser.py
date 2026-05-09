"""Gmail message fetch + MIME walk.

Returns a fully-populated ``ParsedEmail`` given a Gmail message ID.
Attachment bytes are *not* fetched here — only metadata is recorded so
that downstream consumers can pull blobs on demand.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from datetime import datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any, Iterable

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from shared.schemas import Attachment, ParsedEmail


log = logging.getLogger(__name__)

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def _load_credentials(path: str) -> Credentials:
    creds = Credentials.from_authorized_user_file(path, GMAIL_SCOPES)
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return creds


def build_gmail_service(credentials_path: str | None = None):
    path = credentials_path or os.environ["GMAIL_CREDENTIALS_PATH"]
    creds = _load_credentials(path)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _decode_base64url(data: str) -> bytes:
    if not data:
        return b""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _walk_parts(payload: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Yield every node in the MIME tree depth-first."""

    yield payload
    for child in payload.get("parts", []) or []:
        yield from _walk_parts(child)


def _addresses(value: str | None) -> list[str]:
    if not value:
        return []
    return [addr for _, addr in getaddresses([value]) if addr]


def _header(headers: list[dict[str, str]], name: str) -> str | None:
    target = name.lower()
    for h in headers:
        if h.get("name", "").lower() == target:
            return h.get("value")
    return None


def parse_gmail_message(service, gmail_message_id: str) -> ParsedEmail:
    """Fetch a message by ID and return a ``ParsedEmail``.

    Parameters
    ----------
    service:
        A built Gmail API client (``googleapiclient.discovery.Resource``).
    gmail_message_id:
        The Gmail-assigned message ID (NOT the RFC822 ``Message-Id`` header).
    """

    try:
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=gmail_message_id, format="full")
            .execute()
        )
    except HttpError as exc:
        raise RuntimeError(f"Gmail get failed for {gmail_message_id}: {exc}") from exc

    payload = msg.get("payload", {}) or {}
    headers_raw = payload.get("headers", []) or []
    headers = {h["name"]: h["value"] for h in headers_raw if "name" in h and "value" in h}

    body_plain = ""
    body_html = ""
    attachments: list[Attachment] = []

    for part in _walk_parts(payload):
        mime = part.get("mimeType", "") or ""
        filename = part.get("filename") or ""
        body = part.get("body", {}) or {}

        if filename:
            size = int(body.get("size") or 0)
            attach_id = body.get("attachmentId")
            if attach_id:
                attachments.append(
                    Attachment(
                        filename=filename,
                        mime_type=mime,
                        size_bytes=size,
                        sha256=None,
                        gmail_attachment_id=attach_id,
                    )
                )
            continue

        if mime == "text/plain" and not body_plain:
            body_plain = _decode_base64url(body.get("data", "") or "").decode(
                "utf-8", errors="replace"
            )
        elif mime == "text/html" and not body_html:
            body_html = _decode_base64url(body.get("data", "") or "").decode(
                "utf-8", errors="replace"
            )

    if body_plain:
        body_hash = hashlib.sha256(body_plain.encode("utf-8")).hexdigest()
        log.info("parsed_email", extra={"gmail_message_id": gmail_message_id, "body_sha256": body_hash})

    sent_at: datetime | None = None
    date_hdr = _header(headers_raw, "Date")
    if date_hdr:
        try:
            sent_at = parsedate_to_datetime(date_hdr)
            if sent_at and sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            sent_at = None

    return ParsedEmail(
        gmail_message_id=gmail_message_id,
        thread_id=msg.get("threadId", ""),
        sender=(_addresses(_header(headers_raw, "From")) or [""])[0],
        recipients=_addresses(_header(headers_raw, "To")),
        cc=_addresses(_header(headers_raw, "Cc")),
        bcc=_addresses(_header(headers_raw, "Bcc")),
        subject=_header(headers_raw, "Subject") or "",
        body_plain=body_plain,
        body_html=body_html,
        attachments=attachments,
        sent_at=sent_at,
        headers=headers,
    )
