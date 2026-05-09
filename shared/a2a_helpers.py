"""Helpers for constructing and unpacking A2A messages.

The official ``a2a-sdk`` exposes a number of dataclasses for message
envelopes. Using them directly throughout the codebase makes the call
sites verbose and brittle — these helpers centralize the conventions:

- payloads are JSON ``DataPart``s (not text or files)
- a fresh ``messageId`` is generated per send
- the first ``DataPart`` in a response is treated as the result
"""

from __future__ import annotations

import uuid
from typing import Any, Type, TypeVar

from pydantic import BaseModel

# ``a2a-sdk`` re-exports the type names from a few modules; we use the
# public ``a2a.types`` namespace.
from a2a.types import (
    DataPart,
    Message,
    MessageSendParams,
    Part,
    Role,
    SendMessageRequest,
)


T = TypeVar("T", bound=BaseModel)


def build_data_message(payload: BaseModel | dict[str, Any], *, role: Role = Role.user) -> Message:
    """Wrap a Pydantic model (or plain dict) as an A2A ``Message`` with a single ``DataPart``."""

    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    return Message(
        messageId=str(uuid.uuid4()),
        role=role,
        parts=[Part(root=DataPart(data=data))],
    )


def build_send_request(payload: BaseModel | dict[str, Any]) -> SendMessageRequest:
    """Convenience wrapper: produce a fully-formed ``message/send`` request."""

    return SendMessageRequest(
        id=str(uuid.uuid4()),
        params=MessageSendParams(message=build_data_message(payload)),
    )


def first_data_part(message: Message) -> dict[str, Any]:
    """Return the first ``DataPart``'s ``data`` dict from a message.

    Raises ``ValueError`` if no DataPart is present.
    """

    for part in message.parts:
        root = getattr(part, "root", part)
        if isinstance(root, DataPart):
            return root.data
    raise ValueError("Message contains no DataPart")


def parse_data_part(message: Message, model: Type[T]) -> T:
    """Validate the first DataPart of ``message`` against ``model``."""

    return model.model_validate(first_data_part(message))


def extract_response_payload(response: Any) -> dict[str, Any]:
    """Pull the ``DataPart.data`` out of a ``SendMessageResponse``.

    The A2A SDK's response wraps either a ``Message`` or a ``Task`` in a
    ``root`` field. We handle both — for tasks, we look at the final
    artifact / status message.
    """

    inner = getattr(response, "root", response)
    result = getattr(inner, "result", inner)

    # Result is a Message
    parts = getattr(result, "parts", None)
    if parts:
        for part in parts:
            root = getattr(part, "root", part)
            if isinstance(root, DataPart):
                return root.data

    # Result is a Task — look in artifacts, then status message
    artifacts = getattr(result, "artifacts", None) or []
    for artifact in artifacts:
        for part in getattr(artifact, "parts", []) or []:
            root = getattr(part, "root", part)
            if isinstance(root, DataPart):
                return root.data

    status = getattr(result, "status", None)
    msg = getattr(status, "message", None)
    if msg is not None:
        for part in getattr(msg, "parts", []) or []:
            root = getattr(part, "root", part)
            if isinstance(root, DataPart):
                return root.data

    raise ValueError("Response contains no DataPart payload")
