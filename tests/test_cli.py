"""
CLI argument-parsing tests. `app.cli.main` is monkeypatched at the
`answer_question` seam so these run with no network/API key/database —
they're testing argparse wiring and output formatting, not the pipeline
itself (that's covered elsewhere).
"""

from __future__ import annotations

from app import cli
from app.intent import ListConversationsIntent
from app.pipeline import QueryResult
from app.transpiler import CompiledQuery


def _fake_result() -> QueryResult:
    intent = ListConversationsIntent(filters=[])
    compiled = CompiledQuery(
        sql="SELECT c.id FROM conversations c",
        params=(),
        description="test query",
    )
    return QueryResult(
        question="test question",
        intent=intent,
        compiled=compiled,
        rows=[{"id": 1, "guest_name": "Test Guest"}],
    )


def test_sql_is_shown_by_default(monkeypatch, capsys):
    monkeypatch.setattr(cli, "answer_question", lambda *a, **k: _fake_result())
    exit_code = cli.main(["some question"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "Generated SQL" in out
    assert "SELECT c.id FROM conversations c" in out


def test_hide_sql_flag_actually_suppresses_sql_output(monkeypatch, capsys):
    # Regression test: this flag used to be spelled --show-sql with
    # action="store_true" *and* default=True, which meant it was always
    # True whether or not you passed it — there was no way to turn it off.
    monkeypatch.setattr(cli, "answer_question", lambda *a, **k: _fake_result())
    exit_code = cli.main(["--hide-sql", "some question"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "Generated SQL" not in out
    assert "SELECT c.id FROM conversations c" not in out
    # results are still printed
    assert "Test Guest" in out


def test_unsupported_query_error_exits_nonzero_with_message_on_stderr(monkeypatch, capsys):
    from app.llm import UnsupportedQueryError

    def raise_unsupported(*a, **k):
        raise UnsupportedQueryError("no data about staff shifts")

    monkeypatch.setattr(cli, "answer_question", raise_unsupported)
    exit_code = cli.main(["who is on shift?"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "no data about staff shifts" in captured.err
    assert captured.out == ""
