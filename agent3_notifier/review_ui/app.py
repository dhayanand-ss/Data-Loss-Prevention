"""Flask review UI for manager approval of pending drafts.

Runs in the same container as the A2A notifier server. Port 8004.
"""

from __future__ import annotations

import base64
import logging
import os
from email.mime.text import MIMEText
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, url_for
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from agent3_notifier.db import get_draft, init_db, list_drafts, update_draft_status


log = logging.getLogger(__name__)


GMAIL_SEND_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


def _build_gmail_send_service():
    """Build a Gmail client authorized for ``gmail.send``.

    Falls back to the readonly credentials file if a dedicated send-creds
    file is not configured. In production these should differ — readonly
    creds for the parser, send creds for the notifier mailbox.
    """

    path = os.environ.get("GMAIL_SEND_CREDENTIALS_PATH") or os.environ["GMAIL_CREDENTIALS_PATH"]
    creds = Credentials.from_authorized_user_file(path, GMAIL_SEND_SCOPES)
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _send_email(service, to_addr: str, subject: str, body: str) -> None:
    msg = MIMEText(body, "plain", "utf-8")
    msg["To"] = to_addr
    msg["Subject"] = subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    try:
        service.users().messages().send(userId="me", body={"raw": raw}).execute()
    except HttpError as exc:
        raise RuntimeError(f"Gmail send failed: {exc}") from exc


def create_app(send_email_fn=None) -> Flask:
    template_dir = Path(__file__).parent / "templates"
    app = Flask(__name__, template_folder=str(template_dir))
    init_db()

    sender = send_email_fn or _real_send

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def index():
        return redirect(url_for("list_view"))

    @app.get("/drafts")
    def list_view():
        rows = list_drafts(limit=200)
        # Group for the template: pending first, then everything else.
        pending = [r for r in rows if r.status == "pending_review"]
        other = [r for r in rows if r.status != "pending_review"]
        return render_template("list.html", pending=pending, other=other)

    @app.errorhandler(404)
    def not_found(_err):
        return (
            render_template(
                "not_found.html",
                requested_path=request.path,
            ),
            404,
        )

    @app.get("/drafts/<draft_id>")
    def show_draft(draft_id: str):
        row = get_draft(draft_id)
        if row is None:
            abort(404)
        verdict = row.verdict_json or {}
        matched = verdict.get("matched_policies", [])
        parsed_email = verdict.get("parsed_email_ref", {})
        return render_template(
            "review.html",
            draft_id=draft_id,
            row=row,
            matched=matched,
            parsed_email=parsed_email,
            reasoning=verdict.get("reasoning", ""),
            severity=verdict.get("suggested_severity"),
        )

    @app.post("/drafts/<draft_id>/approve")
    def approve(draft_id: str):
        row = get_draft(draft_id)
        if row is None:
            abort(404)
        if row.status != "pending_review":
            abort(409, description=f"Draft already {row.status}")

        new_body = request.form.get("body") or row.body
        new_subject = request.form.get("subject") or row.subject
        reviewer = request.form.get("reviewer") or row.manager_email

        update_draft_status(
            draft_id,
            status="approved",
            reviewed_by=reviewer,
            new_body=new_body,
        )

        try:
            sender(row.employee_email, new_subject, new_body)
        except Exception as exc:  # noqa: BLE001
            log.exception("send_failed")
            update_draft_status(draft_id, status="approved", rejection_reason=f"send_error: {exc}")
            return {"draft_id": draft_id, "status": "approved", "send_error": str(exc)}, 502

        update_draft_status(draft_id, status="sent", reviewed_by=reviewer)
        return redirect(url_for("show_draft", draft_id=draft_id))

    @app.post("/drafts/<draft_id>/reject")
    def reject(draft_id: str):
        row = get_draft(draft_id)
        if row is None:
            abort(404)
        if row.status != "pending_review":
            abort(409, description=f"Draft already {row.status}")
        reason = request.form.get("reason", "no reason provided")
        reviewer = request.form.get("reviewer") or row.manager_email
        update_draft_status(
            draft_id, status="rejected", reviewed_by=reviewer, rejection_reason=reason
        )
        log.info(
            "draft_rejected",
            extra={"draft_id": draft_id, "reviewed_by": reviewer, "reason": reason},
        )
        return redirect(url_for("show_draft", draft_id=draft_id))

    return app


def _real_send(to_addr: str, subject: str, body: str) -> None:
    service = _build_gmail_send_service()
    _send_email(service, to_addr, subject, body)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    port = int(os.environ.get("REVIEW_UI_PORT", "8004"))
    app = create_app()
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
