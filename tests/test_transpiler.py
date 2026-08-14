"""
Transpiler tests. None of these touch the network or an LLM — every test
constructs a QueryIntent by hand (exactly as the LLM layer would, after
validation) and asserts on the exact SQL/params produced. This is the
proof that "purely deterministic, no LLM in the loop" is actually true of
this codebase, not just claimed.
"""

from __future__ import annotations

from datetime import date

from app.seed import FIXTURE_NOW
from app.intent import (
    AwaitingReplyFilter,
    ChannelFilter,
    Channel,
    ConversationStatus,
    DateField,
    DateRangeFilter,
    ListConversationsIntent,
    MessageDirection,
    MessageTextFilter,
    MessageVolumeIntent,
    RelativeRange,
    StatusFilter,
    TagFilter,
)
from app.transpiler import escape_like, resolve_relative_range, transpile

FIXED_TODAY = FIXTURE_NOW.date()  # same anchor seed.py's fixture data uses


# --------------------------------------------------------------------------
# resolve_relative_range: pure date math
# --------------------------------------------------------------------------


class TestResolveRelativeRange:
    def test_today(self):
        assert resolve_relative_range(RelativeRange.today, FIXED_TODAY) == (
            FIXED_TODAY, FIXED_TODAY
        )

    def test_last_7_days_is_inclusive_of_today_and_spans_7_calendar_days(self):
        start, end = resolve_relative_range(RelativeRange.last_7_days, FIXED_TODAY)
        assert end == FIXED_TODAY
        assert (end - start).days == 6  # 7 inclusive days total

    def test_this_month_starts_on_the_1st(self):
        start, end = resolve_relative_range(RelativeRange.this_month, FIXED_TODAY)
        assert start == date(2026, 8, 1)
        assert end == FIXED_TODAY

    def test_last_month_is_the_full_prior_calendar_month(self):
        start, end = resolve_relative_range(RelativeRange.last_month, FIXED_TODAY)
        assert start == date(2026, 7, 1)
        assert end == date(2026, 7, 31)

    def test_last_month_across_year_boundary(self):
        start, end = resolve_relative_range(RelativeRange.last_month, date(2026, 1, 15))
        assert start == date(2025, 12, 1)
        assert end == date(2025, 12, 31)

    def test_last_month_resolves_leap_february_correctly(self):
        # today = Mar 2, 2024 (2024 is a leap year) -> last_month = all of Feb,
        # which has 29 days that year. A naive "day - 1 month" implementation
        # (or one hardcoding 28) would get this wrong.
        start, end = resolve_relative_range(RelativeRange.last_month, date(2024, 3, 2))
        assert start == date(2024, 2, 1)
        assert end == date(2024, 2, 29)


# --------------------------------------------------------------------------
# escape_like: LIKE metacharacter handling
# --------------------------------------------------------------------------


class TestEscapeLike:
    def test_percent_is_escaped(self):
        assert escape_like("50% off") == "50\\% off"

    def test_underscore_is_escaped(self):
        assert escape_like("check_in") == "check\\_in"

    def test_backslash_is_escaped_first(self):
        # if backslash weren't escaped first, escaping % would double-escape it
        assert escape_like("a\\b") == "a\\\\b"

    def test_plain_text_unchanged(self):
        assert escape_like("breakfast") == "breakfast"


# --------------------------------------------------------------------------
# The three example questions from the brief, expressed as intents
# --------------------------------------------------------------------------


