"""Thin Gmail-history wrapper used by the orchestrator's Pub/Sub webhook.

Pub/Sub gives us a ``historyId``; we use ``users.history.list`` to find
SENT-label message IDs added since that point. The orchestrator only
needs IDs and senders — payload extraction is Agent 1's job.
"""

from __future__ import annotations

import logging
import os
from typing import Iterator

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build


log = logging.getLogger(__name__)


GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def build_gmail_service(credentials_path: str | None = None):
    path = credentials_path or os.environ["GMAIL_CREDENTIALS_PATH"]
    creds = Credentials.from_authorized_user_file(path, GMAIL_SCOPES)
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def list_sent_message_ids_since(service, history_id: str) -> Iterator[str]:
    """Yield Gmail message IDs that were *added* with the SENT label since
    ``history_id``. Uses ``historyTypes=messageAdded``.
    """

    page_token: str | None = None
    seen: set[str] = set()
    while True:
        kwargs: dict = dict(
            userId="me",
            startHistoryId=history_id,
            historyTypes=["messageAdded"],
            labelId="SENT",
        )
        if page_token:
            kwargs["pageToken"] = page_token
        try:
            resp = service.users().history().list(**kwargs).execute()
        except Exception as exc:  # noqa: BLE001
            log.exception("history_list_failed", extra={"history_id": history_id})
            return

        for h in resp.get("history", []) or []:
            for added in h.get("messagesAdded", []) or []:
                msg = added.get("message", {})
                mid = msg.get("id")
                if mid and mid not in seen:
                    seen.add(mid)
                    yield mid

        page_token = resp.get("nextPageToken")
        if not page_token:
            return


def get_sender(service, gmail_message_id: str) -> str | None:
    """Cheap header-only fetch to determine the sender for allowlist filtering."""

    try:
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=gmail_message_id,
                format="metadata",
                metadataHeaders=["From"],
            )
            .execute()
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("metadata_fetch_failed", extra={"gmail_message_id": gmail_message_id})
        return None

    payload = msg.get("payload", {}) or {}
    from email.utils import getaddresses

    for h in payload.get("headers", []) or []:
        if h.get("name", "").lower() == "from":
            addrs = getaddresses([h.get("value", "")])
            for _, addr in addrs:
                if addr:
                    return addr
    return None
