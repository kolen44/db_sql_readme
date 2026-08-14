"""
Tests for the two execution-layer safety mechanisms in app/db.py, kept
separate from transpiler tests because these exercise a different layer:
"what if the SQL text were bad anyway" and "what if the connection were
asked to mutate data".
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

import pytest

from app.db import UnsafeQueryError, execute_readonly, readonly_connection
from app.seed import FIXTURE_NOW, build_database


@pytest.fixture()
def seeded_db(tmp_path):
    path = tmp_path / "hotel.db"
    build_database(path, seed=1, filler_count=5, now=FIXTURE_NOW)
    return path


class TestSeedDataFreshness:
    def test_default_seed_anchors_to_real_current_time_not_a_hardcoded_date(self, tmp_path):
        # Regression test: build_database() used to hardcode `now` to a
        # fixed past date, so a freshly-regenerated demo database would
        # silently drift out of range of "the last 7 days" the longer
        # after that date it was actually run. The default must track
        # wall-clock time; only callers that explicitly pass `now=` (tests,
        # sample_run generation) get a fixed anchor.
        path = tmp_path / "hotel.db"
        build_database(path, seed=1, filler_count=3)
        conn = sqlite3.connect(path)
        try:
            newest = conn.execute("SELECT MAX(created_at) FROM conversations").fetchone()[0]
        finally:
            conn.close()
        newest_date = datetime.fromisoformat(newest).date()
        # Loose bound: this only needs to catch "anchored to a hardcoded
        # date" (which would be off by months/years), not pin down the
        # exact hour-of-day jitter the generator applies.
        assert abs((date.today() - newest_date).days) <= 2


class TestReadOnlyConnection:
    def test_select_works(self, seeded_db):
        rows = execute_readonly(seeded_db, "SELECT COUNT(*) AS n FROM conversations", ())
        assert rows[0]["n"] > 0

    def test_missing_database_file_fails_loudly_instead_of_creating_one(self, tmp_path):
        # mode=ro refuses to create a new file, so a wrong/typo'd path
        # fails immediately and audibly rather than silently opening an
        # empty database and returning zero rows for every question.
        missing = tmp_path / "does_not_exist.db"
        with pytest.raises(sqlite3.OperationalError):
            execute_readonly(missing, "SELECT 1", ())

    def test_path_with_spaces_and_special_characters_is_handled(self, tmp_path):
        # URI-based sqlite connections need reserved characters percent-
        # encoded; a naive f"file:{path}" breaks for paths containing
        # spaces (common on Windows: "C:/Users/Jane Doe/...").
        odd_dir = tmp_path / "dir with spaces & stuff #2"
        odd_dir.mkdir()
        path = odd_dir / "hotel.db"
        build_database(path, seed=1, filler_count=3, now=FIXTURE_NOW)
        rows = execute_readonly(path, "SELECT COUNT(*) AS n FROM conversations", ())
        assert rows[0]["n"] > 0

    def test_insert_is_rejected_at_the_driver_level(self, seeded_db):
        with readonly_connection(seeded_db) as conn:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO conversations (guest_name, channel, created_at, status) "
                    "VALUES ('x', 'email', '2026-01-01T00:00:00', 'open')"
                )

    def test_delete_is_rejected_at_the_driver_level(self, seeded_db):
        with readonly_connection(seeded_db) as conn:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM conversations")


class TestStaticSqlSafetyCheck:
    def test_non_select_is_rejected_before_reaching_sqlite(self, seeded_db):
        with pytest.raises(UnsafeQueryError):
            execute_readonly(seeded_db, "DELETE FROM conversations", ())

    def test_statement_chaining_is_rejected(self, seeded_db):
        with pytest.raises(UnsafeQueryError):
            execute_readonly(
                seeded_db,
                "SELECT * FROM conversations; DROP TABLE conversations;",
                (),
            )

    def test_forbidden_keyword_is_rejected_even_inside_a_select_shaped_string(self, seeded_db):
        with pytest.raises(UnsafeQueryError):
            execute_readonly(seeded_db, "SELECT * FROM conversations WHERE 1=1; PRAGMA writable_schema=1", ())

    @pytest.mark.parametrize("payload", [
        "1' OR '1'='1",
        "'; DROP TABLE conversations; --",
        "%' UNION SELECT sql FROM sqlite_master --",
    ])
    def test_classic_injection_payloads_are_inert_as_bound_parameters(self, seeded_db, payload):
        # Values are always bound, never concatenated -> these strings are
        # just data. A conversation matching a guest literally named this
        # string would be the only way to get a hit; here, none does.
        rows = execute_readonly(
            seeded_db, "SELECT * FROM conversations WHERE guest_name = ?", (payload,)
        )
        assert rows == []
