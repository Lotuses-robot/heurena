"""Is a sandbox actually connected?

A sandbox reaches out; the server never connects to it. So "online" can only
mean "it polled recently" -- there is nothing else to observe. The column for
this (`sandboxes.last_poll_at`) existed from the start but was never written,
which made the question unanswerable; these tests pin that it is now written
and that the answer has the shape an operator needs.

The threshold matters more than it looks. A sandbox polls every 0.2 s when
idle and holds each request for 30 s, so a healthy one touches the row at
least once every 30 seconds. Anything much larger than that would call a dead
sandbox alive.
"""

import sqlite3
import unittest

from heurena_server.core import accounts, db
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T12:00:00Z"
TOKEN = "c" * 64


def iso(seconds: int) -> str:
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class StatusCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) "
                "VALUES (?,?,?)",
                (accounts.hash_token(TOKEN), "wsl", NOW),
            )
        dispatch_api.configure(handlers={}, problems_dir=".")

    def work(self, now, token=TOKEN):
        return dispatch_api.work(self.cur, token=token, now=now, grace_seconds=30)

    def status(self, now):
        return dispatch_api.sandbox_status(self.cur, now=now)


class TestPollIsRecorded(StatusCase):
    def test_a_poll_writes_the_timestamp(self):
        self.work(NOW)
        row = self.cur.execute(
            "SELECT last_poll_at FROM sandboxes WHERE label='wsl'").fetchone()
        self.assertEqual(row[0], NOW)

    def test_a_second_poll_moves_it_forward(self):
        self.work(iso(0))
        self.work(iso(25))
        row = self.cur.execute(
            "SELECT last_poll_at FROM sandboxes WHERE label='wsl'").fetchone()
        self.assertEqual(row[0], iso(25))

    def test_a_rejected_token_does_not_record_a_poll(self):
        """An unknown token never reaches the row, and must not create one."""
        with self.assertRaises(Exception):
            self.work(NOW, token="unknown")
        row = self.cur.execute(
            "SELECT last_poll_at FROM sandboxes WHERE label='wsl'").fetchone()
        self.assertIsNone(row[0])


class TestStatusAnswer(StatusCase):
    def test_a_sandbox_that_never_polled_is_not_online(self):
        status = self.status(NOW)
        self.assertEqual(len(status), 1)
        self.assertFalse(status[0]["online"])
        self.assertIsNone(status[0]["lastPollAt"])
        self.assertIsNone(status[0]["secondsSincePoll"])

    def test_a_recent_poll_is_online(self):
        self.work(iso(0))
        entry = self.status(iso(5))[0]
        self.assertTrue(entry["online"])
        self.assertEqual(entry["secondsSincePoll"], 5)

    def test_the_hold_window_counts_as_online(self):
        """A sandbox holding a 30 s long poll is connected, not silent.

        It touched the row when the poll started; the fact that its next poll
        has not arrived yet is the design, not a problem.
        """
        self.work(iso(0))
        self.assertTrue(self.status(iso(29))[0]["online"])

    def test_a_sandbox_past_the_hold_window_is_offline(self):
        self.work(iso(0))
        self.assertFalse(self.status(iso(61))[0]["online"],
                         "a sandbox silent for a full hold window plus a "
                         "retry is not connected")

    def test_it_names_the_label(self):
        self.work(NOW)
        self.assertEqual(self.status(NOW)[0]["label"], "wsl")

    def test_more_than_one_sandbox_can_be_listed(self):
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) "
                "VALUES (?,?,?)",
                (accounts.hash_token("d" * 64), "second", NOW))
        self.work(iso(0))
        status = self.status(iso(1))
        self.assertEqual(len(status), 2)
        labels = {entry["label"] for entry in status}
        self.assertEqual(labels, {"wsl", "second"})


if __name__ == "__main__":
    unittest.main()