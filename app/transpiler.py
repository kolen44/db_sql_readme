"""
Deterministic Query Intent -> SQL transpiler.

Hard rules this module exists to enforce:

1. No LLM involvement, ever. `transpile()` is a pure function: same
   `QueryIntent` + same `today` in, byte-identical `(sql, params)` out. It is
   fully unit-testable with zero network access (see tests/test_transpiler.py).

2. No string ever flows from the intent into SQL as a table/column/keyword.
   Every SQL fragment below is a Python string literal written by a human.
   The only things that vary at runtime are (a) which fixed fragment gets
   concatenated, chosen by matching on closed enums, and (b) parameter
   values bound via '?' placeholders. There is no code path in this file
   that does `f"... {user_value} ..."` for anything that becomes part of
   the SQL text itself.

3. Only SELECT statements can be produced. There is no code path that emits
   INSERT/UPDATE/DELETE/DDL/PRAGMA/ATTACH — those verbs simply don't appear
   anywhere in this module. db.py adds a defense-in-depth check on top of
   this, but the real guarantee is that this generator has no way to emit
   them in the first place.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.intent import (
    AwaitingReplyFilter,
    ChannelFilter,
    DateField,
    DateRangeFilter,
    ListConversationsIntent,
    MessageTextFilter,
    MessageVolumeIntent,
    QueryIntent,
    RelativeRange,
    StatusFilter,
    TagFilter,
)


class UnsupportedIntentError(Exception):
    """Raised for intent shapes this transpiler does not (yet) implement."""


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    params: tuple[object, ...]
    # Human-readable description of the intent, surfaced to the user so
    # they can sanity-check *what was actually asked*, independent of SQL.
    description: str


def escape_like(value: str) -> str:
    """
    Escape LIKE metacharacters in a value that will be wrapped with '%' and
    bound as a parameter. Without this, a guest message containing a literal
    '%' or '_' would corrupt the search, and a user typing "50%" or "_test"
    would get silently wrong results — not a crash, which is worse. We use
    backslash as the escape character and declare it explicitly with
    `ESCAPE '\\'` at every LIKE call site.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def resolve_relative_range(rng: RelativeRange, today: date) -> tuple[date, date]:
    """Pure date math, fully unit-testable against a fixed `today`."""
    if rng is RelativeRange.today:
        return today, today
    if rng is RelativeRange.yesterday:
        y = today - timedelta(days=1)
        return y, y
    if rng is RelativeRange.last_7_days:
        return today - timedelta(days=6), today
    if rng is RelativeRange.last_30_days:
        return today - timedelta(days=29), today
    if rng is RelativeRange.this_month:
        return today.replace(day=1), today
    if rng is RelativeRange.last_month:
        first_of_this_month = today.replace(day=1)
        last_of_prev_month = first_of_this_month - timedelta(days=1)
        first_of_prev_month = last_of_prev_month.replace(day=1)
        return first_of_prev_month, last_of_prev_month
    raise UnsupportedIntentError(f"Unhandled relative range: {rng!r}")


def _date_bounds(f: DateRangeFilter, today: date) -> tuple[str, str]:
    """
    Returns (from_iso, to_iso_exclusive_upper). The upper bound is exclusive
    and one day past `to_date` so that timestamp columns (which carry a
    time-of-day component) aren't accidentally excluded when the range's
    last day has any non-midnight rows — a classic off-by-a-day bug with
    BETWEEN on datetime columns.
    """
    if f.relative is not None:
        start, end = resolve_relative_range(f.relative, today)
    else:
        assert f.from_date is not None and f.to_date is not None
        start, end = f.from_date, f.to_date
    exclusive_end = end + timedelta(days=1)
    return start.isoformat(), exclusive_end.isoformat()


# Column each DateField maps to, per table alias. Fixed dict, not derived
# from any runtime string — this is the "whitelist through a dict, not just
# an enum" belt-and-suspenders layer mentioned in DESIGN.md.
_CONVERSATION_DATE_COLUMN = "c.created_at"
_MESSAGE_DATE_COLUMN = "m.sent_at"


def _compile_awaiting_reply(negate: bool) -> str:
    clause = """(
        EXISTS (SELECT 1 FROM messages m_in
                WHERE m_in.conversation_id = c.id AND m_in.direction = 'inbound')
        AND NOT EXISTS (
            SELECT 1 FROM messages m_out
            WHERE m_out.conversation_id = c.id
              AND m_out.direction = 'outbound'
              AND m_out.sent_at > (
                  SELECT MAX(m_last_in.sent_at) FROM messages m_last_in
                  WHERE m_last_in.conversation_id = c.id
                    AND m_last_in.direction = 'inbound'
              )
        )
    )"""
    return f"NOT {clause}" if negate else clause


