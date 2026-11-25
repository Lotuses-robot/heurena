"""The bugs the review found, pinned so they cannot come back.

Each test names the rule it protects and would have failed before the fix. They
are grouped by the file that changed rather than by feature, because that is
what a future reader will be looking at if one of them turns red.
"""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import packs
from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import settle
from heurena_server.versus.rules import outcomes
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class SettleCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('p','P','versus','s.md','j.py',"
            "?,?,60000,512,'fp',?)",
            (iso(-86400), iso(86400), NOW),
        )
        self.alice, self.bob = self._user("alice"), self._user("bob")

    def _user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW),
        )
        uid = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)", (uid, "p", "code", NOW),
        )
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)", (uid, "p", NOW),
        )
        return uid

    def game(self, match_status):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'running',?,10)", (self.alice, "p", NOW),
        )
        match_id = self.cur.lastrowid
        self.cur.execute(
            "UPDATE matches SET status=? WHERE id=?", (match_status, match_id)
        )
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('p','s','{}',2,'finished',?)", (NOW,),
        )
        record_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b) VALUES (?,?,1,?,?)",
            (record_id, match_id, self.alice, self.bob),
        )
        return record_id

    def rating(self, user_id):
        return self.cur.execute(
            "SELECT value FROM ratings WHERE user_id=? AND problem_id='p'", (user_id,)
        ).fetchone()[0]


class TestAbortedMatchDoesNotMoveRatings(SettleCase):
    """§4.5 step 2: a match that is no longer being settled cannot rate games.

    Reachable when the organiser edits the database directly (L12/L31), which is
    supported. Before the fix this moved the winner's rating anyway and the
    ladder would have quietly absorbed a game from an abandoned match.
    """

    def test_an_aborted_match_leaves_ratings_alone(self):
        record_id = self.game("aborted")
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertEqual(self.rating(self.bob), 1500)

    def test_the_result_is_still_stored_for_diagnosis(self):
        record_id = self.game("aborted")
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        outcome, verdict = self.cur.execute(
            "SELECT outcome, verdict FROM versus_records WHERE record_id=?",
            (record_id,),
        ).fetchone()
        self.assertIn("a_win", outcome)
        self.assertEqual(verdict, "a_win")
        ratings = self.cur.execute(
            "SELECT rating_a_before, rating_a_after FROM versus_records"
            " WHERE record_id=?", (record_id,),
        ).fetchone()
        self.assertEqual(ratings, (None, None))

    def test_a_cancelled_match_also_leaves_ratings_alone(self):
        record_id = self.game("cancelled")
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "b_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.assertEqual(self.rating(self.alice), 1500)

    def test_a_running_match_still_rates_normally(self):
        record_id = self.game("running")
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.assertGreater(self.rating(self.alice), 1500)


class TestEffectiveGameSql(unittest.TestCase):
    """One rule, one place: adding a non-counting verdict edits VIOLATIONS only."""

    def test_the_fragment_lists_every_violation(self):
        sql = outcomes.effective_game_sql()
        for verdict in outcomes.VIOLATIONS:
            self.assertIn(f"'{verdict}'", sql)
        self.assertTrue(sql.startswith("verdict NOT IN"))

    def test_the_column_can_be_qualified(self):
        self.assertTrue(
            outcomes.effective_game_sql("v.verdict").startswith("v.verdict NOT IN")
        )

    def test_python_and_sql_agree(self):
        # If they ever disagree, a game counts in one place and not in another.
        sql = outcomes.effective_game_sql()
        for verdict in outcomes.RESULTS:
            counted_in_python = outcomes.counts_toward_match(verdict)
            counted_in_sql = f"'{verdict}'" not in sql
            self.assertEqual(
                counted_in_python, counted_in_sql,
                f"{verdict}: python says {counted_in_python}, sql says {counted_in_sql}",
            )


class PackCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.pack = os.path.join(self._tmp.name, "p")
        os.makedirs(self.pack)
        self.write("statement.md", "# s")
        self.write("judge.py", "#!/usr/bin/env python3\n")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, content):
        with open(os.path.join(self.pack, name), "w", encoding="utf-8") as f:
            f.write(content)

    def meta(self, **overrides):
        base = {
            "title": "P", "kind": "versus", "statement": "statement.md",
            "judge": "judge.py", "startsAt": iso(-86400), "endsAt": iso(86400),
            "estimatedDurationMs": 60000,
            "limits": {"cpuMs": 10000, "wallMs": 60000,
                       "playerMemMb": 512, "procLimit": 8},
        }
        base.update(overrides)
        self.write("meta.json", json.dumps(base))


class TestPackValidation(PackCase):
    """The rules §2.3 promises, including the ones a malformed value reaches."""

    def test_a_resource_may_not_be_a_parent_directory(self):
        # Before the fix only slashes were checked on resources, so ".." got
        # through the filename rule and failed later for the wrong reason.
        self.meta(resources=[".."])
        with self.assertRaises(packs.LoadError) as caught:
            packs.load_pack(self.pack)
        self.assertIn("plain filename", str(caught.exception))

    def test_a_resource_may_not_contain_a_nul(self):
        self.meta(resources=["a" + chr(0) + "b"])
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_a_resource_listed_as_a_string_is_refused(self):
        # "s.md" would otherwise be iterated character by character.
        self.meta(resources="s.md")
        with self.assertRaises(packs.LoadError) as caught:
            packs.load_pack(self.pack)
        self.assertIn("list", str(caught.exception))

    def test_a_non_string_statement_is_refused_with_a_reason(self):
        # Before the fix this raised TypeError, which problems.load_all did not
        # catch, and one bad pack took the whole startup down.
        self.meta(statement=5)
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_the_reserved_names_are_still_refused(self):
        for name in ("player_a.py", "player_b.py", "heurena.json"):
            with self.subTest(name=name):
                self.write(name, "x")
                self.meta()
                with self.assertRaises(packs.LoadError) as caught:
                    packs.load_pack(self.pack)
                self.assertIn("reserved", str(caught.exception))
                os.remove(os.path.join(self.pack, name))


if __name__ == "__main__":
    unittest.main()