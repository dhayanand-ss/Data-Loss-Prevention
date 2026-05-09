"""A2A executor for the notifier agent.

Persists the draft, kicks off an out-of-band manager email, and completes
the task immediately. The actual employee email is sent by the review UI
when the manager approves.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import json
import yaml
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
from shared.schemas import DraftAck, ViolationVerdict
from agent3_notifier.db import init_db, insert_draft
from agent3_notifier.drafter import Drafter


log = logging.getLogger(__name__)


class NotifierExecutor(AgentExecutor):
    def __init__(
        self,
        drafter: Drafter | None = None,
        *,
        manager_map_path: str | None = None,
        manager_notify_fn=None,
    ) -> None:
        self._drafter = drafter or Drafter()
        self._manager_map_path = manager_map_path or os.environ.get(
            "MANAGER_MAP_PATH", "/app/agent3_notifier/manager_map.yaml"
        )
        self._notify_manager = manager_notify_fn or default_manager_notifier
        self._review_base = os.environ.get("REVIEW_BASE_URL", "https://review.local")
        init_db()

    def _resolve_manager(self, employee_email: str) -> str:
        path = Path(self._manager_map_path)
        if not path.exists():
            log.warning("manager_map_missing", extra={"path": str(path)})
            return os.environ.get("DEFAULT_MANAGER_EMAIL", "security@company.com")
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        mapping = data.get("employee_to_manager", {}) or {}
        return mapping.get(employee_email) or data.get("default_manager", "security@company.com")

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task: Task = context.current_task or new_task(context.message)
        await event_queue.enqueue_event(task)
        await self._update_status(event_queue, task, TaskState.working)

        try:
            data = first_data_part(context.message)
            verdict = ViolationVerdict.model_validate(data)

            subject, body = self._drafter.draft(verdict)
            employee_email = verdict.parsed_email_ref.sender
            manager_email = self._resolve_manager(employee_email)

            draft_id = insert_draft(
                gmail_message_id=verdict.gmail_message_id,
                employee_email=employee_email,
                manager_email=manager_email,
                subject=subject,
                body=body,
                verdict_dict=verdict.model_dump(mode="json"),
            )

            review_url = f"{self._review_base}/drafts/{draft_id}"
            self._notify_manager(manager_email, draft_id, review_url, verdict)

            outbox_dir = Path(os.environ.get("OUTBOX_DIR", "agent3_notifier/outbox"))
            outbox_dir.mkdir(parents=True, exist_ok=True)

            auto_approve = os.environ.get("AUTO_APPROVE", "true").lower() == "true"
            status_str = "approved" if auto_approve else "pending"
            outbox_path = outbox_dir / f"{draft_id}_{status_str}.json"
            
            draft_payload = {
                "draft_id": draft_id,
                "status": "approved" if auto_approve else "pending_review",
                "employee_email": employee_email,
                "manager_email": manager_email,
                "subject": subject,
                "body": body,
                "verdict": verdict.model_dump(mode="json"),
            }
            with open(outbox_path, "w", encoding="utf-8") as f:
                json.dump(draft_payload, f, indent=2)
                
            print(f"Draft saved to {outbox_path.absolute()}")

            ack = DraftAck(
                draft_id=draft_id, 
                status="approved" if auto_approve else "pending_review",
                outbox_path=str(outbox_path)
            )
            response = Message(
                messageId=task.id + ":resp",
                role=Role.agent,
                parts=[Part(root=DataPart(data=ack.model_dump(mode="json")))],
                taskId=task.id,
            )
            await event_queue.enqueue_event(response)
        except Exception as exc:  # noqa: BLE001
            log.exception("notifier_failed")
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


def default_manager_notifier(
    manager_email: str, draft_id: str, review_url: str, verdict: ViolationVerdict
) -> None:
    """Notify the manager that a draft is awaiting review.

    In a real deployment this should call Gmail's ``users.messages.send``
    using a Workspace service account or a separate notifier mailbox.
    For the scaffold we log a structured event — the docker-compose env
    can wire up a real SMTP/Gmail sender by overriding this function in
    the executor's constructor.
    """

    log.info(
        "manager_review_request",
        extra={
            "manager_email": manager_email,
            "draft_id": draft_id,
            "review_url": review_url,
            "gmail_message_id": verdict.gmail_message_id,
            "classification": verdict.classification,
            "severity": verdict.suggested_severity,
        },
    )