def _compile_conversation_filter(
    f, today: date, params: list[object]
) -> str | None:
    """
    Compiles one filter into a WHERE-clause fragment for a
    list_conversations query. Returns None for filters that don't apply at
    the conversations scope (there are none currently, but this keeps the
    dispatcher exhaustive-by-construction as new filter types are added).
    """
    if isinstance(f, StatusFilter):
        params.append(f.value.value)
        return "c.status = ?"

    if isinstance(f, ChannelFilter):
        params.append(f.value.value)
        return "c.channel = ?"

    if isinstance(f, AwaitingReplyFilter):
        return _compile_awaiting_reply(negate=not f.value)

    if isinstance(f, TagFilter):
        params.append(f.label.lower())
        return (
            "EXISTS (SELECT 1 FROM tags t "
            "WHERE t.conversation_id = c.id AND LOWER(t.label) = ?)"
        )

    if isinstance(f, MessageTextFilter):
        pattern = f"%{escape_like(f.text)}%"
        if f.direction is not None:
            params.append(pattern)
            params.append(f.direction.value)
            return (
                "EXISTS (SELECT 1 FROM messages m "
                "WHERE m.conversation_id = c.id AND m.body LIKE ? ESCAPE '\\' "
                "AND m.direction = ?)"
            )
        params.append(pattern)
        return (
            "EXISTS (SELECT 1 FROM messages m "
            "WHERE m.conversation_id = c.id AND m.body LIKE ? ESCAPE '\\')"
        )

    if isinstance(f, DateRangeFilter):
        start, end = _date_bounds(f, today)
        if f.field is DateField.conversation_created_at:
            params.append(start)
            params.append(end)
            return f"{_CONVERSATION_DATE_COLUMN} >= ? AND {_CONVERSATION_DATE_COLUMN} < ?"
        # message_sent_at scoped to a conversations query -> "conversations
        # that have at least one message in this window".
        params.append(start)
        params.append(end)
        return (
            "EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id "
            f"AND {_MESSAGE_DATE_COLUMN} >= ? AND {_MESSAGE_DATE_COLUMN} < ?)"
        )

    raise UnsupportedIntentError(f"Unhandled filter type: {type(f).__name__}")


_LIST_CONVERSATIONS_ORDER = {
    "created_at_desc": "c.created_at DESC",
    "created_at_asc": "c.created_at ASC",
}


def _compile_list_conversations(
    intent: ListConversationsIntent, today: date
) -> CompiledQuery:
    params: list[object] = []
    clauses = [
        _compile_conversation_filter(f, today, params) for f in intent.filters
    ]
    where_sql = " AND ".join(clauses) if clauses else "1=1"
    order_sql = _LIST_CONVERSATIONS_ORDER[intent.order_by]

    sql = (
        "SELECT c.id, c.guest_name, c.channel, c.created_at, c.status "
        "FROM conversations c "
        f"WHERE {where_sql} "
        f"ORDER BY {order_sql} "
        "LIMIT ?"
    )
    params.append(intent.limit)

    description = (
        f"List conversations matching {len(intent.filters)} filter(s), "
        f"ordered by {intent.order_by}, limited to {intent.limit} rows."
    )
    return CompiledQuery(sql=sql, params=tuple(params), description=description)


def _compile_message_volume(
    intent: MessageVolumeIntent, today: date
) -> CompiledQuery:
    params: list[object] = []
    where_sql = "1=1"
    if intent.date_filter is not None:
        start, end = _date_bounds(intent.date_filter, today)
        where_sql = "sent_at >= ? AND sent_at < ?"
        params.extend([start, end])

    sql = (
        "SELECT direction, COUNT(*) AS message_count "
        "FROM messages "
        f"WHERE {where_sql} "
        "GROUP BY direction"
    )
    description = "Count messages grouped by direction"
    if intent.date_filter is not None:
        description += " within the requested date range"
    return CompiledQuery(sql=sql, params=tuple(params), description=description + ".")


def transpile(intent: QueryIntent, today: date | None = None) -> CompiledQuery:
    """
    The single entry point external callers should use. `today` defaults to
    the real current date but tests always pass a fixed value so results
    are reproducible.
    """
    today = today or date.today()

    if isinstance(intent, ListConversationsIntent):
        return _compile_list_conversations(intent, today)
    if isinstance(intent, MessageVolumeIntent):
        return _compile_message_volume(intent, today)

    raise UnsupportedIntentError(f"Unhandled intent type: {type(intent).__name__}")
