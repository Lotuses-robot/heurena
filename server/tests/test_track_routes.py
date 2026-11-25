"""The routes, end to end: `/tracks/{track}/…` and the problem payloads.

The unit tests in test_tracks cover the rules; this covers the wire. Three
things can only be checked here:

* the old track-less paths are gone rather than shadowed;
* an unknown track is a 404 with a stable code, not a 500 or an empty table;
* the problem page carries one "mine" entry per declared track, and an
  anonymous visitor gets `null` for the whole thing.
"""

import json
import os
import sqlite3
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db

PACKS = os.path.join(os.path.dirname(__file__), "..", "problems")
NOW = "2026-11-19T00:00:00Z"
TWO_TRACKS = '[{"id":"ai","name":"AI","rule":"不限制写法。"},{"id":"human","name":"人类","rule":"只能人类自己写。"}]'


class TrackRouteCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.token = "b" * 43
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " tracks,fingerprint,loaded_at)"
                " VALUES ('gomoku','五子棋','versus','statement.md','judge.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',60000,512,?,"
                " 'fp',?)", (TWO_TRACKS, NOW))
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('alice','x',?)", (NOW,))
            uid = cur.lastrowid
            cur.execute("INSERT INTO sessions (token_hash,user_id,created_at,"
                        "last_seen_at,expires_at) VALUES (?,?,?,?,?)",
                        (accounts.hash_token(self.token), uid,
                         NOW, NOW, "2027-11-19T00:00:00Z"))
        self.app = create_app(db_path=":memory:", cfg=config_module.Config(),
                              problems_dir=PACKS, conn=self.conn)

    def tearDown(self):
        self.conn.close()

    def client(self, *, login=True):
        client = TestClient(self.app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        if login:
            client.cookies.set("heurena_session", self.token)
        return client


class TestTheProblemPayload(TrackRouteCase):
    def test_a_future_problem_is_upcoming(self):
        """The start time is the problem's, not a track's (L48).

        Regression: the track list used to carry its own status, computed with
        `now` in place of the problem's `starts_at` -- so a problem that had
        not started listed every track as `ongoing`. The status is gone from
        the track list; this pins the problem's own answer.
        """
        with db.transaction(self.conn) as cur:
            cur.execute("UPDATE problems SET starts_at=?",
                        ("2027-01-01T00:00:00Z",))
        body = self.client().get("/api/problem").json()
        (problem,) = body["items"]
        self.assertEqual(problem["status"], "upcoming")

    def test_the_page_agrees_with_the_list(self):
        with db.transaction(self.conn) as cur:
            cur.execute("UPDATE problems SET starts_at=?",
                        ("2027-01-01T00:00:00Z",))
        page = self.client().get("/api/problem/gomoku").json()
        self.assertEqual(page["status"], "upcoming")

    def test_tracks_carry_no_status(self):
        body = self.client().get("/api/problem").json()
        (problem,) = body["items"]
        self.assertEqual([t["id"] for t in problem["tracks"]], ["ai", "human"])
        self.assertEqual(problem["status"], "ongoing")
        for track in problem["tracks"]:
            self.assertNotIn("status", track)

    def test_a_problem_is_ended_only_when_every_track_is(self):
        """One frozen track does not end the problem; both do."""
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO rating_snapshots (problem_id,user_id,track,"
                " rating,rank,frozen_at) VALUES ('gomoku',1,'ai',1500,1,?)",
                (NOW,))
        body = self.client().get("/api/problem").json()
        self.assertEqual(body["items"][0]["status"], "ongoing")
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO rating_snapshots (problem_id,user_id,track,"
                " rating,rank,frozen_at) VALUES ('gomoku',1,'human',1500,1,?)",
                (NOW,))
        body = self.client().get("/api/problem").json()
        self.assertEqual(body["items"][0]["status"], "ended")

    def test_the_page_carries_the_rule_text(self):
        body = self.client().get("/api/problem/gomoku").json()
        rules = {t["id"]: t.get("rule") for t in body["tracks"]}
        self.assertIn("人类", rules["human"])
        self.assertIn("不限制", rules["ai"])

    def test_the_page_is_identical_logged_in_and_out(self):
        """L53: no session data, so the response cannot depend on a session.

        Asserting equality rather than "has no myTracks" is the point: it
        fails if *any* session-derived field comes back, not just the ones
        this test remembers to name.
        """
        with_login = self.client().get("/api/problem/gomoku").json()
        anonymous = self.client(login=False).get("/api/problem/gomoku").json()
        self.assertEqual(with_login, anonymous)

    def test_the_removed_fields_are_gone(self):
        """`myTracks`/`myGames` each have their own endpoint now (L53)."""
        body = self.client().get("/api/problem/gomoku").json()
        for field in ("myTracks", "myGames", "mysubmission", "myMatch"):
            self.assertNotIn(field, body)

    def test_the_problem_declares_its_kind(self):
        """`kind` is the problem's type, and a client needs it to know which
        interface to render. It is written once from the pack, like the track
        list, so it never drifts."""
        listed = self.client().get("/api/problem").json()["items"][0]
        detail = self.client().get("/api/problem/gomoku").json()
        self.assertEqual(listed["kind"], "versus")
        self.assertEqual(detail["kind"], "versus")

    def test_the_public_parts_are_still_there(self):
        body = self.client(login=False).get("/api/problem/gomoku").json()
        self.assertEqual([t["id"] for t in body["tracks"]], ["ai", "human"])
        self.assertIn("五子棋", body["statement"])


class TestSubmissions(TrackRouteCase):
    def put(self, track, code="code"):
        return self.client().put(
            f"/api/problem/gomoku/tracks/{track}/mysubmission",
            json={"code": code})

    def test_each_track_accepts_and_identifies_its_own_code(self):
        """The response names the program without returning it (L64)."""
        self.assertEqual(self.put("ai", "ai code").status_code, 200)
        self.assertEqual(self.put("human", "human code").status_code, 200)
        ai = self.client().get(
            "/api/problem/gomoku/tracks/ai/mysubmission").json()
        human = self.client().get(
            "/api/problem/gomoku/tracks/human/mysubmission").json()
        self.assertNotIn("code", ai, "the source is not handed back")
        # Different programs, different digests.
        self.assertNotEqual(ai["codeHash"], human["codeHash"])
        self.assertEqual(len(ai["codeHash"]), 64)

    def test_the_source_is_never_returned(self):
        """L64: the server identifies programs, it does not hand them back.

        The old response carried `code`, which made this endpoint the one way
        to recover a submission. That is gone: a client keeps its own copy,
        and the hash is enough to tell "unchanged" from "different".

        **The exact key set is asserted on purpose.** It is a lock, not a
        convenience: a field added here without thinking would be a way to
        leak the source back out. The model fields below were added
        deliberately (v11) and carry no content -- size and hash only.
        """
        self.put("ai", "print('secret algorithm')")
        body = self.client().get(
            "/api/problem/gomoku/tracks/ai/mysubmission").json()
        self.assertNotIn("code", body)
        self.assertNotIn("secret algorithm", json.dumps(body))
        # `language` joined the identity fields in v9: it names what the
        # program is written in, not what it says.
        #
        # `model*` and `quota*` joined in v11. Reusing the last model is the
        # default on resubmit, so a freshly loaded page has to be able to say
        # whether one is attached and how much quota is gone -- quota is never
        # refunded, so not showing it is how someone overruns it.
        self.assertEqual(set(body), {"id", "codeHash", "submittedAt",
                                     "sizeBytes", "language", "frozen",
                                     "modelBytes", "modelHash",
                                     "quotaUsedBytes", "quotaTotalBytes"})
        self.assertEqual(body["language"], "python")
        self.assertEqual(body["modelBytes"], 0)
        self.assertIsNone(body["modelHash"])

    def test_an_unknown_track_is_404(self):
        response = self.put("nope")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "track_not_found")

    def test_the_old_path_is_gone(self):
        """Not shadowed, not aliased: a client still calling it must notice."""
        self.assertEqual(
            self.client().put("/api/problem/gomoku/submission",
                              json={"code": "x"}).status_code, 404)

    def test_submission_before_another_tracks_submission_is_404(self):
        self.put("ai")
        response = self.client().get(
            "/api/problem/gomoku/tracks/human/mysubmission")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "no_submission")


