"""Every place that names a program must also say what language it is.

`f3b0d4e` established the rule for `codeHash`: any response that identifies a
submission carries it, in all five places. Language joined the same set in
v10, for the same reason -- a digest says "this is a different program", and
only the language says "this is a different *kind* of program".

The six places, and why each one needs it:

* `mysubmission` (GET and PUT) -- the form's current value
* the ladder's `current` block -- what this player is running now
* the frozen ladder -- the same, from the snapshot
* the games feed -- so a spectator can see C++ against Python
* one game's detail -- the same, for one record
* the timeline -- so a dip in a rating curve can be read as "changed language"

Nothing asserted any of this before, which is how a literal `NULL AS code_hash`
survived in the frozen ladder since the day it was written.
"""

import json
import os
import sqlite3
import unittest

from heurena_server.core import accounts, db
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import store
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
LATER = "2026-11-19T11:00:00Z"


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at) VALUES ('p','P','versus','s.md','j.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',60000,512,'fp',?)",
                (NOW,))
            for uid, name in ((10, "alice"), (20, "bob")):
                cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                            " VALUES (?,?,?,?)", (uid, name, "x", NOW))
                cur.execute("INSERT INTO ratings (user_id,problem_id,track,value,"
                            "updated_at) VALUES (?,?,?,1500,?)", (uid, "p", "main", NOW))

    def tearDown(self):
        self.conn.close()

    def submit(self, user_id, language, digest):
        with db.transaction(self.conn) as cur:
            cur.execute("UPDATE submissions SET is_active=0"
                        " WHERE user_id=? AND problem_id='p' AND track='main'",
                        (user_id,))
            cur.execute(
                "INSERT INTO submissions (user_id,problem_id,track,code,code_hash,"
                "size_bytes,language,submitted_at,is_active)"
                " VALUES (?,?,?,?,?,?,?,?,1)",
                (user_id, "p", "main", "src", digest, 3, language, NOW))
            return cur.lastrowid

    def settle(self, a_sub, b_sub, verdict="a_win", record_id=1):
        """One finished game with both sides named."""
        with db.transaction(self.conn) as cur:
            cur.execute("INSERT INTO matches (id,user_id,problem_id,track,status,"
                        "queued_at,games_target) VALUES (1,10,'p','main','finished',?,10)",
                        (NOW,))
            cur.execute("INSERT INTO records (id,problem_id,seed,files,players,state,"
                        "created_at,finished_at) VALUES (?, 'p','s','{}',2,'finished',?,?)",
                        (record_id, NOW, LATER))
            cur.execute(
                "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
                "player_b,submission_a,submission_b,outcome,"
                " rating_a_before,rating_a_after,rating_b_before,rating_b_after)"
                " VALUES (?,1,1,10,20,?,?,?, 1500,1516,1500,1484)",
                (record_id, a_sub, b_sub,
                 json.dumps({"result": verdict, "reason": "r",
                             "aTags": [], "bTags": [], "data": {}})))


class TestLadderCarriesLanguage(Case):
    def test_the_live_ladder_current_block_names_it(self):
        self.submit(10, "cpp", "a" * 64)
        rows = store.live_ladder(self.cur, problem_id="p", track="main")
        alice = next(r for r in rows if r["username"] == "alice")
        self.assertEqual(alice["current"]["language"], "cpp")

    def test_the_frozen_ladder_names_it(self):
        sid = self.submit(10, "c", "b" * 64)
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO rating_snapshots (problem_id,user_id,track,rating,rank,"
                "submission_id,code_hash,language,last_submit_at,frozen_at)"
                " VALUES ('p',10,'main',1500,1,?,?,?,?,?)",
                (sid, "b" * 64, "c", NOW, NOW))
        rows = store._frozen_ladder(self.cur, problem_id="p", track="main")
        self.assertEqual(rows[0]["current"]["language"], "c")

    def test_the_frozen_ladder_also_carries_the_digest(self):
        """The `NULL AS code_hash` bug, pinned.

        Until v10 the freeze INSERT selected a literal NULL, so every frozen
        ladder reported `codeHash: null`. This asserts the copy is real.
        """
        sid = self.submit(10, "cpp", "d" * 64)
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO rating_snapshots (problem_id,user_id,track,rating,rank,"
                "submission_id,code_hash,language,last_submit_at,frozen_at)"
                " VALUES ('p',10,'main',1500,1,?,?,?,?,?)",
                (sid, "d" * 64, "cpp", NOW, NOW))
        rows = store._frozen_ladder(self.cur, problem_id="p", track="main")
        self.assertEqual(rows[0]["current"]["codeHash"], "d" * 64)


class TestGamesCarryLanguage(Case):
    def test_the_feed_names_both_languages(self):
        a = self.submit(10, "cpp", "e" * 64)
        b = self.submit(20, "python", "f" * 64)
        self.settle(a, b)
        page = store.games(self.cur, problem_id="p", track="main")
        row = page["items"][0]
        self.assertEqual(row["languageA"], "cpp")
        self.assertEqual(row["languageB"], "python")

    def test_one_games_detail_names_both_languages(self):
        a = self.submit(10, "c", "1" * 64)
        b = self.submit(20, "cpp", "2" * 64)
        self.settle(a, b)
        detail = store.game_detail(self.cur, problem_id="p", record_id=1)
        self.assertEqual(detail["languageA"], "c")
        self.assertEqual(detail["languageB"], "cpp")


class TestTimelineCarriesLanguage(Case):
    def test_a_submit_event_names_the_language(self):
        self.submit(10, "cpp", "3" * 64)
        page = store.history(self.cur, user_id=10, problem_id="p", track="main")
        submit = next(e for e in page["items"] if e["type"] == "submit")
        self.assertEqual(submit["language"], "cpp")

    def test_a_game_event_names_the_language_too(self):
        """The curve's reader needs it: a change of language is a change of
        program kind, and the digest alone cannot say so."""
        a = self.submit(10, "c", "4" * 64)
        b = self.submit(20, "python", "5" * 64)
        self.settle(a, b)
        page = store.history(self.cur, user_id=10, problem_id="p", track="main")
        game = next(e for e in page["items"] if e["type"] == "game")
        self.assertEqual(game["language"], "c")


class TestSubmissionStatsCarriesLanguage(Case):
    def test_the_full_record_names_it(self):
        sid = self.submit(10, "python", "6" * 64)
        detail = store.submission_stats(self.cur, submission_id=sid)
        self.assertEqual(detail["language"], "python")


class TestEverySupportedLanguageIsReportable(Case):
    def test_all_three_round_trip(self):
        """A language the server accepts must be storable and readable.

        `c` was added after `cpp`, and the only thing that catches a missing
        row is this: submit one of each and read it back.
        """
        for index, language in enumerate(sorted(("python", "cpp", "c"))):
            sid = self.submit(10 if index % 2 == 0 else 20, language, "7" * 64)
            detail = store.submission_stats(self.cur, submission_id=sid)
            self.assertEqual(detail["language"], language)


if __name__ == "__main__":
    unittest.main()