# Design document: NL → Safe SQL execution pipeline

## 1. What "safe" has to mean here

The brief's constraint is "the LLM must never produce raw SQL; SQL
injection must be structurally impossible." It's tempting to read that as
a parameterized-queries problem and stop there. It isn't. The attacker
model that matters for this feature isn't a guest typing `'; DROP TABLE
guests;--` into a chat box — guests don't talk to this system. The
realistic failure mode is a well-behaved model, on a bad day, producing a
*structurally* wrong query: the wrong table, a filter on a column that
doesn't exist, an unbounded result set, a search pattern with an
unescaped wildcard that silently returns the wrong rows instead of erroring.
None of that is "injection" in the classic sense, and none of it is fixed
by binding parameters. It's fixed by removing the model's ability to
choose SQL *structure* at all.

That reframing drove the one design decision everything else follows
from, covered in §2. Sections 3–5 cover three specific judgment calls the
brief left open. §6 covers what got sacrificed to keep this scoped, and
what a hotel product team would actually need before this could ship.

## 2. The intent DSL, and what it was chosen over

**Chosen approach:** the LLM only ever produces an instance of a closed
Pydantic model (`app/intent.py`) — a small typed AST, not a serialization
of SQL. Every field that could affect query *structure* (which table,
which column, which operator, which subquery shape) is a fixed enum or a
`Literal` discriminator. The only free-form strings the model can produce
are *data* — a search phrase, a tag label — and those only ever flow into
the transpiler through parameter binding, never through string
concatenation. A `QueryIntent` that fails to construct isn't a rejected
query, it's not a query: there's no partially-built SQL sitting around to
accidentally execute.

I considered two real alternatives before landing here, and want to give
them their actual due rather than strawman them:

**Alternative A — let the model write SQL, validate the AST.** Have the
model emit real SQL, parse it with a SQL-aware library (e.g. `sqlglot`),
and reject anything whose parsed AST references a table/column outside an
allowlist, contains a non-`SELECT` node, etc. This is a legitimate,
production-used pattern and it's *more expressive* than a custom DSL —
the model can express joins, subqueries, and aggregations that a hand-
rolled intent schema hasn't anticipated yet, without a code change.

I didn't choose it for two reasons, one about reliability and one about
verification cost. Reliability: constrained tool-calling against a small
JSON schema is a much easier target for a model to hit correctly than
free-form SQL against three tables' worth of join semantics — the failure
mode isn't malice, it's the model getting the SQL almost-but-not-quite
right (wrong join direction, forgetting `DISTINCT` and silently
duplicating rows, a subtly wrong date comparison) in a way that a
structural AST check doesn't catch because the SQL is *valid*, just
wrong. Verification cost: "the AST doesn't contain a forbidden node" is a
much weaker guarantee than "this code has no branch that can emit a
forbidden node," and proving the former correct means keeping the
allowlist in sync with the full grammar `sqlglot` accepts — a bigger,
slower-moving surface than a Pydantic model I own. The DSL approach makes
the safety property something a unit test can demonstrate in isolation
(see `tests/test_safety.py`); the AST-validation approach makes it
something you have to trust a third-party parser's coverage for.

**Alternative B — restrict via database permissions alone** (a read-only
DB role or replica, no query-shape restriction at all). This is necessary
regardless — it's layer 5 of §2.1 below — but insufficient alone. A
read-only grant stops writes; it does nothing about a query that joins
tables in a way that returns far more rows than intended, references a
column that doesn't exist (an error, at best, surfaced to a confused
staff member with no context), or leaks a column that shouldn't be
staff-facing (there is no such column in this schema today, but there
will be one eventually — see §6). Permissions and structural constraints
solve different problems; you want both, and only one of them needs the
model to be smart.

**What this costs:** the DSL is strictly less expressive than SQL. It
supports exactly the query shapes I anticipated (§3–5, plus the
combinations the tests exercise) and nothing else. A question requiring
`OR` across filters, a join to a table this schema doesn't have yet, or a
metric this DSL has no concept of (median response time, say) gets a
clean "I can't answer that" (§6), not a best-effort wrong answer — but
also not an answer at all. Extending coverage means a developer adding a
new filter type or intent shape in `app/intent.py` and a matching branch
in `app/transpiler.py`, not the system learning it. I think this is the
right trade for a v1 that has to be trustworthy on day one; §6.3 says
what I'd change if the query vocabulary needed to grow quickly.

### 2.1 Defense in depth

Five independent layers, in the order a request passes through them, each
catching a different failure mode:

1. **Forced tool-use schema** — the Anthropic API itself constrains the
   model's output to the JSON schema at generation time. This is a
   real constraint, not a formality, but it's an API behavior I don't
   control and won't blindly trust as the *only* gate (model/SDK versions
   change).
2. **Independent Pydantic validation** (`app/intent.py`) — re-validates
   server-side regardless of what the API boundary already enforced. This
   is the actual gate; layer 1 is a helpful reduction in how often it
   rejects, not a substitute for it.
3. **The transpiler has no code path for anything but `SELECT`**
   (`app/transpiler.py`) — not "the transpiler checks for mutations," but
   "the word `INSERT` does not appear as an output anywhere in this
   file's logic."
4. **Parameter binding + explicit `LIKE` escaping** — every value is
   bound via `?`, and free-text search additionally escapes `%`/`_`/`\`
   before binding (`escape_like`), because an unescaped wildcard in a
   *bound* parameter still corrupts a `LIKE` match — this is a
   correctness bug, not a classic injection, but it's the kind of thing
   that erodes staff trust in a wrong-but-silent way, which is worse than
   a crash.
5. **Read-only SQLite connection** (`mode=ro` at the driver level) plus a
   final static check (starts with `SELECT`, no `;`, no DDL/DML keywords)
   — belt-and-suspenders for the case where layers 2–3 have a bug I
   haven't found. This layer is explicitly *not* where I want the main
   safety argument to rest — regex-over-generated-SQL is a weak primary
   defense — but it's a cheap independent check.

If any single layer had a bug, at least one of the others is unrelated
enough in mechanism to still hold. `tests/test_safety.py` exercises
layers 4–5 directly (classic injection payloads as bound values, write
attempts against the read-only connection); `tests/test_intent_validation.py`
exercises layer 2 with inputs simulating a misbehaving model.

## 3. What "unanswered" means

The schema gives `conversations.status`, and the brief's example says
"unanswered conversations." These are not the same concept, and treating
them as the same would produce a feature that lies to staff.

`status` (open/pending/closed) is a lifecycle field staff set — it
reflects a human's assessment of a case, not the mechanical fact of
whether the last message came from the guest. A conversation can sit
`open` for a week without anyone touching it (unanswered) or be `open`
because staff replied ten minutes ago and are waiting on the guest
(answered). Neither state is discoverable from `status` alone.

I defined "unanswered" / "awaiting reply" as a derived predicate: a
conversation has at least one inbound message, and no outbound message
was sent after the most recent inbound one (`app/transpiler.py`,
`_compile_awaiting_reply`). This is the one place that definition lives —
every question that needs it goes through the same `awaiting_reply`
filter, not a re-implementation. The alternative — adding a literal
`'unanswered'` value to the `status` enum — was tempting for its
simplicity, but it would mean staff *manually maintaining* a field that
should be mechanically true or false from message timestamps, and it
would drift the moment someone forgets to update it. `app/seed.py`
deliberately assigns `status` independently of reply timing, so the
seeded data itself proves the two concepts are genuinely different rather
than accidentally correlated.

## 4. Why relative dates are resolved by the transpiler, not the model

"Last 7 days" needs a concrete boundary to become SQL. The tempting
shortcut is to give the model today's date in the system prompt and let
it compute `from`/`to` itself. I didn't do this, for a determinism reason
that's specific to this brief, not date-math paranoia in general: this
system's core selling point is "the LLM never produces the thing that
gets executed" — if the model is doing arithmetic that ends up as a query
boundary, the *result* of that arithmetic is exactly as untrusted as SQL
would have been, just one indirection removed. It also reintroduces
exactly the class of "confidently, silently wrong" failure the schema
constraint is trying to eliminate (off-by-one on month boundaries,
timezone confusion, treating "this month" as calendar vs. rolling-30).

Instead, `RelativeRange` (`app/intent.py`) is a closed enum of symbolic
tokens — `last_7_days`, `this_month`, etc. The model's only job is
classifying *which* window the user meant; `resolve_relative_range`
(`app/transpiler.py`) is pure, deterministic date arithmetic, unit-tested
against fixed dates including a year-boundary case
(`test_last_month_across_year_boundary`). A useful side effect: the model
needs no notion of "now" injected into its prompt at all, which removes a
whole category of staleness/timezone bugs from the LLM layer entirely.

The cost: the system can express exactly the relative windows enumerated
in `RelativeRange`, plus arbitrary explicit `from_date`/`to_date` ranges
for anything else ("since March 3rd"). "The last two Tuesdays" has no
representation and would fall out at validation as an unsupported query,
correctly, rather than being guessed at.

## 5. `EXISTS` over `JOIN` for cross-table filters

"Complaint-tagged conversations mentioning breakfast" filters
`conversations` by conditions that live in `tags` and `messages`. The
naive transpiler joins all three tables and adds `WHERE` clauses. I didn't
do that: a conversation with three messages mentioning "breakfast" would
join into three duplicate rows, and staff would see a triple-counted
conversation for a report where miscounting is the one thing that erodes
trust fastest. `DISTINCT` patches the symptom but not the underlying
issue if a later filter needs `COUNT` or similar. Every cross-table filter
instead compiles to a correlated `EXISTS`/`NOT EXISTS` subquery
(`_compile_conversation_filter`), which asks "does a matching row exist"
without ever multiplying the outer row. This is a few more lines of SQL
per filter than a join and is very slightly more expensive at scale;
here, correctness of the count is worth more than either. If a future
question needs an aggregate *over* the related rows themselves (e.g.
"conversations with more than 3 complaint tags," not just "at least
one"), that's an explicit new intent shape, not a generalization of this
one — flagged in §6.3.

## 6. Scope

### 6.1 What's in

Read-only questions expressible as: a set of AND-combined filters (status,
channel, tag presence, message text search, awaiting-reply, relative or
explicit date range) over conversations, or a message-volume breakdown by
direction over a date range. This covers all three example questions and
their reasonable variations (combining filters the brief didn't
explicitly combine, e.g. "unanswered whatsapp conversations tagged vip").

### 6.2 What's out, and what a user meets at the edge

- **`OR` / negation beyond `awaiting_reply`.** Filters are a flat AND
  list. "Complaints or billing issues" isn't expressible. At the edge:
  the model either declines and explains why, or (if it tries anyway) the
  intent still validates as an AND of whatever it emitted and returns a
  narrower — not wrong, just narrower — result. I chose to accept the
  narrower-result risk over adding boolean-tree complexity for v1; §6.3
  has the cost of undoing that.
- **Anything needing a table this schema doesn't have** — no guest
  profiles, no room/reservation data, no staff identity. "Which staff
  member is slowest to respond?" has no representation and fails
  validation cleanly.
- **Multi-turn clarification.** If a question is ambiguous, today's
  behavior is: the model does its best-effort single-shot classification,
  or declines. There's no "did you mean X or Y?" round trip. For a
  staff tool this matters — a wrong guess presented confidently is worse
  than a visible refusal — which is why I biased the system prompt and
  the validation-failure path (`app/llm.py`) toward declining over
  guessing, rather than toward maximizing answer rate.
- **Multi-tenancy.** The given schema has no `hotel_id`, so none is
  enforced. This is the one omission I'd treat as a blocker before this
  touches real customer data, not a nice-to-have — see §6.3.
- **Result pagination.** `limit` is capped at 200 server-side
  regardless of what's requested (`ListConversationsIntent.limit`), which
  bounds worst-case payload size for a "time-pressured staff member," but
  there's no cursor for "show me the next 50."
- **Write operations, auth, and rate limiting.** Out of scope by the
  brief itself; `app/api.py`'s docstring flags these explicitly so they
  aren't mistaken for oversights.
- **Answer summarization** (turning rows into a sentence) exists
  (`app/summarize.py`) but is explicitly outside the trust boundary this
  document argues for — it's a second, independent LLM call over
  already-fetched rows that cannot affect which SQL ran. It's included
  because raw JSON rows are a weak answer to "how many messages did we
  get this month," and a real product needs *some* presentation layer;
  it's kept structurally separate so the safety argument in §2 doesn't
  have to account for it.

### 6.3 What changing course later would cost

- **Adding `OR`/boolean trees:** `filters: list[Filter]` becomes a small
  recursive `AND`/`OR`/`NOT` node type wrapping the existing leaf filters.
  The leaf filters and their SQL fragments don't change; the transpiler's
  dispatch becomes recursive. Contained, but touches the schema every
  existing intent uses, so it's a coordinated change, not an additive one.
- **Multi-tenancy:** cheapest if done now, before there's a second
  tenant's data to retrofit around. The natural shape is a `hotel_id`
  parameter threaded through `transpile()` from the authenticated
  session (never from the LLM or the intent JSON) and injected into every
  query the same way `LIMIT` is today — structurally guaranteed, not an
  app-logic check that some future code path could forget.
- **New question shapes** (e.g. response-time metrics) are additive: a
  new `QueryIntent` union member plus a new transpiler branch, following
  the pattern `MessageVolumeIntent` already establishes. This is the
  cheap direction — it's why the DSL is a union of shapes rather than one
  maximally general query object.

## 7. Known limitations worth stating plainly

Three specific ones, because "it has limitations" is vacuous without
naming them:

- **`awaiting_reply` is a mechanical definition, not a semantic one.** A
  conversation where the guest's last message was "thanks, all good!"
  counts as awaiting reply, the same as one where they asked an urgent
  question that never got answered — the implementation has no way to
  tell those apart, because it only looks at message *order*, not
  content. I chose this deliberately (§3) on the reasoning that
  over-surfacing is safer than a smarter heuristic that risks silently
  hiding a real unanswered question, but it does mean the filter will
  produce results a human would call false positives. Distinguishing
  them would require classifying message *content*, which is a
  materially bigger feature — likely its own model call per message —
  not a transpiler change.
- **Filters on different tables don't have to agree on which row
  satisfied them.** `has_tag('complaint')` and `message_contains('breakfast')`
  are independent `EXISTS` subqueries (§5, for good reason — avoiding
  join fan-out). One consequence: "conversations tagged complaint where
  a message mentions breakfast" and "conversations tagged complaint where
  *some* message mentions breakfast and it doesn't have to be the same
  message as anything else" are the same query here, because there's
  nothing else to correlate against in this brief's three example
  questions. It would become a real gap for a question like "a message
  that both mentions breakfast *and* was sent this week" if "sent this
  week" needed to describe the *same* message as the text match rather
  than any message in the conversation — that would need the two
  conditions folded into one correlated subquery instead of two
  independent ones, which the current filter-list shape doesn't express.
  No such example exists in today's three questions, so I didn't build
  for it, but it's the first thing to check before trusting a compound
  filter answer literally.
- **The tool-use JSON schema (`app/llm.py`'s `_tool_schema()`) uses
  `oneOf` + an OpenAPI-style `discriminator` + `$ref`/`$defs`** — Pydantic's
  natural rendering of a nested discriminated union. This is valid JSON
  Schema and Anthropic's tool-use accepts it, but I have not verified
  against a live model that a *deeply* nested union like this one
  degrades gracefully vs. a flatter schema in terms of how reliably the
  model fills it in correctly — I don't have a paid API key in this
  environment to run that check, and it's exactly the kind of thing
  `examples/sample_run.md`'s disclaimer (§ Testing strategy) flags as
  untested. If real-world use showed degraded reliability, the fix would
  be flattening the filter union (e.g. one filter object with all
  possible fields optional, instead of six distinct shapes) at the cost
  of losing per-filter-type field validation.
