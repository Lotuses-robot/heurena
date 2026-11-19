"""The gate is per problem, not global.

Two matches running on the same problem would both settle ratings against a
snapshot taken before either result landed, so a player's score would move by
an amount that neither match's Elo calculation accounted for. One match per
problem removes that. Two different problems share nothing -- separate pools,
separate ratings -- so they run in parallel.

`max_running_per_problem = 1` is the default; the machinery does not assume 1.

This also changes what `_promote` has to do. With a global head, a full gate
meant "stop looking". With a per-problem gate, the head being blocked says
nothing about the problem behind it, so the scan has to continue. The head is
still tried first: the queue stays FIFO among the matches that *can* start.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA
from heurena_server.versus import advance

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
PROBLEMS = ("gomoku", "ahc002")


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class GateCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        for problem_id in PROBLEMS:
            self.cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at) VALUES (?,?,'versus','s.md','j.py',"
                " ?,?,60000,512,'fp',?)",
                (problem_id, problem_id, iso(-86400), iso(86400), NOW))

    def user(self, name, problem="gomoku", submitted_at=None):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        uid = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)", (uid, problem, "code", submitted_at or NOW))
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)", (uid, problem, NOW))
        return uid

    def match(self, user_id, problem, *, queued_at=None):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'queued',?,10)",
            (user_id, problem, queued_at or NOW))
        return self.cur.lastrowid

    def status_of(self, match_id):
        return self.cur.execute(
            "SELECT status FROM matches WHERE id=?", (match_id,)).fetchone()[0]

    def push(self, gate=1):
        advance.push_queue(self.cur, now=NOW, gate=gate)


class TestTwoProblemsRunInParallel(GateCase):
    def test_each_problem_promotes_its_own_head(self):
        a1, a2 = self.user("a1"), self.user("a2")
        b1, b2 = self.user("b1", "ahc002"), self.user("b2", "ahc002")
        m_a = self.match(a1, "gomoku", queued_at=iso(0))
        m_b = self.match(b1, "ahc002", queued_at=iso(10))

        self.push()

        self.assertEqual(self.status_of(m_a), "running", "gomoku should start")
        self.assertEqual(self.status_of(m_b), "running",
                         "a different problem must not wait for gomoku")

    def test_the_second_match_on_one_problem_waits(self):
        a1, a2 = self.user("a1"), self.user("a2")
        first = self.match(a1, "gomoku", queued_at=iso(0))
        second = self.match(a2, "gomoku", queued_at=iso(10))

        self.push()

        self.assertEqual(self.status_of(first), "running")
        self.assertEqual(self.status_of(second), "queued",
                         "one match per problem, so the second waits")

    def test_a_blocked_head_does_not_stop_the_problem_behind_it(self):
        """The head is lonely; the match behind it is on another problem.

        With a global gate this could not happen (the gate would be full).
        With a per-problem gate it can, and the scan must not stop at the
        first match that cannot start.
        """
        lonely = self.user("lonely", "ahc002")     # alone on ahc002
        b1, b2 = self.user("b1", "gomoku"), self.user("b2", "gomoku")
        m_lonely = self.match(lonely, "ahc002", queued_at=iso(0))
        m_gomoku = self.match(b1, "gomoku", queued_at=iso(10))

        self.push()

        self.assertEqual(self.status_of(m_lonely), "queued", "nobody to play")
        self.assertEqual(self.status_of(m_gomoku), "running",
                         "gomoku has an opponent and a free slot")

    def test_a_gate_above_one_allows_parallel_matches_per_problem(self):
        users = [self.user(f"p{i}") for i in range(4)]
        matches = [self.match(users[i], "gomoku", queued_at=iso(i))
                   for i in range(4)]

        self.push(gate=2)

        running = [m for m in matches if self.status_of(m) == "running"]
        self.assertEqual(len(running), 2, "the gate is per problem, and it is 2")

    def test_fifo_among_matches_that_can_start(self):
        a1, a2 = self.user("a1"), self.user("a2")
        b1, b2 = self.user("b1", "ahc002"), self.user("b2", "ahc002")
        first = self.match(a1, "gomoku", queued_at=iso(0))
        self.match(b1, "ahc002", queued_at=iso(5))
        third = self.match(a2, "gomoku", queued_at=iso(10))

        self.push()

        self.assertEqual(self.status_of(first), "running")
        self.assertEqual(self.status_of(third), "queued",
                         "gomoku's own slot is taken by the earlier match")


if __name__ == "__main__":
    unittest.main()