"""
Tests app/llm.py's contract in isolation, using the fake client so no
network/API key is required. Covers the three outcomes nl_to_intent can
produce: valid intent, self-correction after an invalid tool call, and a
clean UnsupportedQueryError when the model can't help or won't self-correct.
"""

from __future__ import annotations

import pytest

from app.intent import ListConversationsIntent
from app.llm import UnsupportedQueryError, nl_to_intent
from tests.fakes import FakeAnthropicClient, declined_response, tool_call_response


def test_valid_tool_call_is_parsed_into_an_intent():
    client = FakeAnthropicClient(responses=[
        tool_call_response({"query_type": "list_conversations", "filters": []})
    ])
    intent = nl_to_intent("Show me all conversations", client=client)
    assert isinstance(intent, ListConversationsIntent)


def test_model_declining_raises_unsupported_query_error():
    client = FakeAnthropicClient(responses=[
        declined_response("This schema has no data about staff shift schedules.")
    ])
    with pytest.raises(UnsupportedQueryError, match="shift schedules"):
        nl_to_intent("Who is on the night shift tomorrow?", client=client)


def test_invalid_first_call_gets_one_repair_attempt_then_succeeds():
    client = FakeAnthropicClient(responses=[
        tool_call_response({"query_type": "list_conversations", "filters": [
            {"type": "status_equals", "value": "archived"}  # invalid enum value
        ]}),
        tool_call_response({"query_type": "list_conversations", "filters": [
            {"type": "status_equals", "value": "closed"}
        ]}),
    ])
    intent = nl_to_intent("closed conversations", client=client)
    assert isinstance(intent, ListConversationsIntent)
    assert len(client.messages.calls) == 2  # proves the repair round-trip actually happened


def test_invalid_after_repair_attempt_raises_unsupported_query_error():
    bad = tool_call_response({"query_type": "list_conversations", "filters": [
        {"type": "status_equals", "value": "archived"}
    ]})
    client = FakeAnthropicClient(responses=[bad, bad])
    with pytest.raises(UnsupportedQueryError):
        nl_to_intent("closed conversations", client=client)
    assert len(client.messages.calls) == 2  # exactly one retry, not an infinite loop
