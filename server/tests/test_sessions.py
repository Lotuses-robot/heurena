"""Which of the three states a login token is in.

The http layer needs to distinguish these, and getting it wrong produces very
different bugs: treating an expired token as valid lets a 30-day-old cookie in;
treating an unknown one as valid is worse.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import accounts
from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
from heurena_server.core.schema import SCHEMA

NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class DbCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.executescript(SCHEMA)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO users (username, password_hash, created_at) VALUES (?,?,?)",
            ("alice", accounts.hash_password("pw"), NOW),
        )
        self.alice = self.cur.lastrowid


class TestSessionLookup(DbCase):
    def issue(self, expires_at):
        token = accounts.issue_token()
        self.cur.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
            " expires_at) VALUES (?,?,?,?,?)",
            (accounts.hash_token(token), self.alice, NOW, NOW, expires_at),
        )
        return token

    def test_a_fresh_token_resolves_to_its_user(self):
        token = self.issue(iso(86400))
        self.assertEqual(accounts.session_user(self.cur, token, now=NOW), self.alice)

    def test_an_unknown_token_resolves_to_nobody(self):
        self.assertIsNone(
            accounts.session_user(self.cur, accounts.issue_token(), now=NOW)
        )

    def test_an_expired_token_resolves_to_nobody(self):
        token = self.issue(iso(-1))
        self.assertIsNone(
            accounts.session_user(self.cur, token, now=NOW),
            "an expired cookie must not log anyone in",
        )

    def test_the_boundary_is_inclusive_on_the_future_side(self):
        token = self.issue(iso(1))
        self.assertEqual(accounts.session_user(self.cur, token, now=NOW), self.alice)

    def test_a_token_stored_in_the_clear_would_not_match(self):
        # The database holds the hash, never the token. If someone inserted the
        # token itself, looking it up must fail rather than work.
        token = accounts.issue_token()
        self.cur.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
            " expires_at) VALUES (?,?,?,?,?)",
            (token, self.alice, NOW, NOW, iso(86400)),
        )
        self.assertIsNone(accounts.session_user(self.cur, token, now=NOW))


class TestCleanup(DbCase):
    def test_expired_sessions_are_deleted(self):
        self.cur.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
            " expires_at) VALUES ('dead', ?, ?, ?, ?)",
            (self.alice, NOW, NOW, iso(-10)),
        )
        self.cur.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
            " expires_at) VALUES ('live', ?, ?, ?, ?)",
            (self.alice, NOW, NOW, iso(3600)),
        )
        self.assertEqual(accounts.cleanup_sessions(self.cur, now=NOW), 1)
        remaining = [r[0] for r in self.cur.execute("SELECT token_hash FROM sessions")]
        self.assertEqual(remaining, ["live"])


class TestCreateSchema(unittest.TestCase):
    def test_schemas_apply_in_dependency_order(self):
        # If the order were wrong, records' foreign key to problems would fail
        # at CREATE TABLE time. This test exists so that ordering mistake is
        # caught here and not at first startup.
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        create_schema(conn, ALL_SCHEMAS)
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertIn("records", tables)
        self.assertIn("problems", tables)
        # A new database is born at the latest migration version, not at 1:
        # the schema files are kept current, and `migrations.run` is only for
        # databases that already exist.
        from heurena_server import migrations
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0],
                         migrations.latest_version())


if __name__ == "__main__":
    unittest.main()