class TestExampleQueries:
    def test_unanswered_conversations_last_7_days(self):
        intent = ListConversationsIntent(
            filters=[
                AwaitingReplyFilter(value=True),
                DateRangeFilter(field=DateField.conversation_created_at, relative=RelativeRange.last_7_days),
            ]
        )
        compiled = transpile(intent, today=FIXED_TODAY)

        assert compiled.sql.strip().upper().startswith("SELECT")
        assert "FROM conversations c" in compiled.sql
        assert "NOT EXISTS" in compiled.sql  # awaiting_reply
        assert "c.created_at >= ? AND c.created_at < ?" in compiled.sql
        # last_7_days lower bound + exclusive upper bound (day after `today`)
        assert compiled.params[-3:] == ("2026-08-06", "2026-08-13", 50)

    def test_message_volume_this_month(self):
        intent = MessageVolumeIntent(
            date_filter=DateRangeFilter(field=DateField.message_sent_at, relative=RelativeRange.this_month)
        )
        compiled = transpile(intent, today=FIXED_TODAY)

        assert "GROUP BY direction" in compiled.sql
        assert "COUNT(*)" in compiled.sql
        assert compiled.params == ("2026-08-01", "2026-08-13")

    def test_complaint_tagged_conversations_mentioning_breakfast(self):
        intent = ListConversationsIntent(
            filters=[
                TagFilter(label="complaint"),
                MessageTextFilter(text="breakfast"),
            ]
        )
        compiled = transpile(intent, today=FIXED_TODAY)

        assert "LOWER(t.label) = ?" in compiled.sql
        assert "m.body LIKE ? ESCAPE '\\'" in compiled.sql
        assert compiled.params[0] == "complaint"
        assert compiled.params[1] == "%breakfast%"


# --------------------------------------------------------------------------
# Individual filter -> SQL mapping and combinations
# --------------------------------------------------------------------------


class TestFilterCompilation:
    def test_status_filter(self):
        intent = ListConversationsIntent(filters=[StatusFilter(value=ConversationStatus.open)])
        compiled = transpile(intent, today=FIXED_TODAY)
        assert "c.status = ?" in compiled.sql
        assert "open" in compiled.params

    def test_channel_filter(self):
        intent = ListConversationsIntent(filters=[ChannelFilter(value=Channel.whatsapp)])
        compiled = transpile(intent, today=FIXED_TODAY)
        assert "c.channel = ?" in compiled.sql
        assert "whatsapp" in compiled.params

    def test_message_text_filter_with_direction(self):
        intent = ListConversationsIntent(
            filters=[MessageTextFilter(text="refund", direction=MessageDirection.inbound)]
        )
        compiled = transpile(intent, today=FIXED_TODAY)
        assert "AND m.direction = ?" in compiled.sql
        assert "inbound" in compiled.params

    def test_awaiting_reply_false_negates_the_clause(self):
        intent = ListConversationsIntent(filters=[AwaitingReplyFilter(value=False)])
        compiled = transpile(intent, today=FIXED_TODAY)
        assert compiled.sql.count("NOT ") >= 1

    def test_no_filters_produces_unconditional_where(self):
        intent = ListConversationsIntent(filters=[])
        compiled = transpile(intent, today=FIXED_TODAY)
        assert "WHERE 1=1" in compiled.sql

    def test_explicit_date_range(self):
        f = DateRangeFilter(
            field=DateField.conversation_created_at,
            from_date=date(2026, 1, 1),
            to_date=date(2026, 1, 31),
        )
        intent = ListConversationsIntent(filters=[f])
        compiled = transpile(intent, today=FIXED_TODAY)
        assert compiled.params[:2] == ("2026-01-01", "2026-02-01")  # exclusive upper bound

    def test_limit_is_bound_as_a_parameter_not_interpolated(self):
        intent = ListConversationsIntent(filters=[], limit=17)
        compiled = transpile(intent, today=FIXED_TODAY)
        assert "LIMIT ?" in compiled.sql
        assert compiled.params[-1] == 17
        assert "17" not in compiled.sql


# --------------------------------------------------------------------------
# Determinism: the whole point of the transpiler
# --------------------------------------------------------------------------


def test_transpile_is_deterministic():
    intent = ListConversationsIntent(
        filters=[TagFilter(label="VIP"), StatusFilter(value=ConversationStatus.open)]
    )
    first = transpile(intent, today=FIXED_TODAY)
    second = transpile(intent, today=FIXED_TODAY)
    assert first.sql == second.sql
    assert first.params == second.params


def test_tag_matching_is_case_insensitive_by_lowercasing_the_bound_param():
    intent = ListConversationsIntent(filters=[TagFilter(label="VIP")])
    compiled = transpile(intent, today=FIXED_TODAY)
    assert compiled.params[0] == "vip"  # lowercased, not the raw "VIP"