class TestMatching(TrackRouteCase):
    def setUp(self):
        super().setUp()
        for track in ("ai", "human"):
            self.client().put(
                f"/api/problem/gomoku/tracks/{track}/mysubmission",
                json={"code": "code"})

    def test_two_tracks_can_both_queue(self):
        ai = self.client().post("/api/problem/gomoku/tracks/ai/match", json={})
        human = self.client().post("/api/problem/gomoku/tracks/human/match", json={})
        self.assertEqual(ai.status_code, 201)
        self.assertEqual(human.status_code, 201)
        self.assertEqual(ai.json()["match"]["track"], "ai")
        self.assertEqual(human.json()["match"]["track"], "human")

    def test_a_second_match_on_the_same_track_is_refused(self):
        self.client().post("/api/problem/gomoku/tracks/ai/match", json={})
        again = self.client().post("/api/problem/gomoku/tracks/ai/match", json={})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.json()["error"]["code"], "match_already_active")

    def test_the_match_lookup_is_per_track(self):
        self.client().post("/api/problem/gomoku/tracks/ai/match", json={})
        body = self.client().get(
            "/api/problem/gomoku/tracks/human/match").json()
        self.assertIsNone(body["match"],
                          "the human track has no match of its own")

    def test_cancel_is_per_track(self):
        self.client().post("/api/problem/gomoku/tracks/ai/match", json={})
        self.client().post("/api/problem/gomoku/tracks/human/match", json={})
        self.assertEqual(
            self.client().delete(
                "/api/problem/gomoku/tracks/human/match").status_code, 204)
        still = self.client().get(
            "/api/problem/gomoku/tracks/ai/match").json()["match"]
        self.assertIsNotNone(still)


