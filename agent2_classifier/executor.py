"""A2A executor for the policy classifier."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from typing import Any

import google.generativeai as genai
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
from shared.schemas import ParsedEmail, PolicyMatch, ViolationVerdict
from agent2_classifier.fallback_retriever import (
    fallback_retrieve,
    merge_and_dedupe,
)
from agent2_classifier.pattern_detectors import detect_patterns
from agent2_classifier.policy_index import PolicyIndex, RetrievedPolicy


log = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are a corporate Data Loss Prevention (DLP) classifier.
You are given an outgoing email and excerpts from the company's policy
corpus. Decide whether the email VIOLATES policy.

Strict rules:
- Semantic similarity to a policy is NOT a violation by itself. Reason
  carefully about the actual content, intent, and recipients.
- If ALL recipients (To, Cc, Bcc) are inside the company domain
  ({company_domain}), policies about external sharing DO NOT apply.
- Prefer "uncertain" over "violation" when the evidence is ambiguous.
- When a pattern detector fires for a credential type (aws_access_key,
  generic_api_key, private_key_block, password_in_url), this is strong
  evidence of a POL-003 violation regardless of recipient. Pattern
  detectors are precise; trust them.
- Each retrieved policy is labeled with its source. ``source=rag`` came
  from semantic vector search; ``source=sql_fallback`` came from
  structured matching (regex pattern hits or keyword/category match).
  Treat fallback hits as deliberate, structurally-grounded signals — not
  fuzzy guesses.
- Output strict JSON only. No markdown fences, no prose, no commentary.

Output schema (all keys required):
{{
  "classification": "violation" | "no_violation" | "uncertain",
  "confidence": float between 0 and 1,
  "matched_policy_ids": [string],   // subset of the provided policy_ids
                                     // that you confirm are actually violated.
                                     // [] if classification != "violation".
  "reasoning": string,              // 1-3 sentences, factual, no accusation
  "suggested_severity": "low" | "medium" | "high" | null
}}
"""


def _is_internal(addr: str, domain: str) -> bool:
    return addr.lower().endswith("@" + domain.lower())


def _extract_json(text: str) -> dict[str, Any]:
    """Tolerant JSON extractor — strips ```json fences if the model added them."""

    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
    return json.loads(text)


