"""
End-to-end tests for the three example questions from the brief, run
against the seeded database with a fake LLM client standing in for "the
model correctly understood the question" (that understanding step is a
model-quality concern, not something a deterministic test should assert on
via a live API call — see README's "Testing strategy" section for why this
split is deliberate). What IS exercised end-to-end here, with no mocking,
is: intent validation -> transpilation -> execution against a real SQLite
file -> real result rows.
"""

from __future__ import annotations

import pytest

from app.db import execute_readonly
from app.llm import nl_to_intent
from app.seed import FIXTURE_NOW, build_database
from app.transpiler import transpile
from tests.fakes import FakeAnthropicClient, tool_call_response

# A fixed anchor, not the real seed.py default (real "now"), so that
# row content and the assertions below stay correct no matter what day
# this test suite actually runs on.
FIXED_TODAY = FIXTURE_NOW.date()


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "hotel.db"
    build_database(path, seed=42, filler_count=40, now=FIXTURE_NOW)
    return path


def run(question: str, intent_dict: dict, db_path):
    client = FakeAnthropicClient(responses=[tool_call_response(intent_dict)])
    intent = nl_to_intent(question, client=client)
    compiled = transpile(intent, today=FIXED_TODAY)
    rows = execute_readonly(db_path, compiled.sql, compiled.params)
    return rows, compiled


class TestExampleQuestionsEndToEnd:
    def test_unanswered_conversations_last_7_days(self, seeded_db):
        rows, compiled = run(
            "Show me all unanswered conversations from the last 7 days",
            {
                "query_type": "list_conversations",
                "filters": [
                    {"type": "awaiting_reply", "value": True},
                    {"type": "date_range", "field": "conversation_created_at", "relative": "last_7_days"},
                ],
            },
            seeded_db,
        )
        assert len(rows) >= 1  # seed.py guarantees at least 3 such scenarios
        for row in rows:
            assert row["created_at"] >= "2026-08-06"
        names = {row["guest_name"] for row in rows}
        # "Liam O'Connor" is seed.py's control case: recent, but answered.
        # If this filter didn't discriminate, it would show up here too.
        assert "Liam O'Connor" not in names

    def test_messages_sent_vs_received_this_month(self, seeded_db):
        rows, compiled = run(
            "How many messages did we send vs receive this month?",
            {
                "query_type": "message_volume",
                "date_filter": {"field": "message_sent_at", "relative": "this_month"},
            },
            seeded_db,
        )
        directions = {row["direction"] for row in rows}
        assert directions <= {"inbound", "outbound"}
        assert sum(row["message_count"] for row in rows) > 0

    def test_complaint_tagged_conversations_mentioning_breakfast(self, seeded_db):
        rows, compiled = run(
            "Find conversations tagged 'complaint' where the guest mentioned breakfast",
            {
                "query_type": "list_conversations",
                "filters": [
                    {"type": "has_tag", "label": "complaint"},
                    {"type": "message_contains", "text": "breakfast"},
                ],
            },
            seeded_db,
        )
        # seed.py's "Fatima Al-Sayed" / "Noah Bergström" scenarios guarantee
        # this is non-empty, and their non-breakfast/non-complaint siblings
        # ("Priya Nair", "Lucas Ferreira") prove the AND is real, not a
        # coincidence of one filter matching everything.
        assert len(rows) >= 1
        names = {row["guest_name"] for row in rows}
        assert "Priya Nair" not in names       # complaint-tagged, but not about breakfast
        assert "Lucas Ferreira" not in names    # mentions breakfast, but not tagged complaint

    def test_no_matching_conversations_returns_empty_not_an_error(self, seeded_db):
        rows, _ = run(
            "Find phone conversations tagged 'nonexistent-tag-xyz'",
            {
                "query_type": "list_conversations",
                "filters": [{"type": "has_tag", "label": "nonexistent-tag-xyz"}],
            },
            seeded_db,
        )
        assert rows == []