class TestLadders(TrackRouteCase):
    def test_both_ladder_endpoints_exist_per_track(self):
        for track in ("ai", "human"):
            for suffix in ("", "/live"):
                response = self.client(login=False).get(
                    f"/api/problem/gomoku/tracks/{track}/ladder{suffix}")
                self.assertEqual(response.status_code, 200, suffix)
                self.assertEqual(response.json()["items"], [])

    def test_an_unknown_track_is_404_on_either(self):
        for suffix in ("", "/live"):
            response = self.client(login=False).get(
                f"/api/problem/gomoku/tracks/nope/ladder{suffix}")
            self.assertEqual(response.status_code, 404)

    def test_the_old_ladder_path_is_gone(self):
        self.assertEqual(
            self.client(login=False).get(
                "/api/problem/gomoku/ladder").status_code, 404)


class TestGameHistory(TrackRouteCase):
    BASE = "/api/problem/gomoku/tracks/ai/games"

    def test_the_track_is_in_the_path(self):
        response = self.client().get(self.BASE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"], [])

    def test_the_old_problem_level_path_is_gone(self):
        """L54: a feed belongs to a track, so the track-less route is a 404.

        Not aliased: a client still calling the old URL must notice, rather
        than silently reading one track's games as if they were the whole
        problem's.
        """
        self.assertEqual(
            self.client().get("/api/problem/gomoku/games").status_code, 404)

    def test_an_unknown_track_is_404(self):
        response = self.client().get("/api/problem/gomoku/tracks/nope/games")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "track_not_found")

    def test_without_by_the_payload_names_nobody(self):
        body = self.client().get(self.BASE).json()
        self.assertNotIn("username", body,
                         "a feed belongs to nobody, so it names nobody")

    def test_by_is_accepted_for_a_real_user(self):
        with db.transaction(self.conn) as cur:
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('bob','x',?)", (NOW,))
        response = self.client().get(self.BASE, params={"by": "bob"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 0)

    def test_by_an_unknown_user_is_404(self):
        response = self.client().get(self.BASE, params={"by": "ghost"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "user_not_found")

    def test_anonymous_cannot_read_any_history(self):
        """L52: login is required, even for someone else's record."""
        for params in ({}, {"by": "alice"}):
            response = self.client(login=False).get(self.BASE, params=params)
            self.assertEqual(response.status_code, 401, str(params))

    def test_the_page_size_defaults_to_twenty(self):
        body = self.client().get(self.BASE).json()
        self.assertEqual(body["limit"], 20)


class TestPackView(TrackRouteCase):
    """L57: the pack ships its own renderer and the platform serves it."""

    def test_the_view_is_served_as_javascript(self):
        response = self.client().get("/api/problem/gomoku/view.js")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith(
            "text/javascript"), response.headers["content-type"])

    def test_it_is_the_packs_file(self):
        import os
        with open(os.path.join(PACKS, "gomoku", "view.js"), "rb") as f:
            on_disk = f.read()
        response = self.client().get("/api/problem/gomoku/view.js")
        self.assertEqual(response.content, on_disk)

    def test_anonymous_is_401(self):
        self.assertEqual(
            self.client(login=False).get(
                "/api/problem/gomoku/view.js").status_code, 401)

    def test_an_unknown_problem_is_404(self):
        self.assertEqual(
            self.client().get("/api/problem/ghost/view.js").status_code, 404)


class TestGameDetailRoute(TrackRouteCase):
    """`/problems/{id}/record/{rid}` -- the id alone names the game (L59)."""

    def test_an_unknown_record_is_404(self):
        response = self.client().get("/api/problem/gomoku/record/99999")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "game_not_found")

    def test_an_unknown_problem_is_404(self):
        response = self.client().get("/api/problem/ghost/record/1")
        self.assertEqual(response.status_code, 404)

    def test_anonymous_is_401(self):
        response = self.client(login=False).get(
            "/api/problem/gomoku/record/1")
        self.assertEqual(response.status_code, 401)

    def test_the_track_segment_is_gone(self):
        """Not aliased: the track added nothing the id did not already say."""
        self.assertEqual(
            self.client().get(
                "/api/problem/gomoku/tracks/ai/games/1").status_code, 404)


