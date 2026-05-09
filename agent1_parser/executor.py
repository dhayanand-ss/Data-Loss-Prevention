"""A2A executor for the email parser agent."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import (
    DataPart,
    Message,
    Part,
    Role,
    Task,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.utils import new_task

from shared.a2a_helpers import first_data_part
from agent1_parser.fixture_loader import load_fixture
from agent1_parser.gmail_parser import build_gmail_service, parse_gmail_message


log = logging.getLogger(__name__)


class EmailParserExecutor(AgentExecutor):
    """Implements ``AgentExecutor.execute`` for the parser skill."""

    def __init__(self, gmail_service: Any | None = None) -> None:
        # Lazily build the Gmail service so unit tests can inject a mock.
        self._service = gmail_service

    def _service_or_build(self):
        if self._service is None:
            self._service = build_gmail_service(os.environ.get("GMAIL_CREDENTIALS_PATH"))
        return self._service

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task: Task = context.current_task or new_task(context.message)
        await event_queue.enqueue_event(task)

        await self._update_status(event_queue, task, TaskState.working)

        try:
            data = first_data_part(context.message)
            gmail_message_id = data.get("gmail_message_id")
            if not gmail_message_id:
                raise ValueError("Missing 'gmail_message_id' in DataPart")

            fixtures_dir = os.environ.get("FIXTURES_DIR")
            if fixtures_dir and (Path(fixtures_dir) / f"{gmail_message_id}.json").exists():
                log.info("loading_fixture", extra={"gmail_message_id": gmail_message_id})
                parsed = load_fixture(gmail_message_id)
            else:
                service = self._service_or_build()
                parsed = parse_gmail_message(service, gmail_message_id)

            response = Message(
                messageId=task.id + ":resp",
                role=Role.agent,
                parts=[Part(root=DataPart(data=parsed.model_dump(mode="json")))],
                taskId=task.id,
            )
            await event_queue.enqueue_event(response)
        except Exception as exc:  # noqa: BLE001 — surface as task failure
            log.exception("parser_failed")
            await self._fail(event_queue, task, str(exc))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task
        if task is None:
            return
        await self._update_status(event_queue, task, TaskState.canceled, final=True)

    async def _update_status(
        self,
        event_queue: EventQueue,
        task: Task,
        state: TaskState,
        *,
        final: bool = False,
        message: str | None = None,
    ) -> None:
        status = TaskStatus(state=state)
        if message:
            status = TaskStatus(
                state=state,
                message=Message(
                    messageId=task.id + f":{state.value}",
                    role=Role.agent,
                    parts=[Part(root=DataPart(data={"message": message}))],
                    taskId=task.id,
                ),
            )
        await event_queue.enqueue_event(
            TaskStatusUpdateEvent(
                taskId=task.id,
                contextId=task.contextId,
                status=status,
                final=final,
            )
        )

    async def _fail(self, event_queue: EventQueue, task: Task, reason: str) -> None:
        await self._update_status(
            event_queue, task, TaskState.failed, final=True, message=reason
        )
