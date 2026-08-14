"""
Tests the actual HTTP response shapes app/api.py produces, using FastAPI's
TestClient (no real server, no network) with `answer_question` monkeypatched
at the same seam test_cli.py uses.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import api
from app.intent import ListConversationsIntent
from app.llm import UnsupportedQueryError
from app.pipeline import QueryResult
from app.transpiler import CompiledQuery


def _fake_result() -> QueryResult:
    intent = ListConversationsIntent(filters=[])
    compiled = CompiledQuery(sql="SELECT c.id FROM conversations c", params=(), description="d")
    return QueryResult(
        question="test question", intent=intent, compiled=compiled,
        rows=[{"id": 1, "guest_name": "Test Guest"}],
    )


def test_query_success_shape(monkeypatch):
    monkeypatch.setattr(api, "answer_question", lambda *a, **k: _fake_result())
    client = TestClient(api.app)
    response = client.post("/query", json={"question": "anything"})
    assert response.status_code == 200
    body = response.json()
    assert body["sql"] == "SELECT c.id FROM conversations c"
    assert body["row_count"] == 1
    assert body["rows"] == [{"id": 1, "guest_name": "Test Guest"}]


def test_unsupported_query_returns_422_with_detail_field(monkeypatch):
    # Regression test: AskErrorResponse used to declare an `error` field,
    # but HTTPException actually serializes as {"detail": ...} — the
    # documented error shape didn't match the real one.
    def raise_unsupported(*a, **k):
        raise UnsupportedQueryError("no data about staff shifts")

    monkeypatch.setattr(api, "answer_question", raise_unsupported)
    client = TestClient(api.app)
    response = client.post("/query", json={"question": "who is on shift?"})
    assert response.status_code == 422
    body = response.json()
    assert body["detail"] == "no data about staff shifts"
    assert "error" not in body