if __name__ == "__main__":
    unittest.main()

class TestPlayerHistory(TrackRouteCase):
    """L64: one player's timeline -- submissions and games, sorted."""

    BASE = "/api/problem/gomoku/tracks/ai/history"

    def submit(self, code="print(1)"):
        return self.client().put(
            "/api/problem/gomoku/tracks/ai/mysubmission",
            json={"code": code}).json()

    def test_the_timeline_has_both_event_types(self):
        self.submit("# mine")
        body = self.client().get(self.BASE, params={"by": "alice"}).json()
        self.assertEqual(body["total"], 1)
        event = body["items"][0]
        self.assertEqual(event["type"], "submit")
        self.assertIn("submissionId", event)
        self.assertIn("sizeBytes", event)

    def test_by_is_required(self):
        """A timeline has one subject; there is no merged feed of everyone."""
        self.assertEqual(self.client().get(self.BASE).status_code, 422)

    def test_an_unknown_user_is_404(self):
        response = self.client().get(self.BASE, params={"by": "ghost"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "user_not_found")

    def test_anonymous_is_401(self):
        self.assertEqual(
            self.client(login=False).get(
                self.BASE, params={"by": "alice"}).status_code, 401)

    def test_another_players_timeline_is_readable(self):
        """Rating and submission times are public; the code is not, and it is
        not in this payload at all."""
        with db.transaction(self.conn) as cur:
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('bob','x',?)", (NOW,))
        response = self.client().get(self.BASE, params={"by": "bob"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"], [])




class TestSubmissionStats(TrackRouteCase):
    """`/stats?submission=<id>`: one program's complete record (L64)."""

    def submit(self, code="print(1)"):
        return self.client().put(
            "/api/problem/gomoku/tracks/ai/mysubmission",
            json={"code": code}).json()

    def test_a_fresh_submission_reports_zeros(self):
        created = self.submit()
        body = self.client().get(
            f"/api/problem/gomoku/submission/{created['id']}").json()
        self.assertEqual(body["submissionId"], created["id"])
        self.assertEqual(body["games"], 0)
        self.assertEqual(body["outcomes"],
                         {"win": 0, "loss": 0, "draw": 0,
                          "violation": 0, "no_contest": 0})
        self.assertNotIn("winRate", body,
                         "the API sends counts, not ratios (L64)")
        self.assertIsNone(body["firstGameAt"])
        self.assertEqual(len(body["codeHash"]), 64)

    def test_the_identity_fields_match_what_was_submitted(self):
        """The digest and size describe *that* program, and agree everywhere.

        Regression guard for v8: these used to be recomputed from the source
        on every read, so any reader could not disagree. Now they are stored,
        and three paths read them -- PUT's echo, GET `/mysubmission`, and this
        stats route. All three must report the same numbers, and `sizeBytes`
        must be UTF-8 bytes rather than a character count.
        """
        import hashlib

        code = "print('统计')"
        created = self.submit(code)
        body = self.client().get(
            f"/api/problem/gomoku/submission/{created['id']}").json()
        mine = self.client().get(
            "/api/problem/gomoku/tracks/ai/mysubmission").json()

        expected_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        expected_size = len(code.encode("utf-8"))
        for seen in (created, body, mine):
            self.assertEqual(seen["codeHash"], expected_hash)
            self.assertEqual(seen["sizeBytes"], expected_size)

    def test_an_unknown_submission_is_404(self):
        response = self.client().get(
            "/api/problem/gomoku/submission/99999")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"],
                         "submission_not_found")

    def test_a_submission_on_another_problem_is_404(self):
        """The id space is shared; the problem in the path is the scope."""
        created = self.submit()
        response = self.client().get(
            f"/api/problem/gomoku-reverse/submission/{created['id']}")
        self.assertEqual(response.status_code, 404)

    def test_the_plain_call_is_unchanged(self):
        """The problem-wide aggregate is still there."""
        body = self.client().get("/api/problem/gomoku/stats").json()
        self.assertIn("outcomes", body)
        self.assertIn("reasons", body)
        self.assertNotIn("submissionId", body)


class TestBareSubmissionPath(TrackRouteCase):
    """There is no submission listing, and the path says so."""

    def test_the_bare_collection_is_404(self):
        """`/submission` without an id names no resource.

        A listing would either publish every program or return an empty list
        that looks like "nobody submitted". Neither is true, so the route
        does not exist.
        """
        self.assertEqual(
            self.client().get("/api/problem/gomoku/submission").status_code,
            404)


class TestStatsHasNoPlayerMode(TrackRouteCase):
    """L64: a person's record is a different resource, not a filter here."""

    def test_by_is_not_accepted(self):
        """An unknown query parameter is ignored by FastAPI, so the check is
        that the response is the same as without it -- the platform-wide
        numbers, not that player's."""
        plain = self.client().get("/api/problem/gomoku/stats").json()
        with_by = self.client().get(
            "/api/problem/gomoku/stats", params={"by": "alice"}).json()
        self.assertEqual(plain, with_by,
                         "`by` must not change the answer (L64)")


class TestSubmissionCodeIsForItsAuthor(TrackRouteCase):
    """L64: the source travels with the submission, but only to its author."""

    def submit(self, code="print('mine')"):
        return self.client().put(
            "/api/problem/gomoku/tracks/ai/mysubmission",
            json={"code": code}).json()

    def as_bob(self):
        with db.transaction(self.conn) as cur:
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('bob','x',?)", (NOW,))
            bob = cur.lastrowid
            cur.execute("INSERT INTO sessions (token_hash,user_id,created_at,"
                        " last_seen_at,expires_at) VALUES (?,?,?,?,?)",
                        (accounts.hash_token("c" * 43), bob, NOW, NOW,
                         "2027-11-19T00:00:00Z"))
        bob_client = TestClient(self.app)
        bob_client.__enter__()
        self.addCleanup(bob_client.__exit__, None, None, None)
        bob_client.cookies.set("heurena_session", "c" * 43)
        return bob_client

    def url(self, sid):
        return f"/api/problem/gomoku/submission/{sid}"

    def test_the_author_gets_the_code(self):
        created = self.submit("print('mine')")
        body = self.client().get(self.url(created["id"])).json()
        self.assertEqual(body["code"], "print('mine')")

    def test_another_player_does_not(self):
        created = self.submit("print('mine')")
        body = self.as_bob().get(self.url(created["id"])).json()
        self.assertNotIn("code", body)
        self.assertEqual(body["submissionId"], created["id"],
                         "the public record is still readable")

    def test_an_anonymous_reader_does_not(self):
        created = self.submit("print('mine')")
        body = self.client(login=False).get(self.url(created["id"])).json()
        self.assertNotIn("code", body)

    def test_mysubmission_still_has_no_code(self):
        """Two endpoints, two jobs: `mysubmission` identifies, this one
        hands the source to its author."""
        self.submit("print('mine')")
        body = self.client().get(
            "/api/problem/gomoku/tracks/ai/mysubmission").json()
        self.assertNotIn("code", body)


class TestSubmissionIdentityFields(TrackRouteCase):
    """PUT and GET must describe the same program the same way."""

    BASE = "/api/problem/gomoku/tracks/ai/mysubmission"

    def test_put_returns_the_hash_it_stored(self):
        put = self.client().put(self.BASE, json={"code": "print('x')"}).json()
        self.assertEqual(len(put["codeHash"]), 64)
        get = self.client().get(self.BASE).json()
        self.assertEqual(put["id"], get["id"])
        self.assertEqual(put["codeHash"], get["codeHash"])
        self.assertEqual(put["sizeBytes"], get["sizeBytes"])

    def test_a_different_program_hashes_differently(self):
        first = self.client().put(self.BASE, json={"code": "a"}).json()
        second = self.client().put(self.BASE, json={"code": "b"}).json()
        self.assertNotEqual(first["codeHash"], second["codeHash"])
        self.assertEqual(second["replacedId"], first["id"])


class TestTheBodyIsCapped(TrackRouteCase):
    """A JSON body over `json_max_bytes` is refused, not read.

    Every route used to `await request.body()` with no limit, so a single
    request could make the server allocate whatever the client felt like
    sending. The submission upload checked `Content-Length`; nothing else did.

    The 401 comes first on purpose: authentication runs before the body is
    read, so an anonymous caller never gets to make the server allocate
    anything. These pass a session for that reason.
    """

    BASE = "/api/problem/gomoku/tracks/ai/mysubmission"

    def test_an_oversized_body_is_rejected(self):
        big = "x" * (self.cfg.json_max_bytes + 1) if hasattr(self, "cfg") else "x" * (1024 * 1024 + 1)
        response = self.client().put(
            self.BASE, content=big,
            headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"]["code"], "body_too_large")

    def test_a_declared_length_over_the_cap_is_refused(self):
        # The header alone is enough; the body never has to arrive.
        response = self.client().put(
            self.BASE, content=b"{}",
            headers={"Content-Type": "application/json",
                     "Content-Length": str(1024 * 1024 + 1)})
        self.assertEqual(response.status_code, 413)

    def test_a_normal_body_still_works(self):
        response = self.client().put(self.BASE, json={"code": "print(1)"})
        self.assertNotEqual(response.status_code, 413)
