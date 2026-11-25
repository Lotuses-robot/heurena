"""`record_totals_sql` must say exactly what the scalar functions say.

There are now two spellings of "this player's record on this track":

* the scalar functions (`wins_sql()` etc.) -- one correlated subquery per
  column, readable, slow;
* `record_totals_sql()` -- one grouped pass, much faster (L68).

Only the second is used by the ladder and the freeze snapshot. That makes this
test the thing standing between "two implementations agree" and "one of them
quietly drifted": if the aggregate ever stops matching the scalars, the
standings change without anything else noticing.

The fixtures deliberately include the cases where the two are easiest to get
wrong:

* a **draw**, which is neither side's win and must land in both players' draws;
* a **violation**, where the violator takes a `forfeit` and *neither* player
  takes a win, a loss or a draw -- the game is void (L24);
* a **game in a match that ended `aborted`**, which still counts because the
  verdict is effective and the rating moved;
* a player who only ever appeared as `player_b`, never `player_a`;
* a player with no games at all, who must be absent from the aggregate
  entirely (the ladder LEFT JOINs, so they read zeros).
"""

import sqlite3
import unittest

from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA
from heurena_server.versus.rules import membership

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-20T00:00:00Z"


def open_memory():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    create_schema(conn, ALL_SCHEMAS)
    return conn


class RecordTotalsCase(unittest.TestCase):
    def setUp(self):
        self.conn = open_memory()
        c = self.conn
        for uid, name in ((1, "alice"), (2, "bob"), (3, "carol"), (4, "dave")):
            c.execute(
                "INSERT INTO users (id,username,password_hash,created_at)"
                " VALUES (?,?,'x',?)", (uid, name, NOW))
        c.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('p','P','versus','s.md','j.py',"
            " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',1000,64,'fp',?)",
            (NOW,))
        for uid in (1, 2, 3, 4):
            c.execute(
                "INSERT INTO ratings (user_id,problem_id,track,value,updated_at)"
                " VALUES (?,'p','ai',1500,?)", (uid, NOW))
        for mid, status in ((10, "finished"), (11, "aborted")):
            c.execute(
                "INSERT INTO matches (id,user_id,problem_id,track,status,"
                " queued_at,games_target) VALUES (?,1,'p','ai',?,?,10)",
                (mid, status, NOW))

    def tearDown(self):
        self.conn.close()

    def game(self, record_id, match_id, a, b, verdict, finished_at=NOW):
        """One finished game. `verdict` is a generated column, so it is
        written the way the server writes it: as the judge's outcome JSON."""
        c = self.conn
        outcome = (
            '{"result": "%s", "reason": "test", "aTags": [], "bTags": []}'
            % verdict
        )
        c.execute(
            "INSERT INTO records (id,problem_id,seed,files,players,state,"
            " created_at,finished_at) VALUES (?,'p','s','{}',2,'finished',?,?)",
            (record_id, NOW, finished_at))
        c.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome) VALUES (?,?,?,?,?,?)",
            (record_id, match_id, record_id, a, b, outcome))

    def totals(self):
        cur = self.conn.execute(
            f"SELECT * FROM ({membership.record_totals_sql()}) ORDER BY user_id",
            {"tot_problem": "p", "tot_track": "ai"})
        return {row[0]: row[1:] for row in cur}

    def scalar(self, user_id):
        cur = self.conn.execute(
            f"""SELECT {membership.wins_sql()}, {membership.losses_sql()},
                       {membership.draws_sql()}, {membership.forfeits_sql()},
                       {membership.last_game_sql()}
                  FROM ratings r
                 WHERE r.user_id=? AND r.problem_id='p' AND r.track='ai'""",
            (user_id,))
        return cur.fetchone()

    def assert_agrees(self, user_ids):
        totals = self.totals()
        for uid in user_ids:
            expected = self.scalar(uid)
            got = totals.get(uid)
            if expected[0] == 0 and expected[1] == 0 and expected[2] == 0 \
                    and expected[3] == 0 and expected[4] is None:
                # No counting games: the aggregate omits the row entirely.
                self.assertIsNone(
                    got, f"user {uid} has no games but appears in the aggregate")
                continue
            self.assertIsNotNone(got, f"user {uid} is missing from the aggregate")
            self.assertEqual(tuple(got), tuple(expected),
                             f"user {uid}: aggregate {got} != scalar {expected}")


