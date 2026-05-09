"""Test A2A message envelope construction (DataPart roundtrip)."""

from __future__ import annotations

import pytest

a2a_types = pytest.importorskip("a2a.types")

from shared.a2a_helpers import (
    build_data_message,
    build_send_request,
    extract_response_payload,
    first_data_part,
    parse_data_part,
)
from shared.schemas import ParsedEmail


def test_build_data_message_from_pydantic(sample_parsed_email):
    msg = build_data_message(sample_parsed_email)
    assert msg.role == a2a_types.Role.user
    assert msg.messageId
    assert len(msg.parts) == 1
    data = first_data_part(msg)
    assert data["gmail_message_id"] == sample_parsed_email.gmail_message_id


def test_build_data_message_from_dict():
    msg = build_data_message({"gmail_message_id": "abc"})
    data = first_data_part(msg)
    assert data == {"gmail_message_id": "abc"}


def test_build_send_request_envelopes_payload(sample_parsed_email):
    req = build_send_request(sample_parsed_email)
    assert req.id
    assert req.params.message.parts
    payload = first_data_part(req.params.message)
    assert payload["gmail_message_id"] == sample_parsed_email.gmail_message_id


def test_parse_data_part_validates_into_model(sample_parsed_email):
    msg = build_data_message(sample_parsed_email)
    rebuilt = parse_data_part(msg, ParsedEmail)
    assert rebuilt == sample_parsed_email


def test_extract_response_payload_handles_message_result(sample_parsed_email):
    """Simulate the SendMessageResponse shape with a Message result."""

    msg = build_data_message(sample_parsed_email, role=a2a_types.Role.agent)

    class _FakeRoot:
        def __init__(self, result):
            self.result = result

    class _FakeResp:
        def __init__(self, root):
            self.root = root

    resp = _FakeResp(_FakeRoot(msg))
    payload = extract_response_payload(resp)
    assert payload["gmail_message_id"] == sample_parsed_email.gmail_message_id


def test_first_data_part_raises_when_no_data_part():
    from a2a.types import Message, Part, Role, TextPart

    msg = Message(
        messageId="m1",
        role=Role.user,
        parts=[Part(root=TextPart(text="hi"))],
    )
    with pytest.raises(ValueError):
        first_data_part(msg)
