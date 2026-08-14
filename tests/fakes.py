"""
A minimal fake Anthropic client for tests that exercise app/llm.py and
app/pipeline.py without any network access or API key. It mimics just
enough of the `anthropic` SDK's response shape (content blocks with
.type/.name/.input/.text/.id) for app/llm.py to work against it unmodified.

This is intentionally NOT a mock of "whatever the SDK does" — it is a
stand-in for "a well-behaved model that called our tool with this exact
JSON", which is exactly the seam llm.py is written to depend on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FakeToolUseBlock:
    name: str
    input: dict
    id: str = "toolu_fake_1"
    type: str = "tool_use"


@dataclass
class FakeTextBlock:
    text: str
    type: str = "text"


@dataclass
class FakeMessage:
    content: list


class FakeMessages:
    def __init__(self, responses: list[FakeMessage]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("FakeMessages.create called more times than expected")
        return self._responses.pop(0)


class FakeAnthropicClient:
    """Pass a list of FakeMessage responses; each `messages.create` call pops one."""

    def __init__(self, responses: list[FakeMessage]):
        self.messages = FakeMessages(responses)


def tool_call_response(intent_dict: dict) -> FakeMessage:
    return FakeMessage(content=[
        FakeToolUseBlock(name="emit_query_intent", input={"intent": intent_dict})
    ])


def declined_response(text: str) -> FakeMessage:
    return FakeMessage(content=[FakeTextBlock(text=text)])
