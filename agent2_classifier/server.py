"""A2A server entrypoint for the classifier (port 8002)."""

from __future__ import annotations

import logging
import os

import uvicorn
from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill

from agent2_classifier.executor import ClassifierExecutor
from agent2_classifier.policy_db import build_db
from agent2_classifier.policy_index import PolicyIndex


logging.basicConfig(level=logging.INFO)


def build_agent_card(public_url: str) -> AgentCard:
    skill = AgentSkill(
        id="classify_violation",
        name="classify_violation",
        description=(
            "Given a ParsedEmail, retrieves relevant policy excerpts from a "
            "Gemini-embedded LlamaIndex and returns a ViolationVerdict."
        ),
        tags=["dlp", "policy", "classifier", "rag"],
        examples=["Input: ParsedEmail JSON → Output: ViolationVerdict JSON"],
        inputModes=["application/json"],
        outputModes=["application/json"],
    )
    return AgentCard(
        name="Policy Classifier Agent",
        description="Classifies outgoing emails against a corporate policy corpus.",
        url=public_url,
        version="0.1.0",
        defaultInputModes=["application/json"],
        defaultOutputModes=["application/json"],
        capabilities=AgentCapabilities(streaming=True, pushNotifications=False),
        skills=[skill],
    )


def build_app(public_url: str | None = None) -> A2AStarletteApplication:
    public_url = public_url or os.environ.get("AGENT2_PUBLIC_URL", "http://localhost:8002")
    policies_dir = os.environ.get("POLICIES_DIR", "/app/agent2_classifier/policies")
    index = PolicyIndex(policies_dir, top_k=3)
    index.build()

    db_path = os.environ.get("POLICY_DB_PATH", "/tmp/policies.db")
    policy_db = build_db(policies_dir, db_path=db_path)

    handler = DefaultRequestHandler(
        agent_executor=ClassifierExecutor(index, policy_db=policy_db),
        task_store=InMemoryTaskStore(),
    )
    return A2AStarletteApplication(agent_card=build_agent_card(public_url), http_handler=handler)


def main() -> None:
    port = int(os.environ.get("PORT", "8002"))
    app = build_app().build()
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
