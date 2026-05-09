"""Renew the Gmail Pub/Sub watch.

Gmail's ``users.watch`` expires after 7 days. Run this script daily via
cron / systemd timer / Cloud Scheduler. Idempotent — safe to re-run.

Usage:
    python -m orchestrator.renew_watch
Env:
    GMAIL_PUBSUB_TOPIC = projects/<project>/topics/<topic>
    GMAIL_CREDENTIALS_PATH = /secrets/gmail.json
"""

from __future__ import annotations

import logging
import os
import sys

from orchestrator.gmail_client import build_gmail_service


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("renew_watch")

    topic = os.environ.get("GMAIL_PUBSUB_TOPIC")
    if not topic:
        log.error("GMAIL_PUBSUB_TOPIC is not set")
        return 1

    service = build_gmail_service()
    body = {
        "topicName": topic,
        "labelIds": ["SENT"],
        "labelFilterAction": "include",
    }
    resp = service.users().watch(userId="me", body=body).execute()
    log.info(
        "watch_renewed",
        extra={"history_id": resp.get("historyId"), "expiration_ms": resp.get("expiration")},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
