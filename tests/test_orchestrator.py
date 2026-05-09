"""Orchestrator pipeline test with all three agents stubbed via httpx.MockTransport.

We bypass the real A2ACardResolver/A2AClient by injecting a fake
``_client_for`` factory on the Orchestrator instance — that keeps the
test focused on the orchestration logic rather than A2A SDK plumbing.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

pytest.importorskip("a2a")

from shared.schemas import (
    Attachment,
    DraftAck,
    ParsedEmail,
    ViolationVerdict,
    PolicyMatch,
)


class _FakeA2AClient:
    """Stands in for ``a2a.client.A2AClient.send_message``.

    Returns a minimal response object whose shape ``extract_response_payload``
    knows how to handle (a ``root.result`` with ``parts`` containing a DataPart).
    """

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def send_message(self, request):
        from a2a.types import DataPart, Message, Part, Role

        result = Message(
            messageId="resp-1",
            role=Role.agent,
            parts=[Part(root=DataPart(data=self._payload))],
        )

        class _Root:
            def __init__(self, result):
                self.result = result

        class _Resp:
            def __init__(self, root):
                self.root = root

        return _Resp(_Root(result))


@pytest.mark.asyncio
async def test_pipeline_runs_all_three_agents_on_violation(monkeypatch):
    from orchestrator.main import Orchestrator

    parsed = ParsedEmail(
        gmail_message_id="m1",
        thread_id="t1",
        sender="alice@company.com",
        recipients=["partner@external.com"],
        subject="Confidential pricing",
        body_plain="Attached: confidential pricing deck.",
    )
    verdict = ViolationVerdict(
        gmail_message_id="m1",
        classification="violation",
        confidence=0.93,
        matched_policies=[
            PolicyMatch(
                policy_id="external_sharing",
                policy_title="External Sharing Policy",
                similarity_score=0.85,
                excerpt="...",
            )
        ],
        reasoning="External recipient + confidential content.",
        suggested_severity="high",
        parsed_email_ref=parsed,
    )
    ack = DraftAck(draft_id="draft-1", status="pending_review")

    payloads = {
        "http://agent1": parsed.model_dump(mode="json"),
        "http://agent2": verdict.model_dump(mode="json"),
        "http://agent3": ack.model_dump(mode="json"),
    }

    orch = Orchestrator(
        agent1_url="http://agent1",
        agent2_url="http://agent2",
        agent3_url="http://agent3",
        allowlist={"alice@company.com"},
        gmail_service=object(),  # not used along this code path
        http_client=httpx.AsyncClient(),
    )

    async def _fake_client_for(base_url: str):
        return _FakeA2AClient(payloads[base_url])

    orch._client_for = _fake_client_for  # type: ignore[method-assign]

    result = await orch.run_pipeline("m1")
    assert result["classification"] == "violation"
    assert result["draft_id"] == "draft-1"
    assert result["status"] == "pending_review"


@pytest.mark.asyncio
async def test_pipeline_skips_agent3_on_no_violation(caplog):
    from orchestrator.main import Orchestrator

    parsed = ParsedEmail(
        gmail_message_id="m2",
        thread_id="t2",
        sender="alice@company.com",
        recipients=["bob@company.com"],
        subject="lunch",
        body_plain="Want to grab lunch?",
    )
    verdict = ViolationVerdict(
        gmail_message_id="m2",
        classification="no_violation",
        confidence=0.95,
        matched_policies=[],
        reasoning="Internal recipients only; no sensitive content.",
        suggested_severity=None,
        parsed_email_ref=parsed,
    )

    a3_called = False

    payloads = {
        "http://agent1": parsed.model_dump(mode="json"),
        "http://agent2": verdict.model_dump(mode="json"),
    }

    orch = Orchestrator(
        agent1_url="http://agent1",
        agent2_url="http://agent2",
        agent3_url="http://agent3",
        allowlist={"alice@company.com"},
        http_client=httpx.AsyncClient(),
    )

    async def _fake_client_for(base_url: str):
        nonlocal a3_called
        if base_url == "http://agent3":
            a3_called = True
        return _FakeA2AClient(payloads[base_url])

    orch._client_for = _fake_client_for  # type: ignore[method-assign]

    result = await orch.run_pipeline("m2")
    assert result["classification"] == "no_violation"
    assert result["status"] == "audited"
    assert a3_called is False


@pytest.mark.asyncio
async def test_pipeline_uses_mock_transport_for_agent_card_fetch():
    """End-to-end check that a real A2AClient can be built against a
    ``httpx.MockTransport``-backed AsyncClient. Validates the
    ``A2ACardResolver`` plumbing in ``Orchestrator._client_for``.
    """

    from orchestrator.main import Orchestrator

    agent_card = {
        "name": "Stub",
        "description": "stub",
        "url": "http://stub",
        "version": "0.0.1",
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "capabilities": {"streaming": True, "pushNotifications": False},
        "skills": [
            {
                "id": "skill",
                "name": "skill",
                "description": "stub skill",
                "tags": ["x"],
                "inputModes": ["application/json"],
                "outputModes": ["application/json"],
            }
        ],
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/agent.json"):
            return httpx.Response(200, json=agent_card)
        # JSON-RPC send_message → return a minimal Message result
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": "1",
                "result": {
                    "kind": "message",
                    "messageId": "r1",
                    "role": "agent",
                    "parts": [{"kind": "data", "data": {"hello": "world"}}],
                },
            },
        )

    transport = httpx.MockTransport(_handler)
    client = httpx.AsyncClient(transport=transport)

    orch = Orchestrator(
        agent1_url="http://stub",
        agent2_url="http://stub",
        agent3_url="http://stub",
        allowlist=set(),
        http_client=client,
    )
    a2a_client = await orch._client_for("http://stub")
    assert a2a_client is not None
    await client.aclose()
