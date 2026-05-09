"""A2A server entrypoint for the parser agent (port 8001)."""

from __future__ import annotations

import logging
import os

import uvicorn
from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill

from agent1_parser.executor import EmailParserExecutor


logging.basicConfig(level=logging.INFO)


def build_agent_card(public_url: str) -> AgentCard:
    skill = AgentSkill(
        id="extract_email_content",
        name="extract_email_content",
        description=(
            "Fetches a Gmail message by ID and returns a structured ParsedEmail "
            "DataPart with sender, recipients, subject, body, and attachment metadata."
        ),
        tags=["gmail", "email", "parser"],
        examples=[
            'Input: {"gmail_message_id": "18f3..."} → Output: ParsedEmail JSON'
        ],
        inputModes=["application/json"],
        outputModes=["application/json"],
    )

    return AgentCard(
        name="Email Parser Agent",
        description="Parses Gmail messages into structured ParsedEmail records.",
        url=public_url,
        version="0.1.0",
        defaultInputModes=["application/json"],
        defaultOutputModes=["application/json"],
        capabilities=AgentCapabilities(streaming=True, pushNotifications=False),
        skills=[skill],
    )


def build_app(public_url: str | None = None) -> A2AStarletteApplication:
    public_url = public_url or os.environ.get("AGENT1_PUBLIC_URL", "http://localhost:8001")
    handler = DefaultRequestHandler(
        agent_executor=EmailParserExecutor(),
        task_store=InMemoryTaskStore(),
    )
    return A2AStarletteApplication(agent_card=build_agent_card(public_url), http_handler=handler)


def main() -> None:
    port = int(os.environ.get("PORT", "8001"))
    app = build_app().build()
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
