"""
Execution layer. Two independent safety mechanisms stack here on top of the
transpiler's structural guarantee (see transpiler.py docstring):

1. The connection itself is opened read-only at the OS/SQLite level
   (`mode=ro` URI). Even a transpiler bug that somehow produced a mutating
   statement would fail at the driver level, not just get caught by a
   string check.

2. `_assert_safe_select` is a defense-in-depth static check on the SQL text
   before it's ever passed to sqlite3. It is NOT the primary defense — the
   primary defense is that transpiler.py has no code path capable of
   emitting anything but a single SELECT. This check exists for the same
   reason seatbelts exist in cars with airbags: cheap, independent, catches
   the case where the first mechanism has a bug.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|"
    r"PRAGMA|VACUUM|REINDEX|TRIGGER)\b",
    re.IGNORECASE,
)


class UnsafeQueryError(Exception):
    """Raised if generated SQL fails the pre-execution safety check."""


def _assert_safe_select(sql: str) -> None:
    stripped = sql.strip()
    if not stripped.upper().startswith("SELECT"):
        raise UnsafeQueryError("Generated SQL must start with SELECT")
    if ";" in stripped:
        raise UnsafeQueryError("Generated SQL must not contain statement separators")
    if _FORBIDDEN_KEYWORDS.search(stripped):
        raise UnsafeQueryError("Generated SQL contains a forbidden keyword")


@contextmanager
def readonly_connection(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    # sqlite3's URI mode requires reserved characters to be percent-encoded
    # in the path component. Without this, a path containing a space, '#',
    # or '?' (e.g. Windows profile directories like "C:/Users/Jane Doe/...")
    # gets mis-parsed by SQLite's URI parser — not rejected, silently
    # truncated at the special character, which can point the "read-only"
    # connection at the wrong file entirely (see
    # tests/test_safety.py::test_path_with_spaces_and_special_characters_is_handled).
    # ':' and '/' are left unescaped: '/' is the path separator and ':'
    # appears unescaped in SQLite's own documented Windows URI examples
    # (drive letters, e.g. "file:C:/...").
    posix_path = Path(db_path).resolve().as_posix()
    uri = f"file:{quote(posix_path, safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        conn.close()


def execute_readonly(
    db_path: str | Path, sql: str, params: tuple[object, ...]
) -> list[sqlite3.Row]:
    _assert_safe_select(sql)
    with readonly_connection(db_path) as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall()