class TestItMatchesTheScalarForm(RecordTotalsCase):
    def test_wins_and_losses_are_from_each_players_own_side(self):
        self.game(1, 10, 1, 2, "a_win")   # alice (a) beats bob (b)
        self.game(2, 10, 1, 2, "b_win")   # bob (b) beats alice (a)
        self.assert_agrees([1, 2, 3, 4])
        self.assertEqual(self.totals()[1][:2], (1, 1))
        self.assertEqual(self.totals()[2][:2], (1, 1))

    def test_the_same_player_on_the_other_side_wins_that_game(self):
        """`b_win` follows `player_b`, not a fixed name.

        This is the case the first version of this test got wrong: alice in
        seat b and the verdict `b_win` means alice won that game, even though
        the same two people played it.
        """
        self.game(1, 10, 1, 2, "a_win")   # alice in seat a wins
        self.game(2, 10, 2, 1, "b_win")   # alice in seat b wins again
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][0], 2, "alice won both")
        self.assertEqual(self.totals()[2][1], 2, "bob lost both")

    def test_a_draw_counts_for_both_sides_and_for_neither_as_a_win(self):
        self.game(1, 10, 1, 2, "draw")
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][:3], (0, 0, 1))
        self.assertEqual(self.totals()[2][:3], (0, 0, 1))

    def test_a_violation_is_a_forfeit_for_the_violator_and_nothing_for_the_other(self):
        self.game(1, 10, 1, 2, "a_violation")
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][:4], (0, 0, 0, 1))
        self.assertEqual(self.totals()[2][:4], (0, 0, 0, 0))

    def test_the_second_sides_violation_lands_on_the_second_side(self):
        self.game(1, 10, 1, 2, "b_violation")
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][:4], (0, 0, 0, 0))
        self.assertEqual(self.totals()[2][:4], (0, 0, 0, 1))

    def test_a_game_in_an_aborted_match_still_counts(self):
        """`matches.status` is not part of the rule -- the verdict is.

        A match can settle several games and then be aborted; those games'
        verdicts are effective and the ratings moved, so they belong in the
        record.
        """
        self.game(1, 11, 1, 2, "a_win")
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][:2], (1, 0))

    def test_a_player_who_was_only_ever_the_second_side_appears(self):
        self.game(1, 10, 1, 3, "a_win")
        self.assert_agrees([1, 3])
        self.assertIn(3, self.totals())
        self.assertEqual(self.totals()[3][:2], (0, 1))

    def test_a_player_with_no_games_is_absent(self):
        self.game(1, 10, 1, 2, "a_win")
        self.assertNotIn(4, self.totals())
        self.assert_agrees([4])

    def test_last_game_is_the_latest_finished_at(self):
        self.game(1, 10, 1, 2, "a_win", finished_at="2026-01-01T00:00:00Z")
        self.game(2, 10, 1, 2, "b_win", finished_at="2026-03-01T00:00:00Z")
        self.game(3, 10, 1, 2, "draw", finished_at="2026-02-01T00:00:00Z")
        self.assert_agrees([1, 2])
        self.assertEqual(self.totals()[1][4], "2026-03-01T00:00:00Z")

    def test_games_on_another_track_do_not_count(self):
        self.game(1, 10, 1, 2, "a_win")
        self.conn.execute(
            "INSERT INTO matches (id,user_id,problem_id,track,status,"
            " queued_at,games_target) VALUES (12,1,'p','human','finished',?,10)",
            (NOW,))
        self.conn.execute(
            "INSERT INTO records (id,problem_id,seed,files,players,state,"
            " created_at,finished_at) VALUES (99,'p','s','{}',2,'finished',?,?)",
            (NOW, NOW))
        self.conn.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome) VALUES (99,12,1,1,2,"
            " '{\"result\": \"draw\", \"reason\": \"test\","
            " \"aTags\": [], \"bTags\": []}')")
        ai = self.totals()
        self.assertEqual(ai[1][:3], (1, 0, 0), "the human-track draw leaked in")


class TestTheLadderUsesIt(RecordTotalsCase):
    """Guard the wiring, not just the expression.

    A correct aggregate that nothing calls would still leave the ladder slow;
    this pins that `live_ladder` reads the same numbers.
    """

    def test_live_ladder_reports_the_aggregate(self):
        from heurena_server.versus import store

        self.game(1, 10, 1, 2, "a_win")
        self.game(2, 10, 1, 2, "draw")
        self.game(3, 10, 1, 2, "b_violation")
        self.conn.execute(
            "INSERT INTO submissions (user_id,problem_id,track,code,code_hash,"
            " size_bytes,submitted_at,is_active) VALUES "
            "(1,'p','ai','x','h',1,?,1),(2,'p','ai','y','h2',1,?,1)",
            (NOW, NOW))

        rows = {r["username"]: r for r in store.live_ladder(
            self.conn.cursor(), problem_id="p", track="ai")}
        totals = self.totals()
        for name, uid in (("alice", 1), ("bob", 2)):
            self.assertEqual(rows[name]["wins"], totals[uid][0])
            self.assertEqual(rows[name]["losses"], totals[uid][1])
            self.assertEqual(rows[name]["draws"], totals[uid][2])
            self.assertEqual(rows[name]["forfeits"], totals[uid][3])
            self.assertEqual(rows[name]["lastGameAt"], totals[uid][4])


if __name__ == "__main__":
    unittest.main()