"""
Orchestrates the three-stage pipeline: NL -> intent -> SQL -> rows.

This module is intentionally thin. It exists so CLI, API, and tests all
call one function and can't accidentally skip a stage (e.g. call the LLM
and then hand-roll SQL around its output).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from anthropic import Anthropic

from app.db import execute_readonly
from app.intent import QueryIntent
from app.llm import UnsupportedQueryError, nl_to_intent
from app.transpiler import CompiledQuery, transpile

__all__ = ["UnsupportedQueryError", "QueryResult", "answer_question"]


@dataclass(frozen=True)
class QueryResult:
    question: str
    intent: QueryIntent
    compiled: CompiledQuery
    rows: list[sqlite3.Row]

    def rows_as_dicts(self) -> list[dict]:
        return [dict(row) for row in self.rows]


def answer_question(
    question: str,
    db_path: str,
    client: Anthropic | None = None,
    today: date | None = None,
) -> QueryResult:
    """
    Raises UnsupportedQueryError if the question can't be turned into a
    valid intent. Never raises a raw sqlite3/Anthropic exception to callers
    for the "bad question" case — those are for genuine infra failures.
    """
    intent = nl_to_intent(question, client=client)
    compiled = transpile(intent, today=today)
    rows = execute_readonly(db_path, compiled.sql, compiled.params)
    return QueryResult(question=question, intent=intent, compiled=compiled, rows=rows)
