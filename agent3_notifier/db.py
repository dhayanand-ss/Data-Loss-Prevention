"""Postgres persistence for notification drafts."""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    String,
    Text,
    create_engine,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class NotificationDraftRow(Base):
    __tablename__ = "notification_drafts"

    draft_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    gmail_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    employee_email: Mapped[str] = mapped_column(Text, nullable=False)
    manager_email: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    verdict_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending_review")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[Optional[str]] = mapped_column(Text)
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text)


_engine = None


def get_engine():
    global _engine
    if _engine is None:
        url = os.environ.get(
            "DATABASE_URL", "postgresql+psycopg://postgres:postgres@db:5432/notifier"
        )
        # Allow plain postgres:// urls
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        _engine = create_engine(url, future=True, pool_pre_ping=True)
    return _engine


def init_db() -> None:
    Base.metadata.create_all(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    sess = Session(get_engine(), future=True, expire_on_commit=False)
    try:
        yield sess
        sess.commit()
    except Exception:
        sess.rollback()
        raise
    finally:
        sess.close()


def insert_draft(
    *,
    gmail_message_id: str,
    employee_email: str,
    manager_email: str,
    subject: str,
    body: str,
    verdict_dict: dict[str, Any],
) -> str:
    draft_id = uuid.uuid4()
    with session_scope() as sess:
        sess.add(
            NotificationDraftRow(
                draft_id=draft_id,
                gmail_message_id=gmail_message_id,
                employee_email=employee_email,
                manager_email=manager_email,
                subject=subject,
                body=body,
                verdict_json=verdict_dict,
                status="pending_review",
                created_at=datetime.now(timezone.utc),
            )
        )
    return str(draft_id)


def get_draft(draft_id: str) -> Optional[NotificationDraftRow]:
    try:
        as_uuid = uuid.UUID(draft_id)
    except (ValueError, AttributeError):
        return None
    with session_scope() as sess:
        row = sess.execute(
            select(NotificationDraftRow).where(NotificationDraftRow.draft_id == as_uuid)
        ).scalar_one_or_none()
        return row


def list_drafts(*, limit: int = 100) -> list[NotificationDraftRow]:
    """Return drafts most-recent-first across all statuses, capped at ``limit``."""

    with session_scope() as sess:
        rows = (
            sess.execute(
                select(NotificationDraftRow)
                .order_by(NotificationDraftRow.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return list(rows)


def update_draft_status(
    draft_id: str,
    *,
    status: str,
    reviewed_by: Optional[str] = None,
    rejection_reason: Optional[str] = None,
    new_body: Optional[str] = None,
) -> None:
    with session_scope() as sess:
        values: dict[str, Any] = {
            "status": status,
            "reviewed_at": datetime.now(timezone.utc),
        }
        if reviewed_by is not None:
            values["reviewed_by"] = reviewed_by
        if rejection_reason is not None:
            values["rejection_reason"] = rejection_reason
        if new_body is not None:
            values["body"] = new_body
        sess.execute(
            update(NotificationDraftRow)
            .where(NotificationDraftRow.draft_id == uuid.UUID(draft_id))
            .values(**values)
        )
