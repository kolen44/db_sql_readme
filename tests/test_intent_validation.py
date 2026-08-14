"""
Tests that the intent schema itself is the first line of defense: anything
the LLM might plausibly hallucinate (an unknown column, a made-up operator,
a raw SQL fragment smuggled into a value) must fail Pydantic validation
before it ever reaches the transpiler. These tests simulate "the model
misbehaved" by constructing the raw dict an API response would contain and
feeding it to the envelope, exactly as app/llm.py does.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.intent import QueryIntentEnvelope


def _validate(raw: dict):
    return QueryIntentEnvelope.model_validate({"intent": raw})


class TestRejectsUnknownIdentifiers:
    def test_unknown_field_enum_value_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "date_range", "field": "hacked_column", "relative": "last_7_days"}],
            })

    def test_unknown_filter_type_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "raw_sql", "sql": "1=1; DROP TABLE conversations;"}],
            })

    def test_unknown_query_type_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({"query_type": "delete_conversations", "filters": []})

    def test_unexpected_extra_field_is_rejected_not_silently_dropped(self):
        # Pydantic's default is to ignore fields it doesn't recognize,
        # which would let a typo'd or hallucinated field (e.g.
        # "limit_count" instead of "limit") silently fall back to the
        # real field's default instead of failing loudly. extra="forbid"
        # (StrictModel in app/intent.py) turns that into a validation
        # error instead.
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [],
                "limit_count": 5,
            })

    def test_unexpected_extra_field_on_a_filter_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "status_equals", "value": "open", "sql_hint": "OR 1=1"}],
            })

    def test_unknown_status_value_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "status_equals", "value": "archived"}],
            })


class TestDateRangeFilterConsistency:
    def test_relative_and_absolute_together_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{
                    "type": "date_range", "field": "conversation_created_at",
                    "relative": "today", "from_date": "2026-01-01", "to_date": "2026-01-02",
                }],
            })

    def test_neither_relative_nor_absolute_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "date_range", "field": "conversation_created_at"}],
            })

    def test_from_after_to_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{
                    "type": "date_range", "field": "conversation_created_at",
                    "from_date": "2026-05-01", "to_date": "2026-01-01",
                }],
            })


class TestBounds:
    def test_limit_above_max_is_rejected(self):
        with pytest.raises(ValidationError):
            _validate({"query_type": "list_conversations", "filters": [], "limit": 100000})

    def test_too_many_filters_rejected(self):
        filters = [{"type": "status_equals", "value": "open"}] * 7
        with pytest.raises(ValidationError):
            _validate({"query_type": "list_conversations", "filters": filters})

    def test_empty_tag_label_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "has_tag", "label": ""}],
            })

    def test_overlong_search_text_rejected(self):
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "message_contains", "text": "x" * 500}],
            })

    def test_whitespace_only_tag_label_rejected_after_stripping(self):
        # "   " has length 3 (passes min_length=1 on the raw value) but
        # normalizes to "" once stripped — must still be rejected, not
        # silently accepted as a no-op filter that matches nothing.
        with pytest.raises(ValidationError):
            _validate({
                "query_type": "list_conversations",
                "filters": [{"type": "has_tag", "label": "   "}],
            })

    def test_tag_label_whitespace_is_stripped_not_just_validated(self):
        envelope = _validate({
            "query_type": "list_conversations",
            "filters": [{"type": "has_tag", "label": "  complaint  "}],
        })
        assert envelope.intent.filters[0].label == "complaint"


class TestValidIntentsRoundTrip:
    def test_minimal_list_conversations(self):
        envelope = _validate({"query_type": "list_conversations", "filters": []})
        assert envelope.intent.query_type == "list_conversations"

    def test_message_volume_without_date_filter(self):
        envelope = _validate({"query_type": "message_volume"})
        assert envelope.intent.query_type == "message_volume"
