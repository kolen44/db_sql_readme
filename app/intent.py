"""
The Query Intent DSL.

This is the ONLY interface between the LLM and the database. The LLM never
sees or produces SQL — it produces instances of the models below, and every
field that could influence SQL *structure* (table/column choice, operators,
which subquery shape to use) is a closed enum, not a free string. Free-form
strings from the LLM (tag labels, search text) are only ever allowed in
positions that the transpiler treats as bound parameters, never as identifiers
or raw SQL fragments.

This separation is what makes "SQL injection is structurally impossible" a
property of the type system rather than a promise about code review: a
`QueryIntent` that fails to construct is not a query, full stop. See
DESIGN.md section "The intent DSL" for why this shape was chosen over
alternatives (e.g. validating LLM-authored SQL against an AST allowlist).
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    """
    Base for every intent/filter model. `extra="forbid"` matters more here
    than in typical API models: if the model hallucinates a field name (a
    typo, an old field name, a parameter it half-remembers from a
    different tool), the default Pydantic behavior is to silently drop it
    and validate the rest — which means a mistake like `{"limit_count":
    10}` instead of `{"limit": 10}` would silently fall back to the
    default limit instead of failing loudly. Silent wrong-defaults are
    exactly the failure mode this pipeline exists to avoid; forbidding
    extra fields turns that into a validation error, which routes through
    app/llm.py's one-shot self-correction instead of shipping a quietly
    wrong query.
    """

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# Enums mirroring the schema's closed vocabularies. Any value not in these
# enums is rejected by Pydantic before the transpiler ever sees it.
# --------------------------------------------------------------------------


class Channel(str, Enum):
    whatsapp = "whatsapp"
    email = "email"
    sms = "sms"
    web_chat = "web_chat"
    phone = "phone"


class ConversationStatus(str, Enum):
    open = "open"
    pending = "pending"
    closed = "closed"


class MessageDirection(str, Enum):
    inbound = "inbound"   # guest -> hotel
    outbound = "outbound"  # hotel -> guest


class RelativeRange(str, Enum):
    """
    Symbolic time windows. The LLM picks one of these tokens; it never
    computes a date. Concrete boundaries are resolved deterministically in
    transpiler.py against a `today` value supplied by the caller (not by the
    model). This keeps date math out of the LLM entirely — see DESIGN.md,
    "Why relative dates are resolved by the transpiler, not the LLM".
    """

    today = "today"
    yesterday = "yesterday"
    last_7_days = "last_7_days"
    last_30_days = "last_30_days"
    this_month = "this_month"
    last_month = "last_month"


class DateField(str, Enum):
    conversation_created_at = "conversation_created_at"
    message_sent_at = "message_sent_at"


# --------------------------------------------------------------------------
# Filters. Each has a literal `type` discriminator. A ListConversations
# query ANDs together a list of these; the transpiler decides per-type
# whether a filter becomes a direct WHERE clause on `conversations` or a
# correlated EXISTS/NOT EXISTS subquery against `messages`/`tags`.
#
# Deliberately out of scope for v1: OR between filters, and negation other
# than the built-in `awaiting_reply`/`NOT EXISTS` case. See DESIGN.md scope
# section for why, and what it would take to add.
# --------------------------------------------------------------------------


class DateRangeFilter(StrictModel):
    type: Literal["date_range"] = "date_range"
    field: DateField
    relative: RelativeRange | None = None
    from_date: date | None = None
    to_date: date | None = None

    @model_validator(mode="after")
    def _exactly_one_range_form(self) -> "DateRangeFilter":
        has_relative = self.relative is not None
        has_absolute = self.from_date is not None or self.to_date is not None
        if has_relative and has_absolute:
            raise ValueError(
                "date_range filter must use either 'relative' or "
                "'from_date'/'to_date', not both"
            )
        if not has_relative and not has_absolute:
            raise ValueError(
                "date_range filter requires 'relative' or an explicit "
                "'from_date'/'to_date' range"
            )
        if has_absolute and (self.from_date is None or self.to_date is None):
            raise ValueError(
                "explicit date ranges require both 'from_date' and 'to_date'"
            )
        if has_absolute and self.from_date > self.to_date:  # type: ignore[operator]
            raise ValueError("'from_date' must not be after 'to_date'")
        return self


class StatusFilter(StrictModel):
    type: Literal["status_equals"] = "status_equals"
    value: ConversationStatus


class ChannelFilter(StrictModel):
    type: Literal["channel_equals"] = "channel_equals"
    value: Channel


class AwaitingReplyFilter(StrictModel):
    """
    'Unanswered' is not a column — it's a derived state. A conversation is
    awaiting reply when it has at least one guest (inbound) message and no
    staff (outbound) message was sent after the most recent inbound one.
    The definition lives once, in transpiler.py, not in every place someone
    might reimplement "unanswered". See DESIGN.md, "What 'unanswered' means".
    """

    type: Literal["awaiting_reply"] = "awaiting_reply"
    value: bool = True


class TagFilter(StrictModel):
    type: Literal["has_tag"] = "has_tag"
    label: str = Field(min_length=1, max_length=64)

    @field_validator("label", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        # Stripped *before* min_length is checked, so a whitespace-only
        # label (e.g. the model emitting " ") is correctly rejected rather
        # than silently becoming a no-op filter that matches nothing.
        return value.strip() if isinstance(value, str) else value


class MessageTextFilter(StrictModel):
    """
    Free-text search over message bodies. `text` is user-authored content
    but it is ALWAYS bound as a query parameter, never concatenated into
    SQL — see transpiler.escape_like for wildcard-character handling, which
    matters because LIKE treats '%' and '_' as operators even inside a
    bound parameter.
    """

    type: Literal["message_contains"] = "message_contains"
    text: str = Field(min_length=1, max_length=200)
    direction: MessageDirection | None = None

    @field_validator("text", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


Filter = Annotated[
    Union[
        DateRangeFilter,
        StatusFilter,
        ChannelFilter,
        AwaitingReplyFilter,
        TagFilter,
        MessageTextFilter,
    ],
    Field(discriminator="type"),
]


# --------------------------------------------------------------------------
# Top-level query shapes. Adding a new "kind of question" means adding a new
# member to this union, not widening an existing one — each shape maps to
# exactly one hand-written SQL template in transpiler.py.
# --------------------------------------------------------------------------


class ListConversationsIntent(StrictModel):
    """Answers "show me / find conversations where ..." questions."""

    query_type: Literal["list_conversations"] = "list_conversations"
    filters: list[Filter] = Field(default_factory=list, max_length=6)
    order_by: Literal["created_at_desc", "created_at_asc"] = "created_at_desc"
    limit: int = Field(default=50, ge=1, le=200)


class MessageVolumeIntent(StrictModel):
    """
    Answers "how many messages did we send vs receive" questions. Always
    grouped by direction — that's the only breakdown this schema's data
    supports, so unlike ListConversationsIntent there's no `group_by`
    field pretending to be configurable when the transpiler only ever
    implements one grouping. Add the field back if and when a second
    grouping (e.g. by channel) is actually implemented.
    """

    query_type: Literal["message_volume"] = "message_volume"
    date_filter: DateRangeFilter | None = None


QueryIntent = Annotated[
    Union[ListConversationsIntent, MessageVolumeIntent],
    Field(discriminator="query_type"),
]


class QueryIntentEnvelope(StrictModel):
    """Wrapper so the union has a single top-level schema for tool-use."""

    intent: QueryIntent
