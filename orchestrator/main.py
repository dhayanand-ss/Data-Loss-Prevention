"""Orchestrator FastAPI app: Gmail Pub/Sub ingest → A2A pipeline."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request

from a2a.client import A2ACardResolver, A2AClient

from shared.a2a_helpers import build_send_request, extract_response_payload
from shared.schemas import DraftAck, ParsedEmail, ViolationVerdict


logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orchestrator")


def _load_allowlist(path: str) -> set[str]:
    p = Path(path)
    if not p.exists():
        log.warning("allowlist_missing", extra={"path": str(p)})
        return set()
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {addr.lower() for addr in (data.get("monitored_senders") or [])}


class Orchestrator:
    def __init__(
        self,
        *,
        agent1_url: str,
        agent2_url: str,
        agent3_url: str,
        allowlist: set[str],
        gmail_service: Any | None = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.agent1_url = agent1_url
        self.agent2_url = agent2_url
        self.agent3_url = agent3_url
        self.allowlist = allowlist
        self._gmail = gmail_service
        self._http = http_client

    def _gmail_or_build(self):
        if self._gmail is None:
            from orchestrator.gmail_client import build_gmail_service

            self._gmail = build_gmail_service()
        return self._gmail

    async def _client_for(self, base_url: str) -> A2AClient:
        assert self._http is not None
        resolver = A2ACardResolver(httpx_client=self._http, base_url=base_url)
        card = await resolver.get_agent_card()
        return A2AClient(httpx_client=self._http, agent_card=card)

    async def process_history(self, history_id: str) -> dict[str, Any]:
        from orchestrator import state
        from orchestrator.gmail_client import get_sender, list_sent_message_ids_since

        service = self._gmail_or_build()

        # Gmail's history.list returns events strictly AFTER startHistoryId, so the
        # incoming push's id alone yields nothing. Use the persisted cursor; on first
        # run, step back by 1 to catch the event that triggered this push.
        cursor = state.get_last_history_id()
        if cursor is None:
            try:
                cursor = str(max(0, int(history_id) - 1))
            except ValueError:
                cursor = history_id

        ids = list(list_sent_message_ids_since(service, cursor))
        log.info(
            "history_resolved",
            extra={"history_id": history_id, "cursor": cursor, "count": len(ids)},
        )

        results: list[dict[str, Any]] = []
        for mid in ids:
            sender = get_sender(service, mid)
            if not sender or sender.lower() not in self.allowlist:
                log.info("skip_unmonitored", extra={"gmail_message_id": mid, "sender": sender})
                continue
            if not state.claim_message(mid):
                log.info("skip_already_processed", extra={"gmail_message_id": mid})
                results.append({"gmail_message_id": mid, "status": "skipped", "reason": "already processed"})
                continue
            try:
                results.append(await self.run_pipeline(mid))
            except Exception as exc:  # noqa: BLE001
                log.exception("pipeline_failed", extra={"gmail_message_id": mid})
                state.release_message(mid)
                results.append({"gmail_message_id": mid, "error": str(exc)})

        state.set_last_history_id(history_id)
        return {"history_id": history_id, "cursor": cursor, "processed": results}

    async def run_pipeline(self, gmail_message_id: str) -> dict[str, Any]:
        # --- Agent 1: parse -------------------------------------------------
        a1 = await self._client_for(self.agent1_url)
        req = build_send_request({"gmail_message_id": gmail_message_id})
        resp1 = await a1.send_message(req)
        parsed = ParsedEmail.model_validate(extract_response_payload(resp1))

        if parsed.sender.lower() not in self.allowlist:
            log.info("skip_unmonitored", extra={"gmail_message_id": gmail_message_id, "sender": parsed.sender})
            return {"gmail_message_id": gmail_message_id, "status": "skipped", "reason": "unmonitored sender"}

        # --- Agent 2: classify ---------------------------------------------
        a2 = await self._client_for(self.agent2_url)
        req = build_send_request(parsed)
        resp2 = await a2.send_message(req)
        verdict = ViolationVerdict.model_validate(extract_response_payload(resp2))

        out: dict[str, Any] = {
            "gmail_message_id": gmail_message_id,
            "classification": verdict.classification,
            "confidence": verdict.confidence,
        }

        if verdict.classification == "violation":
            a3 = await self._client_for(self.agent3_url)
            req = build_send_request(verdict)
            resp3 = await a3.send_message(req)
            ack = DraftAck.model_validate(extract_response_payload(resp3))
            out["draft_id"] = ack.draft_id
            out["status"] = ack.status
        else:
            self._audit_log(verdict)
            out["status"] = "audited"

        return out

    @staticmethod
    def _audit_log(verdict: ViolationVerdict) -> None:
        body = verdict.parsed_email_ref.body_plain or ""
        body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        log.info(
            "audit_log",
            extra={
                "gmail_message_id": verdict.gmail_message_id,
                "classification": verdict.classification,
                "confidence": verdict.confidence,
                "body_sha256": body_hash,
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        )


# --- FastAPI wiring ---------------------------------------------------------

from pydantic import BaseModel

class PipelineRunRequest(BaseModel):
    gmail_message_id: str

def build_app(orchestrator: Orchestrator | None = None) -> FastAPI:

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from orchestrator import state

        state.init_state_db()
        client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        if orchestrator is None:
            orch = Orchestrator(
                agent1_url=os.environ["AGENT1_URL"],
                agent2_url=os.environ["AGENT2_URL"],
                agent3_url=os.environ["AGENT3_URL"],
                allowlist=_load_allowlist(os.environ.get("ALLOWLIST_PATH", "/app/orchestrator/allowlist.yaml")),
                http_client=client,
            )
        else:
            orch = orchestrator
            orch._http = client
        app.state.orchestrator = orch
        try:
            yield
        finally:
            await client.aclose()

    app = FastAPI(title="DLP Orchestrator", lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/gmail/webhook")
    async def gmail_webhook(request: Request):
        body = await request.json()
        message = (body or {}).get("message") or {}
        encoded = message.get("data")
        if not encoded:
            raise HTTPException(status_code=400, detail="missing message.data")
        try:
            decoded = base64.b64decode(encoded).decode("utf-8")
            envelope = json.loads(decoded)
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=f"bad envelope: {exc}") from exc

        history_id = str(envelope.get("historyId") or "")
        if not history_id:
            raise HTTPException(status_code=400, detail="envelope missing historyId")

        orch: Orchestrator = app.state.orchestrator
        result = await orch.process_history(history_id)
        return result

    @app.post("/pipeline/run")
    async def pipeline_run(req: PipelineRunRequest):
        orch: Orchestrator = app.state.orchestrator
        return await orch.run_pipeline(req.gmail_message_id)

    @app.post("/debug/process/{gmail_message_id}")
    async def debug_process(gmail_message_id: str):
        """Bypass the Pub/Sub envelope — useful in development."""
        orch: Orchestrator = app.state.orchestrator
        return await orch.run_pipeline(gmail_message_id)

    return app


app = build_app()


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
