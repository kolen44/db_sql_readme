"""
Minimal HTTP surface, showing how this would actually plug into the SaaS
product (a staff-facing "ask a question" box). Deliberately thin: one
endpoint, no auth/rate-limiting/multi-tenancy — those are real requirements
for production but out of scope here. See DESIGN.md, "What's out of scope".

    uvicorn app.api:app --reload
"""

from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.llm import UnsupportedQueryError
from app.pipeline import answer_question

DB_PATH = os.environ.get("HOTEL_SQL_DB_PATH", "data/hotel.db")

app = FastAPI(title="Hotel Conversations NL Query API")


class AskRequest(BaseModel):
    question: str


class AskResponse(BaseModel):
    question: str
    intent: dict
    sql: str
    row_count: int
    rows: list[dict]


class AskErrorResponse(BaseModel):
    # Field is named `detail`, not e.g. `error`, because that's what
    # FastAPI's HTTPException actually serializes as: {"detail": "..."}.
    # This model exists purely to document that shape in the OpenAPI
    # schema — it isn't constructed or returned directly anywhere below.
    detail: str


@app.post("/query", response_model=AskResponse, responses={422: {"model": AskErrorResponse}})
def query(request: AskRequest):
    try:
        result = answer_question(request.question, db_path=DB_PATH)
    except UnsupportedQueryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return AskResponse(
        question=result.question,
        intent=result.intent.model_dump(mode="json"),
        sql=result.compiled.sql,
        row_count=len(result.rows),
        rows=result.rows_as_dicts(),
    )
