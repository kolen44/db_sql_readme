# Cover letter

## What this is

A working NL → intent JSON → SQL → SQLite pipeline for the three example
questions in the brief and their reasonable combinations, plus the
reasoning behind it in [DESIGN.md](DESIGN.md). This letter is the short
version: the specific judgment calls the brief left open, why I made them
the way I did, and where I drew the scope line. `DESIGN.md` has the full
argument, including the alternatives I considered and rejected — this is
a pointer to it, not a duplicate.

## Language

Python. Pydantic gives a typed, self-validating schema for the intent DSL
essentially for free (discriminated unions, enum-constrained fields,
custom cross-field validators), which is most of what makes "SQL
injection is structurally impossible" a checkable property rather than a
claim — see DESIGN.md §2. TypeScript with Zod would have gotten a similar
result; I picked Python because SQLite's stdlib support and the
Anthropic SDK's tool-use ergonomics needed less scaffolding here.

## The four decisions I want to flag explicitly

The brief says to make the call and document it when a constraint is
underspecified. Four places where I did that, each argued in full in
DESIGN.md:

1. **"Unanswered" is not `status`.** It's a derived fact about message
   timestamps (no staff reply after the guest's last message), computed
   in exactly one place, not a value staff manually set. Conflating the
   two would have shipped a feature that quietly lies whenever someone
   forgets to update a status field. → DESIGN.md §3.
2. **Relative dates ("last 7 days," "this month") are symbolic tokens the
   model picks from a closed enum; the actual date arithmetic happens in
   deterministic code, never in the model.** The alternative — telling
   the model today's date and letting it compute a range — reintroduces
   exactly the "untrusted thing becomes the query" problem the whole
   design exists to avoid, one step removed. → DESIGN.md §4.
3. **Cross-table filters (tag presence, message text) compile to
   `EXISTS` subqueries, not joins**, so a conversation with multiple
   matching tags or messages doesn't get double-counted in a result list.
   For a tool whose entire value proposition is "staff can trust the
   number it gives them," a silently-inflated count is worse than a
   missing feature. → DESIGN.md §5.
4. **On an unsupported or ambiguous question, the system declines with an
   explanation rather than guessing.** I biased toward refusal over
   best-effort answers throughout — the validation-retry logic gives the
   model exactly one self-correction attempt before failing cleanly
   (`app/llm.py`), and the system prompt explicitly tells it to decline
   rather than approximate. → DESIGN.md §6.2.

## Scope line, as a product decision

In scope: read-only questions over the three given tables, expressed as
AND-combined filters, covering the brief's three examples and their
natural combinations (e.g. "unanswered whatsapp conversations tagged
vip"). Out of scope, by explicit choice rather than oversight: `OR`
logic between filters, multi-turn clarification dialogue, multi-tenancy
(the schema has no `hotel_id` to enforce it against), and anything
needing data this schema doesn't have. DESIGN.md §6 says what each of
these would cost to add later, because "we left it out" is a different
claim from "we don't know what it would take."

One deliberate scope *addition* beyond the letter of the brief: an
optional NL summarization step over query results (`app/summarize.py`),
because "a JSON array of rows" is a weak answer to a question a busy
staff member asked in plain English, and a product-minded read of the
brief's evaluation criteria ("whether it is genuinely useful to them")
seemed to call for at least a minimal presentation layer. It's a second,
independent LLM call that runs after execution and cannot influence the
SQL — kept structurally separate so it doesn't complicate the safety
argument the rest of the document makes.

## What I'd flag as the first thing to do next

Multi-tenancy. It's the one item in DESIGN.md §6.3 I'd treat as a blocker
rather than a backlog item before this touches real customer data —
cheapest to retrofit now, before there's a second hotel's data already
sitting in one table.

## On the self-review pass

Before treating this as finished, I audited it as if reviewing someone
else's PR rather than re-reading my own reasoning — running the test
suite, inspecting the generated JSON schema the model actually receives,
and deliberately trying to break the read-only DB path and the CLI/API
argument handling. That surfaced real issues, not style nits: a demo
database that would have silently gone stale over time because "now" was
hardcoded at generation instead of tracked at request time; a CLI flag
(`--show-sql`) that could never actually be turned off due to an
argparse default bug; an HTTP error response whose documented shape
didn't match what `HTTPException` actually returns; a dead, unused
`group_by` field on one intent that implied configurability the
transpiler didn't honor; Pydantic silently accepting unknown fields
instead of failing loudly on a malformed model output; and a database
path constructed without URI-encoding, which breaks on paths containing
spaces (a real scenario on Windows). All are fixed, each with a
regression test written to fail before the fix and pass after. Three
remaining limitations I judged worth documenting rather than fixing are
in DESIGN.md §7, with the reasoning for leaving each as-is.
