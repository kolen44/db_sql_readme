"""
Optional, non-safety-critical step: turn query results into a one-line
human-readable answer. This is a SEPARATE LLM call that runs strictly
after execution, over already-fetched rows. It cannot influence which SQL
ran and has no access to generate or modify SQL — it only ever produces
plain text. Disabling this module entirely does not change what data staff
can access, only how it's presented.

Kept deliberately separate from pipeline.py/llm.py so the safety-critical
path (question -> intent -> SQL -> rows) can be reasoned about, tested, and
audited without this concern mixed in. See DESIGN.md, "Answer
summarization is explicitly out of the trust boundary".
"""

from __future__ import annotations

from anthropic import Anthropic

from app.pipeline import QueryResult

SUMMARY_MODEL_DEFAULT = "claude-sonnet-5"


def summarize_result(result: QueryResult, client: Anthropic | None = None) -> str:
    client = client or Anthropic()
    rows = result.rows_as_dicts()

    prompt = (
        "A hotel staff member asked a question about guest conversations. "
        "Below is the question and the exact rows returned by the database "
        "for it. Write a single short, concrete sentence answering the "
        "question using only these rows. Do not invent numbers or rows "
        "that are not present. If there are zero rows, say so plainly.\n\n"
        f"Question: {result.question}\n"
        f"Row count: {len(rows)}\n"
        f"Rows (JSON): {rows[:50]}"
    )

    response = client.messages.create(
        model=SUMMARY_MODEL_DEFAULT,
        max_tokens=200,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(
        block.text for block in response.content if getattr(block, "type", None) == "text"
    ).strip()
