"""
The only module in this codebase that talks to an LLM for query generation.

Contract this module upholds: it returns either a validated `QueryIntent`
or raises `UnsupportedQueryError`. There is no third outcome where an
unvalidated dict reaches the transpiler — see `nl_to_intent`.

The model is never given SQL to write and never given execution results to
reason over here (result summarization, if used at all, is a separate call
in app/summarize.py that runs strictly *after* execution and cannot
influence which SQL ran).
"""

from __future__ import annotations

import os

from anthropic import Anthropic
from pydantic import ValidationError

from app.intent import QueryIntent, QueryIntentEnvelope
from app.schema_docs import SCHEMA_DESCRIPTION

DEFAULT_MODEL = os.environ.get("HOTEL_SQL_MODEL", "claude-sonnet-5")
MAX_REPAIR_ATTEMPTS = 1  # one retry with the validation error fed back, then give up

TOOL_NAME = "emit_query_intent"


class UnsupportedQueryError(Exception):
    """
    The question could not be turned into a valid QueryIntent — either the
    model declined (out-of-scope question) or its output failed validation
    twice in a row. Callers should show this to the user as a clear "I
    can't answer that" rather than a stack trace or a guess.
    """


def _tool_schema() -> dict:
    schema = QueryIntentEnvelope.model_json_schema()
    return {
        "name": TOOL_NAME,
        "description": (
            "Emit a structured query intent describing what the user is "
            "asking for. This is NOT SQL — it is a constrained JSON "
            "representation that a separate deterministic component turns "
            "into SQL."
        ),
        "input_schema": schema,
    }


def _extract_tool_call(message) -> dict | None:
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and block.name == TOOL_NAME:
            return block.input
    return None


def nl_to_intent(
    question: str,
    client: Anthropic | None = None,
    model: str = DEFAULT_MODEL,
) -> QueryIntent:
    client = client or Anthropic()
    tool = _tool_schema()

    messages: list[dict] = [{"role": "user", "content": question}]

    for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
        response = client.messages.create(
            model=model,
            max_tokens=1024,
            system=SCHEMA_DESCRIPTION,
            tools=[tool],
            tool_choice={"type": "auto"} if attempt == 0 else {"type": "any"},
            messages=messages,
        )

        raw_input = _extract_tool_call(response)
        if raw_input is None:
            # Model chose not to call the tool at all -> treat as an
            # explicit "I can't/won't answer this" rather than retrying
            # forever. Its text explanation (if any) is surfaced to the
            # caller for transparency.
            text = "".join(
                block.text for block in response.content if getattr(block, "type", None) == "text"
            )
            raise UnsupportedQueryError(
                text.strip() or "The model did not produce a query intent for this question."
            )

        try:
            envelope = QueryIntentEnvelope.model_validate(raw_input)
            return envelope.intent
        except ValidationError as exc:
            if attempt >= MAX_REPAIR_ATTEMPTS:
                raise UnsupportedQueryError(
                    "Could not produce a valid query for this question after "
                    f"{MAX_REPAIR_ATTEMPTS + 1} attempt(s): {exc}"
                ) from exc

            tool_use_block = next(
                b for b in response.content
                if getattr(b, "type", None) == "tool_use" and b.name == TOOL_NAME
            )
            messages.append({"role": "assistant", "content": response.content})
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_block.id,
                            "is_error": True,
                            "content": (
                                "Invalid arguments, this did not match the "
                                f"required schema: {exc}. Please call "
                                f"{TOOL_NAME} again with corrected arguments."
                            ),
                        }
                    ],
                }
            )

    raise UnsupportedQueryError("Unreachable")  # pragma: no cover
