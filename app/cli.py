"""
Command-line entrypoint for demoing and manually exercising the pipeline.

    python -m app.cli "Show me all unanswered conversations from the last 7 days"
    python -m app.cli --summarize "How many messages did we send vs receive this month?"
"""

from __future__ import annotations

import argparse
import json
import sys

from app.llm import UnsupportedQueryError
from app.pipeline import answer_question


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask a question about guest conversations.")
    parser.add_argument("question", help="Natural-language question")
    parser.add_argument("--db", default="data/hotel.db", help="Path to the SQLite database")
    parser.add_argument(
        "--summarize", action="store_true",
        help="Also generate a one-line natural-language answer (extra LLM call)",
    )
    parser.add_argument(
        "--hide-sql", action="store_true",
        help="Don't print the generated intent and SQL (shown by default, for transparency)",
    )
    args = parser.parse_args(argv)

    try:
        result = answer_question(args.question, db_path=args.db)
    except UnsupportedQueryError as exc:
        print(f"Could not answer this question: {exc}", file=sys.stderr)
        return 1

    if not args.hide_sql:
        print("--- Query intent (what the LLM produced) ---")
        print(result.intent.model_dump_json(indent=2))
        print("\n--- Generated SQL (what the transpiler produced) ---")
        print(result.compiled.sql)
        print(f"params: {result.compiled.params}\n")

    print(f"--- Results ({len(result.rows)} row(s)) ---")
    print(json.dumps(result.rows_as_dicts(), indent=2, ensure_ascii=False))

    if args.summarize:
        from app.summarize import summarize_result

        print("\n--- Summary ---")
        print(summarize_result(result))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
