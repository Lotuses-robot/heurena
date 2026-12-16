"""The seven endpoints, end to end, through the real app.

This is the only place the *wire* is checked: the paths, the JSON keys, and the
error codes. The unit tests above cover the rules; a key renamed here would
break the contract while every unit test stayed green.

The engineering app shares three paths with versus and dispatches on
`problems.kind`. Two of those tests are about that seam: a versus problem on
the shared path must still behave like versus, and an engineering one must not
be written into versus's tables.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from starlette.testclient import TestClient

from engineering_base import write_pack, NOW
from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db
from heurena_server.engineering import store

CODE = "print(1)\n"


class RouteCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.problems_dir = self._tmp.name
        self.pack_dir = write_pack(self.problems_dir, "eng")
        # A versus pack, to prove the shared paths still reach versus.
        vs_dir = os.path.join(self.problems_dir, "vs")
        os.makedirs(vs_dir)
        for name, body in (("statement.md", "# vs\n"), ("judge.py", "print('j')\n")):
            with open(os.path.join(vs_dir, name), "w", encoding="utf-8") as f:
                f.write(body)
        with open(os.path.join(vs_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({
                "title": "对战", "kind": "versus",
                "statement": "statement.md", "judge": "judge.py",
                "startsAt": "2026-01-01T00:00:00Z",
                "endsAt": "2027-01-01T00:00:00Z",
                "limits": {"cpuMs": 2000, "wallMs": 4000,
                           "playerMemMb": 128, "procLimit": 4,
                           "evaluationMs": 60000},
                "tracks": [{"id": "main", "name": "正式赛道"}],
            }, f, ensure_ascii=False)

        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.token = "b" * 43
        self.bob_token = "c" * 43
        with db.transaction(self.conn) as cur:
            for pid, kind in (("eng", "engineering"), ("vs", "versus")):
                cur.execute(
                    "INSERT INTO problems (id,title,kind,statement_path,"
                    " judge_path,starts_at,ends_at,total_memory_mb,tracks,"
                    " fingerprint,loaded_at)"
                    " VALUES (?,?,?,'statement.md','judge.py',"
                    " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',128,"
                    " ?, 'fp', ?)",
                    (pid, pid, kind,
                     '[{"id":"main","name":"正式赛道"}]', NOW))
            cur.execute(
                "INSERT INTO users (username,password_hash,created_at)"
                " VALUES ('alice','x',?)", (NOW,))
            self.uid = cur.lastrowid
            cur.execute(
                "INSERT INTO users (username,password_hash,created_at)"
                " VALUES ('bob','x',?)", (NOW,))
            self.bob_uid = cur.lastrowid
            for token, user_id in ((self.token, self.uid),
                                   (self.bob_token, self.bob_uid)):
                cur.execute(
                    "INSERT INTO sessions (token_hash,user_id,created_at,"
                    " last_seen_at,expires_at) VALUES (?,?,?,?,?)",
                    (accounts.hash_token(token), user_id, NOW, NOW,
                     "2027-11-19T00:00:00Z"))
        self.app = create_app(
            db_path=":memory:", cfg=config_module.Config(),
            problems_dir=self.problems_dir, conn=self.conn)

    def tearDown(self):
        self._tmp.cleanup()
        self.conn.close()

    def client(self, *, login=True, token=None):
        client = TestClient(self.app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        if login:
            client.cookies.set("heurena_session", token or self.token)
        return client

    def path(self, suffix, problem="eng", track="main"):
        return f"/api/problem/{problem}/tracks/{track}/{suffix}"

    def credit_tags(self, sid, *tags, phase="contest"):
        store.credit_tags(self.conn.cursor(), sid, phase=phase, tags=list(tags))

    def submit(self, *, code=CODE, language="python", problem="eng",
               client=None):
        client = client or self.client()
        return client.put(self.path("mysubmission", problem=problem),
                          json={"code": code, "language": language})


class TestSubmit(RouteCase):
    def test_submit_returns_201_and_evaluating(self):
        response = self.submit()
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["status"], "evaluating")
        self.assertEqual(body["casesTotal"], 5)
        self.assertEqual(body["casesDone"], 0)
        self.assertTrue(body["isCurrent"])
        self.assertIsNone(body["systemTest"])
        self.assertNotIn("code", body, "the PUT echo carries no source")
        self.assertNotIn("tags", body, "the PUT echo carries no tag counts")

    def test_submit_creates_exactly_one_probe_record(self):
        self.submit()
        n = self.conn.execute(
            "SELECT COUNT(*) FROM records WHERE problem_id='eng'").fetchone()[0]
        self.assertEqual(n, 1, "the probe is the only record at submit time")

    def test_code_empty_is_400(self):
        response = self.client().put(self.path("mysubmission"),
                                     json={"code": "", "language": "python"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "code_empty")

    def test_code_too_large_is_400(self):
        big = "x" * (300 * 1024)
        response = self.submit(code=big)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "code_too_large")

    def test_unknown_language_is_400(self):
        response = self.submit(language="rust")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "unknown_language")

    def test_a_model_part_is_refused(self):
        response = self.client().put(
            self.path("mysubmission"),
            files={"code": (None, CODE), "language": (None, "python"),
                   "model": ("model.bin", b"\x00\x01", "application/octet-stream")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "model_not_supported")

    def test_a_second_submission_is_409_evaluation_in_progress(self):
        self.submit()
        response = self.submit(code="print(2)\n")
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body["error"]["code"], "evaluation_in_progress")
        # The contract (§三 ①) asks for the running submission's progress.
        self.assertIn("submissionId", body["error"])
        self.assertIn("casesDone", body["error"])

    def test_identical_code_after_done_is_409_code_unchanged(self):
        self.submit()
        # Drive the submission to done by clearing its evaluating status.
        self.conn.execute(
            "UPDATE engineering_submissions SET status='done'")
        response = self.submit(code=CODE)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "code_unchanged")

    def test_submitting_after_ends_at_is_allowed(self):
        """X19: late submissions score on the live board, not the final one."""
        self.conn.execute(
            "UPDATE problems SET ends_at='2020-01-01T00:00:00Z' WHERE id='eng'")
        response = self.submit()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIsNone(response.json()["systemTest"])

    def test_a_versus_problem_on_the_shared_path_still_reaches_versus(self):
        """The dispatcher routes a versus problem to versus's API.

        The status is whatever versus's own route answers (200 today -- its
        contract says 201, which is a versus-side discrepancy this batch does
        not touch). What matters here is that the request reached versus's
        table, not engineering's.
        """
        response = self.submit(problem="vs")
        self.assertEqual(response.status_code, 200, response.text)
        n = self.conn.execute(
            "SELECT COUNT(*) FROM submissions WHERE problem_id='vs'"
        ).fetchone()[0]
        self.assertEqual(n, 1, "versus wrote its own submission table")
        n_eng = self.conn.execute(
            "SELECT COUNT(*) FROM engineering_submissions WHERE problem_id='vs'"
        ).fetchone()[0]
        self.assertEqual(n_eng, 0, "nothing leaked into engineering's table")


class TestMySubmission(RouteCase):
    def test_get_before_any_submission_is_404(self):
        response = self.client().get(self.path("mysubmission"))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "no_submission")

    def test_get_returns_the_current_submission(self):
        self.submit()
        response = self.client().get(self.path("mysubmission"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "evaluating")
        self.assertNotIn("code", body)
        self.assertNotIn("cases", body)

    def test_a_compile_failed_only_submission_is_no_submission(self):
        self.submit()
        self.conn.execute(
            "UPDATE engineering_submissions SET status='compile_failed'")
        response = self.client().get(self.path("mysubmission"))
        self.assertEqual(response.status_code, 404)


class TestHistory(RouteCase):
    def test_history_lists_newest_first(self):
        self.submit(code="a\n")
        self.conn.execute("UPDATE engineering_submissions SET status='done'")
        self.submit(code="b\n")
        response = self.client().get(self.path("submissions"))
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        self.assertEqual(len(items), 2)
        self.assertGreater(items[0]["id"], items[1]["id"])
        # Exactly one row is current: the newest non-CE.
        self.assertEqual([i["isCurrent"] for i in items], [True, False])
        self.assertNotIn("code", items[0], "the history carries no source")


class TestSubmissionDetail(RouteCase):
    def test_detail_of_my_submission_has_cases(self):
        self.submit()
        sid = self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]
        response = self.client().get(self.path(f"submission/{sid}"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("cases", body, "the author sees per-case detail")
        self.assertIn("compileError", body)
        self.assertEqual(body["username"], "alice")

    def test_the_author_gets_the_source(self):
        self.submit(code="print(42)\n")
        sid = self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]
        body = self.client().get(self.path(f"submission/{sid}")).json()
        self.assertEqual(body["code"], "print(42)\n")

    def test_another_player_does_not_get_the_source(self):
        self.submit()
        sid = self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]
        response = self.client(token=self.bob_token).get(
            self.path(f"submission/{sid}"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertNotIn("code", body)
        self.assertNotIn("cases", body)
        self.assertIsNone(body["compileError"])

    def test_an_anonymous_reader_does_not_get_the_source(self):
        self.submit()
        sid = self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]
        response = self.client(login=False).get(self.path(f"submission/{sid}"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("code", response.json())

    def test_a_compile_failure_still_returns_its_source_to_the_author(self):
        self.submit(code="broken(\n")
        self.conn.execute(
            "UPDATE engineering_submissions SET status='compile_failed',"
            " compile_error='boom'")
        sid = self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]
        body = self.client().get(self.path(f"submission/{sid}")).json()
        self.assertEqual(body["code"], "broken(\n")
        self.assertEqual(body["compileError"], "boom")

    def test_detail_of_an_unknown_submission_is_404(self):
        response = self.client().get(self.path("submission/9999"))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["error"]["code"], "submission_not_found")


class TestSubmissionTags(RouteCase):
    """The counts are public; the per-case detail behind them is not (X24)."""

    def _sid(self):
        self.submit()
        return self.conn.execute(
            "SELECT id FROM engineering_submissions").fetchone()[0]

    def _detail(self, sid, **kwargs):
        response = self.client(**kwargs).get(self.path(f"submission/{sid}"))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_author_gets_the_counts(self):
        sid = self._sid()
        self.credit_tags(sid, "correct", "correct", "wrong")
        body = self._detail(sid)
        self.assertEqual(body["tags"],
                         {"contest": {"correct": 2, "wrong": 1}, "system": {}})

    def test_another_player_gets_the_same_counts(self):
        sid = self._sid()
        self.credit_tags(sid, "correct")
        body = self._detail(sid, token=self.bob_token)
        self.assertEqual(body["tags"]["contest"], {"correct": 1})
        self.assertNotIn("cases", body)
        self.assertNotIn("code", body)

    def test_an_anonymous_reader_gets_the_same_counts(self):
        sid = self._sid()
        self.credit_tags(sid, "correct")
        body = self._detail(sid, login=False)
        self.assertEqual(body["tags"]["contest"], {"correct": 1})
        self.assertNotIn("cases", body)
        self.assertNotIn("code", body)

    def test_the_two_phases_are_separate_blocks(self):
        sid = self._sid()
        self.credit_tags(sid, "correct")
        self.credit_tags(sid, "correct", "correct", phase="system")
        self.assertEqual(self._detail(sid, login=False)["tags"],
                         {"contest": {"correct": 1}, "system": {"correct": 2}})

    def test_a_declared_vocabulary_is_zero_filled_in_both_blocks(self):
        path = os.path.join(self.pack_dir, "meta.json")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        meta["statsTags"] = ["correct", "wrong"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        sid = self._sid()
        self.credit_tags(sid, "correct")
        self.assertEqual(self._detail(sid, login=False)["tags"], {
            "contest": {"correct": 1, "wrong": 0},
            "system": {"correct": 0, "wrong": 0},
        })

    def test_no_tags_yet_is_two_empty_blocks(self):
        sid = self._sid()
        self.assertEqual(self._detail(sid)["tags"],
                         {"contest": {}, "system": {}})

    def test_the_history_carries_no_tags(self):
        sid = self._sid()
        self.credit_tags(sid, "correct")
        items = self.client().get(self.path("submissions")).json()["items"]
        self.assertNotIn("tags", items[0])

    def test_mysubmission_carries_no_tags(self):
        sid = self._sid()
        self.credit_tags(sid, "correct")
        body = self.client().get(self.path("mysubmission")).json()
        self.assertNotIn("tags", body)


class TestVersusOnlyStats(RouteCase):
    """`/stats` is registered by versus alone, so it must refuse other kinds.

    The histograms read `versus_records`. An engineering problem writes none,
    so an ungated call answered 200 with every count at zero -- which reads as
    "nobody has played this problem" rather than "this endpoint is not for it".
    """

    def test_an_engineering_problem_is_404_no_stats(self):
        response = self.client(login=False).get("/api/problem/eng/stats")
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["error"]["code"], "no_stats")

    def test_a_named_track_does_not_get_past_the_gate(self):
        response = self.client(login=False).get(
            "/api/problem/eng/stats", params={"track": "main"})
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["error"]["code"], "no_stats")

    def test_a_versus_problem_still_answers(self):
        response = self.client(login=False).get("/api/problem/vs/stats")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("outcomes", body)
        self.assertIn("tags", body)

    def test_an_unknown_problem_is_still_problem_not_found(self):
        response = self.client(login=False).get("/api/problem/nope/stats")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["error"]["code"], "problem_not_found")


class TestLadderRoute(RouteCase):
    def test_ladder_is_public_and_shaped(self):
        self.submit()
        response = self.client(login=False).get(self.path("ladder"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn(body["status"], {"upcoming", "ongoing", "ending", "ended"})
        self.assertIsNone(body["me"])
        # The spec's `live_ladder` SQL excludes only compile failures
        # (`status<>'compile_failed'`), so an `evaluating` submission is on the
        # board with its partial sum. The contract's §二 says a partial sum
        # "does not enter the ladder" -- a real conflict, recorded in the batch
        # report; the spec's SQL is the implementation, and the interface just
        # shows the number it has.
        if body["items"]:
            self.assertEqual(body["items"][0]["username"], "alice")
            self.assertEqual(body["items"][0]["score"], 0)

    def test_final_ladder_is_pending_until_ended(self):
        response = self.client(login=False).get(self.path("ladder/final"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "pending")


class TestSystemTestRoute(RouteCase):
    def test_systemtest_is_running_or_scheduled(self):
        response = self.client(login=False).get(self.path("systemtest"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn(body["status"], {"scheduled", "running", "done"})
        self.assertEqual(body["cases"], 3, "the pack's system seed count")
        self.assertIn("submissions", body)

    def test_systemtest_is_absent_without_a_system_block(self):
        import json as _json
        path = os.path.join(self.pack_dir, "meta.json")
        with open(path, encoding="utf-8") as f:
            meta = _json.load(f)
        del meta["systemTest"]
        with open(path, "w", encoding="utf-8") as f:
            _json.dump(meta, f, ensure_ascii=False)
        response = self.client(login=False).get(self.path("systemtest"))
        self.assertEqual(response.json(), {"status": "absent"})


class TestErrors(RouteCase):
    def test_unknown_problem_is_404(self):
        response = self.client(login=False).get(
            "/api/problem/nope/tracks/main/ladder")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "problem_not_found")

    def test_unknown_track_is_404(self):
        response = self.client(login=False).get(
            "/api/problem/eng/tracks/other/ladder")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "track_not_found")

    def test_submitting_before_the_start_is_409(self):
        self.conn.execute(
            "UPDATE problems SET starts_at='2027-06-01T00:00:00Z' WHERE id='eng'")
        response = self.submit()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["error"]["code"], "problem_not_started")

    def test_login_is_required_for_submission_routes(self):
        response = self.client(login=False).get(self.path("mysubmission"))
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()


class TestSystemTestPerTrack(RouteCase):
    def test_systemtest_has_no_deadline_field(self):
        body = self.client(login=False).get(self.path("systemtest")).json()
        self.assertNotIn("deadlineAt", body)
        self.assertIn("submissions", body)

    def test_systemtest_counts_are_scoped_to_the_requested_track(self):
        sid = self.submit().json()["id"]
        self.conn.execute(
            "UPDATE engineering_submissions SET status='done',"
            " st_status='done' WHERE id=?", (sid,))
        self.conn.commit()
        body = self.client(login=False).get(self.path("systemtest")).json()
        self.assertEqual(body["submissions"], {
            "total": 1, "done": 1, "running": 0})
