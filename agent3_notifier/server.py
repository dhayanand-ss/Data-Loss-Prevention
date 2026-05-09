"""A2A server entrypoint for the notifier (port 8003)."""

from __future__ import annotations

import logging
import os

import uvicorn
from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill

from agent3_notifier.executor import NotifierExecutor


logging.basicConfig(level=logging.INFO)


def build_agent_card(public_url: str) -> AgentCard:
    skill = AgentSkill(
        id="draft_and_route_notice",
        name="draft_and_route_notice",
        description=(
            "Drafts an employee notification, persists it as a NotificationDraft "
            "in pending_review status, and notifies the manager out-of-band. "
            "Returns immediately with a draft_id."
        ),
        tags=["dlp", "notification", "review"],
        examples=[
            "Input: ViolationVerdict JSON → Output: {draft_id, status: pending_review}"
        ],
        inputModes=["application/json"],
        outputModes=["application/json"],
    )
    return AgentCard(
        name="Notifier Agent",
        description="Drafts violation notices and routes them through manager review.",
        url=public_url,
        version="0.1.0",
        defaultInputModes=["application/json"],
        defaultOutputModes=["application/json"],
        capabilities=AgentCapabilities(streaming=True, pushNotifications=False),
        skills=[skill],
    )


def build_app(public_url: str | None = None) -> A2AStarletteApplication:
    public_url = public_url or os.environ.get("AGENT3_PUBLIC_URL", "http://localhost:8003")
    handler = DefaultRequestHandler(
        agent_executor=NotifierExecutor(),
        task_store=InMemoryTaskStore(),
    )
    return A2AStarletteApplication(agent_card=build_agent_card(public_url), http_handler=handler)


def main() -> None:
    port = int(os.environ.get("PORT", "8003"))
    app = build_app().build()
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
