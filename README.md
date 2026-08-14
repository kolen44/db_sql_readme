# Hotel Conversations — NL → Safe SQL Pipeline

Lets hotel staff ask questions like *"show me unanswered conversations from
the last 7 days"* in plain English, without ever letting a model produce
SQL. See [DESIGN.md](DESIGN.md) for the reasoning behind the architecture
and [COVER_LETTER.md](COVER_LETTER.md) for the judgment calls made on
underspecified parts of the brief.

## Architecture

```
NL question
    │
    ▼
app/llm.py            Claude, forced tool-use → QueryIntentEnvelope (JSON)
    │  (app/intent.py: Pydantic re-validates independently of the API boundary)
    ▼
app/transpiler.py     pure function, intent → (SQL text, bound params)
    │
    ▼
app/db.py             read-only SQLite connection, executes exactly that
    │
    ▼
rows back to the caller (app/pipeline.py ties the three stages together)
```

`app/summarize.py` is an optional, separate LLM call that turns result rows
into a one-line sentence. It runs strictly after execution and cannot
influence the SQL — see its docstring.

## Setup

```
python -m venv .venv
./.venv/Scripts/activate        # Windows; use `source .venv/bin/activate` on macOS/Linux
pip install -r requirements.txt
python -m app.seed data/hotel.db          # builds a seed DB (fixed RNG seed=42, dates anchored to now)
```

Re-running this command regenerates the same *kind* of data (same guests,
messages, tags — fixed RNG seed) but with conversation dates shifted to
whenever you actually ran it, so "last 7 days" stays meaningful no matter
when you demo it. `examples/sample_run.md` uses a separate, fully fixed
snapshot instead (see `scripts/generate_sample_run.py`) so that specific
transcript never changes.

To run questions through the real model, set an API key:

```
export ANTHROPIC_API_KEY=sk-...           # PowerShell: $env:ANTHROPIC_API_KEY = "sk-..."
python -m app.cli "Show me all unanswered conversations from the last 7 days"
python -m app.cli --summarize "How many messages did we send vs receive this month?"
```

No API key? `examples/sample_run.md` has a full transcript (intent → SQL →
rows) for the three example questions from the brief, and the entire test
suite runs without one — see "Testing strategy" below.

An HTTP surface is also available: `uvicorn app.api:app --reload`, then
`POST /query {"question": "..."}`.

## Testing strategy

```
pytest -q      # 64 tests, no network access, no API key required
```

The suite is split deliberately along the pipeline's trust boundary:

- `tests/test_transpiler.py`, `tests/test_intent_validation.py`,
  `tests/test_safety.py` — construct `QueryIntent` objects and raw
  dicts by hand (exactly as validated LLM output would look) and assert on
  exact SQL, exact bound parameters, and exact validation/execution
  failures. These never touch the network. This is what makes "purely
  deterministic, no LLM in the loop" and "SQL injection is structurally
  impossible" checkable claims rather than assertions in a document —
  including tests that feed classic injection payloads through as bound
  values and confirm they're inert, and tests that confirm the read-only
  connection rejects writes at the SQLite driver level, not just in
  application code.
- `tests/test_llm.py` — exercises `app/llm.py`'s contract (valid intent,
  self-correction after an invalid tool call, clean failure) against a
  fake Anthropic client (`tests/fakes.py`), so the retry/validation logic
  is tested without needing a key or paying for API calls.
- `tests/test_pipeline_integration.py` — runs the three example questions
  end-to-end against the real seeded SQLite file, with only the "did the
  model understand the question" step faked. Everything downstream of
  that — validation, transpilation, execution — is the real, unmocked
  code path.
- `tests/test_cli.py`, `tests/test_api.py` — the CLI and HTTP entrypoints,
  with `answer_question` monkeypatched so these test argument parsing and
  response shape, not the pipeline itself (already covered above).

What's intentionally *not* covered by an automated test: whether the real
Claude model reliably produces the right intent for a given phrasing. That
is a model-quality/prompt-quality question, not a correctness-of-the-
pipeline question, and it doesn't belong in a suite that has to run in CI
without a paid API key. `examples/sample_run.md` and manual CLI runs are
the intended way to spot-check that.

## Project layout

```
app/
  intent.py       the Query Intent DSL (Pydantic models) — the only
                   vocabulary the LLM is allowed to speak
  llm.py           NL -> intent, via Claude tool-use with forced schema
                   + one self-correction attempt on validation failure
  transpiler.py    intent -> SQL, pure and deterministic, no LLM calls
  db.py            read-only execution layer, defense-in-depth SQL checks
  seed.py          reproducible seed data generator
  pipeline.py      wires the three stages together
  summarize.py     optional post-execution NL summary (non-safety-critical)
  cli.py, api.py   entrypoints
tests/             see "Testing strategy" above
examples/          sample_run.md — full transcript for the brief's 3 questions
DESIGN.md          the design document
COVER_LETTER.md    reasoning behind decisions the brief left open
```