class ClassifierExecutor(AgentExecutor):
    def __init__(
        self,
        index: PolicyIndex,
        *,
        model_name: str = "models/gemini-2.5-flash",
        policy_db: sqlite3.Connection | None = None,
    ) -> None:
        self._index = index
        self._policy_db = policy_db
        self._model_name = model_name
        self._company_domain = os.environ.get("COMPANY_DOMAIN", "company.com")

        # Configure Gemini once
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            genai.configure(api_key=api_key)
        self._model = genai.GenerativeModel(model_name)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task: Task = context.current_task or new_task(context.message)
        await event_queue.enqueue_event(task)
        await self._update_status(event_queue, task, TaskState.working)

        try:
            data = first_data_part(context.message)
            parsed = ParsedEmail.model_validate(data)
            verdict = self.classify(parsed)

            response = Message(
                messageId=task.id + ":resp",
                role=Role.agent,
                parts=[Part(root=DataPart(data=verdict.model_dump(mode="json")))],
                taskId=task.id,
            )
            await event_queue.enqueue_event(response)
        except Exception as exc:  # noqa: BLE001
            log.exception("classifier_failed")
            await self._fail(event_queue, task, str(exc))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task
        if task is None:
            return
        await self._update_status(event_queue, task, TaskState.canceled, final=True)

    # -- Pure logic, easy to unit-test ----------------------------------------

    def classify(self, parsed: ParsedEmail) -> ViolationVerdict:
        query = (parsed.subject or "") + "\n" + (parsed.body_plain or "")[:2000]
        retrieved = self._index.retrieve(query)

        rag_matches: list[PolicyMatch] = [
            PolicyMatch(
                policy_id=r.policy_id,
                policy_title=r.policy_title,
                similarity_score=r.similarity_score,
                excerpt=r.excerpt,
                source="rag",
            )
            for r in retrieved
        ]

        matched_patterns = detect_patterns(parsed)

        top_score = max((r.similarity_score for r in retrieved), default=0.0)
        if len(retrieved) >= 5:
            top5 = [r.similarity_score for r in retrieved[:5]]
            spread = max(top5) - min(top5)
        else:
            spread = float("inf")  # not enough results to claim flatness

        rag_weak = (
            top_score < float(os.environ.get("RAG_MIN_TOP_SCORE", "0.55"))
            or spread < float(os.environ.get("RAG_MIN_SPREAD", "0.08"))
            or len(matched_patterns) > 0
        )

        fallback_matches: list[PolicyMatch] = []
        if rag_weak and self._policy_db is not None:
            try:
                fallback_matches = fallback_retrieve(
                    parsed,
                    self._policy_db,
                    rag_matches,
                    matched_patterns=matched_patterns,
                    company_domain=self._company_domain,
                )
            except Exception:  # noqa: BLE001
                log.exception("sql_fallback_failed")
                fallback_matches = []

        all_matches = merge_and_dedupe(rag_matches, fallback_matches)

        all_recipients = [*parsed.recipients, *parsed.cc, *parsed.bcc]
        internal_only = bool(all_recipients) and all(
            _is_internal(r, self._company_domain) for r in all_recipients
        )

        # Build a lookup of pattern names per policy so the prompt can
        # show which detectors triggered a fallback policy.
        patterns_by_policy = self._patterns_by_policy(fallback_matches, matched_patterns)

        prompt = self._build_prompt(
            parsed,
            all_matches,
            internal_only,
            matched_patterns,
            patterns_by_policy,
        )

        raw = self._invoke_llm(prompt)
        try:
            payload = _extract_json(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"LLM returned non-JSON output: {exc}; raw={raw[:300]!r}") from exc

        classification = payload.get("classification", "uncertain")
        confirmed_ids = set(payload.get("matched_policy_ids") or [])
        confirmed_matches = [m for m in all_matches if m.policy_id in confirmed_ids]

        return ViolationVerdict(
            gmail_message_id=parsed.gmail_message_id,
            classification=classification,
            confidence=float(payload.get("confidence", 0.0)),
            matched_policies=confirmed_matches if classification == "violation" else [],
            reasoning=str(payload.get("reasoning", "")),
            suggested_severity=payload.get("suggested_severity"),
            parsed_email_ref=parsed,
        )

    def _patterns_by_policy(
        self, fallback_matches: list[PolicyMatch], matched_patterns: list[str]
    ) -> dict[str, list[str]]:
        """Map each fallback policy_id to the pattern names that surfaced it."""

        if not (fallback_matches and matched_patterns and self._policy_db is not None):
            return {}
        placeholders = ",".join("?" * len(matched_patterns))
        rows = self._policy_db.execute(
            f"SELECT policy_id, pattern_name FROM policy_patterns "
            f"WHERE pattern_name IN ({placeholders})",
            matched_patterns,
        ).fetchall()
        out: dict[str, list[str]] = {}
        fallback_ids = {m.policy_id for m in fallback_matches}
        for row in rows:
            pid = row["policy_id"] if isinstance(row, sqlite3.Row) else row[0]
            pname = row["pattern_name"] if isinstance(row, sqlite3.Row) else row[1]
            if pid in fallback_ids:
                out.setdefault(pid, []).append(pname)
        return out

    def _build_prompt(
        self,
        parsed: ParsedEmail,
        matches: list[PolicyMatch],
        internal_only: bool,
        matched_patterns: list[str],
        patterns_by_policy: dict[str, list[str]],
    ) -> str:
        system = SYSTEM_PROMPT.format(company_domain=self._company_domain)
        attachments_summary = (
            "\n".join(f"- {a.filename} ({a.mime_type}, {a.size_bytes}B)" for a in parsed.attachments)
            or "(none)"
        )

        policy_blocks: list[str] = []
        for m in matches:
            if m.source == "sql_fallback":
                triggered = patterns_by_policy.get(m.policy_id, [])
                tag = (
                    f"source=sql_fallback, matched patterns: {', '.join(triggered)}"
                    if triggered
                    else "source=sql_fallback"
                )
            else:
                score = m.similarity_score if m.similarity_score is not None else 0.0
                tag = f"source=rag, similarity={score:.2f}"
            policy_blocks.append(
                f"[{m.policy_id}] {m.policy_title} ({tag})\n{m.excerpt}"
            )
        policies_block = "\n\n".join(policy_blocks) or "(no policies retrieved)"

        if matched_patterns:
            detected_block = "\n".join(f"- {p}" for p in matched_patterns)
        else:
            detected_block = "(none)"

        return f"""{system}

EMAIL:
- From: {parsed.sender}
- To: {", ".join(parsed.recipients) or "(none)"}
- Cc: {", ".join(parsed.cc) or "(none)"}
- Bcc: {", ".join(parsed.bcc) or "(none)"}
- All recipients internal? {"YES" if internal_only else "NO"}
- Subject: {parsed.subject}
- Body:
\"\"\"
{(parsed.body_plain or "")[:4000]}
\"\"\"
- Attachments:
{attachments_summary}

DETECTED PATTERNS IN EMAIL:
{detected_block}

RETRIEVED POLICIES ({len(matches)} total; ``source`` indicates retrieval path):
{policies_block}

Return strict JSON only.
"""

    def _invoke_llm(self, prompt: str) -> str:
        response = self._model.generate_content(prompt)
        # google-generativeai returns a response with .text in the simple path.
        text = getattr(response, "text", None)
        if not text:
            # Defensive — older SDK shapes
            try:
                text = response.candidates[0].content.parts[0].text  # type: ignore[attr-defined]
            except (AttributeError, IndexError):
                raise RuntimeError("Gemini returned no text content")
        return text

    # -- Status helpers --------------------------------------------------------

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
