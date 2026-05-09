"""Persistent key/value state for the orchestrator (Gmail history cursor)."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

from sqlalchemy import DateTime, Text, create_engine, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


log = logging.getLogger(__name__)


class _Base(DeclarativeBase):
    pass


class _KvRow(_Base):
    __tablename__ = "orchestrator_kv"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class _ProcessedMessageRow(_Base):
    __tablename__ = "orchestrator_processed_messages"

    gmail_message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        url = os.environ.get(
            "DATABASE_URL", "postgresql+psycopg://postgres:postgres@db:5432/notifier"
        )
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        _engine = create_engine(url, future=True, pool_pre_ping=True)
    return _engine


def init_state_db() -> None:
    _Base.metadata.create_all(_get_engine())


@contextmanager
def _session() -> Iterator[Session]:
    s = Session(_get_engine(), future=True, expire_on_commit=False)
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


_LAST_HISTORY_ID_KEY = "gmail_last_history_id"


def get_last_history_id() -> Optional[str]:
    with _session() as s:
        row = s.execute(
            select(_KvRow).where(_KvRow.key == _LAST_HISTORY_ID_KEY)
        ).scalar_one_or_none()
        return row.value if row else None


def set_last_history_id(history_id: str) -> None:
    """Advance the cursor. Never moves backwards (idempotent on duplicate pushes)."""

    with _session() as s:
        row = s.execute(
            select(_KvRow).where(_KvRow.key == _LAST_HISTORY_ID_KEY)
        ).scalar_one_or_none()
        if row is None:
            s.add(_KvRow(key=_LAST_HISTORY_ID_KEY, value=history_id))
            return
        try:
            if int(history_id) <= int(row.value):
                return
        except ValueError:
            pass
        row.value = history_id


def claim_message(gmail_message_id: str) -> bool:
    """Atomically claim a Gmail message for processing.

    Returns True if this caller is the first to see the id (proceed with the
    pipeline). Returns False if it was already claimed (Pub/Sub redelivery or a
    concurrent webhook) — caller should skip.
    """

    with _session() as s:
        stmt = (
            pg_insert(_ProcessedMessageRow)
            .values(
                gmail_message_id=gmail_message_id,
                processed_at=datetime.now(timezone.utc),
            )
            .on_conflict_do_nothing(index_elements=["gmail_message_id"])
        )
        result = s.execute(stmt)
        return (result.rowcount or 0) > 0


def release_message(gmail_message_id: str) -> None:
    """Drop a claim so a failed pipeline can be retried on the next push."""

    with _session() as s:
        s.execute(
            delete(_ProcessedMessageRow).where(
                _ProcessedMessageRow.gmail_message_id == gmail_message_id
            )
        )
