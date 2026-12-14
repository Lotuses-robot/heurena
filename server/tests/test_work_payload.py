"""The `/work` payload: the contract's §1.1, field by field.

This is the wire between two repositories. The driver (`heurena-sandbox`)
consumes this JSON and nothing else, so a field renamed here is a driver that
rejects every evaluation -- and the failure shows up as "no games are being
played", not as an error anybody can trace back to a key name.

Three properties are worth more than the shape itself:

* **Z1 is closed.** A submission may be named anything (once zip or model
  upload arrives, it can be called `judge.py`); it must not appear in
  `judge.files` and must not appear anywhere the judge's directory is built
  from. The player's only entry point is `players.<side>.source`.
* **`resources` reach both sides.** Contract §1.3 ③: a resource like
  `renju.py` is a file the *player* may `import`, so the driver needs it in
  every player's directory as well as the judge's.
* **`modelRef` is the model's sha256, never bytes or a path.** A model is up to
  64 MiB; inlining it was the reason the old payload reached 171 MiB and the
  whole isolate migration exists (`internal/01-沙箱与执行层/最终架构-isolate.md` §3.5). A path would name
  one machine's disk in a payload that crosses between two.
"""

import json
import os
import sqlite3
import tempfile
import unittest

from heurena_server.core import accounts, clock, db, packs
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import api as versus_api, store
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
TOKEN = "e" * 64

META = {
    "title": "五子棋",
    "kind": "versus",
    "statement": "statement.md",
    "judge": "judge.py",
    "startsAt": "2026-01-01T00:00:00Z",
    "endsAt": "2027-01-01T00:00:00Z",
    "limits": {"cpuMs": 10000, "wallMs": 60000,
               "playerMemMb": 512, "procLimit": 8},
    "judgeMemMb": 96,
    "resources": ["renju.py"],
}


def write(root, name, content):
    with open(os.path.join(root, name), "w", encoding="utf-8") as f:
        f.write(content)


class WorkCase(unittest.TestCase):
    """A real pack on disk, a real database, one claimed record."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.problems = os.path.join(self.root, "problems")
        self.models = os.path.join(self.root, "models")
        pack = os.path.join(self.problems, "gomoku")
        os.makedirs(pack)
        os.makedirs(self.models)
        write(pack, "statement.md", "# 五子棋")
        write(pack, "judge.py", "print('judge')\n")
        write(pack, "renju.py", "RULES = 1\n")
        write(pack, "meta.json", json.dumps(META, ensure_ascii=False))

        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at)"
                " VALUES (?,?,?)", (accounts.hash_token(TOKEN), "t", NOW))
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,total_memory_mb,"
                " fingerprint,loaded_at)"
                " VALUES ('gomoku','G','versus','statement.md','judge.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',1120,"
                " 'fp',?)", (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (1,'alice','x',?)", (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (2,'bob','x',?)", (NOW,))

        dispatch_api.configure(
            handlers={}, problems_dir=self.problems, advancers={})
        dispatch_api.configure_models_dir(self.models)

    def tearDown(self):
        self._tmp.cleanup()
        self.conn.close()

    # ── helpers ──────────────────────────────────────────────────────────────

    def submit(self, user_id, *, code="print(1)\n", language="python",
               model=None, track="main"):
        """Submit, and write the blob the route would write.

        `put_submission` reports the hash; writing the file belongs to the
        composition point, which owns the directory. Without this the
        `modelRef` path would exist in the payload but point at nothing.
        """
        with db.transaction(self.conn) as cur:
            result = versus_api.put_submission(
                cur, user_id=user_id, problem_id="gomoku", track=track,
                code=code, language=language, now=NOW, max_bytes=256 * 1024,
                model=model)
            if model:
                store.write_model_file(
                    self.models, digest=result["modelHash"], content=model)
        return result

    def start_game(self, *, files=None, players=2):
        """A record with the versus files a real game would have."""
        if files is None:
            files = {
                "player_a.py": {"submissionId": self.submit(1)["id"]},
                "player_b.py": {"submissionId": self.submit(2)["id"]},
            }
        with db.transaction(self.conn) as cur:
            records.create(cur, problem_id="gomoku", seed="s3ed", files=files,
                           players=players, now=NOW)

    def payload(self, **kwargs):
        dispatch = dispatch_api.work(
            self.cur, token=TOKEN, now=NOW, grace_seconds=30,
            resolve_files=versus_api.resolve_files, **kwargs)
        self.assertIsNotNone(dispatch, "nothing was claimed")
        return dispatch.payload


class TestShape(WorkCase):
    """Every top-level key, and nothing else."""

    def test_the_top_level_keys_are_exactly_the_contract(self):
        self.start_game()
        payload = self.payload()
        self.assertEqual(
            set(payload),
            {"evaluationId", "key", "judge", "players", "models", "limits",
             "judgeMemMb", "evaluationWallMs", "maxPlayers"},
            "the driver validates every key; an extra or missing one is a "
            "rejected evaluation")

    def test_evaluation_id_is_a_string_of_the_record_id(self):
        self.start_game()
        payload = self.payload()
        row = self.cur.execute("SELECT MAX(id) FROM records").fetchone()[0]
        self.assertEqual(payload["evaluationId"], str(row))

    def test_the_key_is_what_the_record_holds(self):
        self.start_game()
        payload = self.payload()
        stored = self.cur.execute(
            "SELECT key FROM records WHERE id=?",
            (int(payload["evaluationId"]),)).fetchone()[0]
        self.assertEqual(payload["key"], stored)

    def test_max_players_is_the_records(self):
        self.start_game()
        self.assertEqual(self.payload()["maxPlayers"], 2)


class TestJudgeBlock(WorkCase):
    """`judge: {entry, files}` -- the pack's files and only those."""

    def test_the_entry_is_the_packs_judge(self):
        self.start_game()
        self.assertEqual(self.payload()["judge"]["entry"], "judge.py")

    def test_the_entry_is_inside_files(self):
        """The driver requires it (`契约` §1.2), and a judge that is not in
        the map it is copied to would never run."""
        self.start_game()
        judge = self.payload()["judge"]
        self.assertIn(judge["entry"], judge["files"])

    def test_the_files_hold_the_entry_and_the_resources(self):
        self.start_game()
        files = self.payload()["judge"]["files"]
        self.assertIn("judge.py", files)
        self.assertIn("renju.py", files)
        self.assertEqual(files["renju.py"], "RULES = 1\n")

    def test_the_statement_is_not_shipped_to_the_judge(self):
        self.start_game()
        self.assertNotIn("statement.md", self.payload()["judge"]["files"])

    def test_the_seed_reaches_the_judge(self):
        """The judge reads `heurena.json` for who plays black; it has nowhere
        else to come from in the new shape."""
        self.start_game()
        files = self.payload()["judge"]["files"]
        self.assertIn("heurena.json", files)
        self.assertEqual(json.loads(files["heurena.json"]), {"seed": "s3ed"})


class TestPlayersBlock(WorkCase):
    """`players.<side>.{source, language, modelRef, resources}`."""

    def test_both_sides_carry_their_source_and_language(self):
        self.start_game()
        players = self.payload()["players"]
        self.assertEqual(set(players), {"a", "b"})
        self.assertEqual(players["a"]["source"], "print(1)\n")
        self.assertEqual(players["a"]["language"], "python")
        self.assertEqual(players["b"]["language"], "python")

    def test_a_cpp_player_names_cpp(self):
        files = {
            "player_a.cpp": {"submissionId": self.submit(
                1, code="int main(){}", language="cpp")["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        players = self.payload()["players"]
        self.assertEqual(players["a"]["language"], "cpp")
        self.assertEqual(players["a"]["source"], "int main(){}")
        self.assertEqual(players["b"]["language"], "python")

    def test_a_player_with_no_model_has_a_null_ref(self):
        self.start_game()
        players = self.payload()["players"]
        self.assertIsNone(players["a"]["modelRef"])
        self.assertIsNone(players["b"]["modelRef"])

    def test_no_player_key_says_model_id(self):
        """`modelId` is an internal step; the wire field is `modelRef`."""
        self.start_game()
        for side, player in self.payload()["players"].items():
            self.assertNotIn("modelId", player, side)


class TestResourcesReachBothSides(WorkCase):
    """Contract §1.3 ③: `meta.json`'s resources go to the judge **and** the
    players.

    The player half is not optional: `renju.py` is a module the statement tells
    players they may `import`, and it arrives only because the driver copies it
    into each player's sandbox directory. The server has to name it, or nothing
    does.
    """

    def test_every_player_names_the_declared_resources(self):
        self.start_game()
        for side, player in self.payload()["players"].items():
            self.assertEqual(player["resources"], ["renju.py"], side)

    def test_a_pack_with_no_resources_gives_each_player_an_empty_list(self):
        path = os.path.join(self.problems, "gomoku", "meta.json")
        meta = dict(META)
        meta["resources"] = []
        write(self.problems, "gomoku/meta.json", json.dumps(meta))
        self.start_game()
        for side, player in self.payload()["players"].items():
            self.assertEqual(player["resources"], [], side)


class TestZ1(WorkCase):
    """A submission can be named anything; it must not become the judge.

    This is the security property, not a shape check. Before the migration the
    payload was `{**pack_files, **player_files}`, so a submission whose record
    entry was called `judge.py` won the merge and ran as the judge -- as root,
    outside the sandbox, holding the RPC socket. There is no merge any more.
    """

    def test_a_submission_named_judge_py_cannot_enter_judge_files(self):
        # The record's `files` is where a filename could come from; a versus
        # record writes `player_a.py`, but a hand-written or future
        # problem-type record could say anything.
        poisoned = {
            "judge.py": {"submissionId": self.submit(
                1, code="print('pwned')")["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=poisoned)
        judge = self.payload()["judge"]

        self.assertEqual(judge["files"]["judge.py"], "print('judge')\n",
                         "the pack's own judge must win")
        self.assertNotIn("pwned", json.dumps(judge["files"]))

    def test_a_submission_named_after_a_resource_cannot_enter_judge_files(self):
        poisoned = {
            "renju.py": {"submissionId": self.submit(
                1, code="EVIL = True")["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=poisoned)
        judge = self.payload()["judge"]
        self.assertEqual(judge["files"]["renju.py"], "RULES = 1\n")

    def test_a_submission_named_judge_py_has_nowhere_to_go(self):
        """Not just `judge.files`: it must not become a player either.

        `resolve_files` only accepts `player_<side>.<supported suffix>`, so a
        record entry called `judge.py` is dropped rather than renamed into a
        side.
        """
        poisoned = {
            "judge.py": {"submissionId": self.submit(
                1, code="print('pwned')")["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=poisoned)
        payload = self.payload()
        self.assertEqual(set(payload["players"]), {"b"})
        self.assertNotIn("pwned", json.dumps(payload["judge"]))

    def test_the_players_block_never_carries_a_filename(self):
        """The contract has no field for one; a player is a side and a source.
        If a filename ever came back, the driver could be told what to call a
        file in the judge's directory."""
        self.start_game()
        for player in self.payload()["players"].values():
            self.assertNotIn("files", player)
            self.assertNotIn("name", player)


class TestLimits(WorkCase):
    """`limits`, `judgeMemMb`, `evaluationWallMs` -- the numbers the driver
    enforces and the server checked."""

    def test_limits_is_the_packs_four_fields_verbatim(self):
        self.start_game()
        self.assertEqual(self.payload()["limits"], META["limits"])

    def test_judge_memory_is_the_packs(self):
        self.start_game()
        self.assertEqual(self.payload()["judgeMemMb"], 96)

    def test_judge_memory_defaults_to_64(self):
        meta = dict(META)
        del meta["judgeMemMb"]
        write(self.problems, "gomoku/meta.json", json.dumps(meta))
        self.start_game()
        self.assertEqual(self.payload()["judgeMemMb"], 64)

    def test_the_evaluation_clock_is_the_shared_derivation(self):
        """One definition (`packs.evaluation_wall_ms`), so `/work`,
        `checkpack` and the record's deadline cannot disagree."""
        self.start_game()
        payload = self.payload()
        self.assertEqual(
            payload["evaluationWallMs"],
            packs.evaluation_wall_ms(META["limits"]))

    def test_the_evaluation_clock_is_strictly_above_twice_the_player_clock(self):
        """The contract's rule (§1.2), on the wire value itself."""
        self.start_game()
        payload = self.payload()
        self.assertGreater(
            payload["evaluationWallMs"],
            packs.EVALUATION_WALL_MULTIPLE * payload["limits"]["wallMs"])

    def test_the_record_deadline_covers_the_evaluation(self):
        """A deadline shorter than the evaluation would reclaim a record while
        the driver is still running it, and re-dispatch the same game."""
        self.start_game()
        payload = self.payload()
        row = self.cur.execute(
            "SELECT dispatched_at, deadline_at FROM records WHERE id=?",
            (int(payload["evaluationId"]),)).fetchone()
        span = (clock.parse(row[1]) - clock.parse(row[0])).total_seconds()
        self.assertGreaterEqual(span * 1000, payload["evaluationWallMs"])
        self.assertGreaterEqual(span * 1000,
                                payload["evaluationWallMs"] + 30 * 1000 - 1000,
                                "the deadline also has to leave the key's "
                                "grace for the return trip")


class TestModelRef(WorkCase):
    """3.4: the model travels as its sha256, never as bytes or a path."""

    def test_a_player_with_a_model_gets_its_hash(self):
        submitted = self.submit(1, model=b"WEIGHTS")
        files = {
            "player_a.py": {"submissionId": submitted["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        ref = self.payload()["players"]["a"]["modelRef"]
        self.assertEqual(ref, store.model_of(self.cur, submitted["id"])["hash"])
        self.assertRegex(ref, r"\A[0-9a-f]{64}\Z")

    def test_the_hash_names_a_file_the_server_kept(self):
        """The same hash is what the download endpoint reads from disk."""
        submitted = self.submit(1, model=b"WEIGHTS")
        files = {
            "player_a.py": {"submissionId": submitted["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        ref = self.payload()["players"]["a"]["modelRef"]
        with open(os.path.join(self.models, f"{ref}.bin"), "rb") as f:
            self.assertEqual(f.read(), b"WEIGHTS")

    def test_the_bytes_never_appear_in_the_payload(self):
        submitted = self.submit(1, model=b"SECRET-WEIGHTS")
        files = {
            "player_a.py": {"submissionId": submitted["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        body = json.dumps(self.payload())
        self.assertNotIn("SECRET-WEIGHTS", body)
        self.assertNotIn("base64", body)
        self.assertNotIn(self.models, body)

    def test_a_collected_model_is_null_rather_than_a_hash_nobody_can_fetch(self):
        """The row survives collection, so a stale reference is possible. A
        hash the endpoint answers 404 for would fail the player's spawn, and a
        collected model is not the player's fault."""
        submitted = self.submit(1, model=b"WEIGHTS")
        files = {
            "player_a.py": {"submissionId": submitted["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        # The player resubmits without a model, and nothing references the old
        # submission any more -- the record was made above, so make one that
        # is not in flight.
        with db.transaction(self.conn) as cur:
            cur.execute("UPDATE records SET state='finished'")
            cur.execute("UPDATE submissions SET is_active=0 WHERE id=?",
                        (submitted["id"],))
            store.collect_models(cur)
        with db.transaction(self.conn) as cur:
            records.create(cur, problem_id="gomoku", seed="s", files=files,
                           players=2, now=NOW)
        self.assertIsNone(self.payload()["players"]["a"]["modelRef"])


class TestModelManifest(WorkCase):
    """`models`: the hashes this dispatch needs, and how many bytes each is.

    The byte count is the reason the manifest exists: the prefetch window is
    derived from it, and only this side knows it (`docs/模型就绪预取.md`).
    """

    def game_with_models(self, *, a=b"A-WEIGHTS", b=None):
        files = {
            "player_a.py": {"submissionId": self.submit(1, model=a)["id"]},
            "player_b.py": {"submissionId": self.submit(2, model=b)["id"]},
        }
        self.start_game(files=files)
        return self.payload()

    def test_a_modelless_dispatch_carries_an_empty_manifest(self):
        self.start_game()
        self.assertEqual(self.payload()["models"], [])

    def test_one_model_is_named_with_its_size(self):
        payload = self.game_with_models()
        self.assertEqual(payload["models"], [
            {"hash": payload["players"]["a"]["modelRef"], "bytes": len(b"A-WEIGHTS")}])

    def test_two_different_models_are_both_named(self):
        payload = self.game_with_models(b=b"B-WEIGHTS-LONGER")
        self.assertEqual(len(payload["models"]), 2)
        by_hash = {m["hash"]: m["bytes"] for m in payload["models"]}
        self.assertEqual(by_hash[payload["players"]["a"]["modelRef"]], len(b"A-WEIGHTS"))
        self.assertEqual(by_hash[payload["players"]["b"]["modelRef"]],
                         len(b"B-WEIGHTS-LONGER"))

    def test_the_same_model_on_both_sides_is_named_once(self):
        """The driver downloads one copy and both players read it; counting the
        bytes twice would double a window that is already an hour long."""
        payload = self.game_with_models(b=b"A-WEIGHTS")
        self.assertEqual(payload["players"]["a"]["modelRef"],
                         payload["players"]["b"]["modelRef"])
        self.assertEqual(payload["models"], [
            {"hash": payload["players"]["a"]["modelRef"], "bytes": len(b"A-WEIGHTS")}])

    def test_a_collected_model_is_not_in_the_manifest(self):
        submitted = self.submit(1, model=b"WEIGHTS")
        files = {
            "player_a.py": {"submissionId": submitted["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        with db.transaction(self.conn) as cur:
            cur.execute("UPDATE records SET state='finished'")
            cur.execute("UPDATE submissions SET is_active=0 WHERE id=?",
                        (submitted["id"],))
            store.collect_models(cur)
        with db.transaction(self.conn) as cur:
            records.create(cur, problem_id="gomoku", seed="s", files=files,
                           players=2, now=NOW)
        payload = self.payload()
        self.assertIsNone(payload["players"]["a"]["modelRef"])
        self.assertEqual(payload["models"], [])

    def test_the_manifest_carries_no_bytes_and_no_path(self):
        payload = self.game_with_models(a=b"SECRET-WEIGHTS")
        body = json.dumps(payload["models"])
        self.assertNotIn("SECRET", body)
        self.assertNotIn(self.models, body)
        for entry in payload["models"]:
            self.assertEqual(set(entry), {"hash", "bytes"})


class TestPrefetchWindow(WorkCase):
    """The record's deadline while the driver is fetching bytes."""

    def deadline_span(self, payload):
        row = self.cur.execute(
            "SELECT dispatched_at, deadline_at FROM records WHERE id=?",
            (int(payload["evaluationId"]),)).fetchone()
        return (clock.parse(row[1]) - clock.parse(row[0])).total_seconds()

    def test_a_modelless_dispatch_keeps_the_evaluation_window(self):
        self.start_game()
        payload = self.payload()
        self.assertEqual(self.deadline_span(payload),
                         _ceil(payload["evaluationWallMs"]) + 30)

    def test_a_model_dispatch_gets_bytes_over_rate_plus_margin(self):
        model = b"W" * (5 * 1024 * 40)
        files = {
            "player_a.py": {"submissionId": self.submit(1, model=model)["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        payload = self.payload()
        self.assertEqual(self.deadline_span(payload), 40 + 120 + 30)

    def test_the_window_grows_with_the_bytes(self):
        spans = []
        for size in (1024, 5 * 1024 * 100):
            with db.transaction(self.conn) as cur:
                cur.execute("UPDATE records SET state='finished'")
            files = {
                "player_a.py": {"submissionId": self.submit(
                    1, model=b"W" * size)["id"]},
                "player_b.py": {"submissionId": self.submit(2)["id"]},
            }
            self.start_game(files=files)
            spans.append(self.deadline_span(self.payload()))
        self.assertLess(spans[0], spans[1])

    def test_a_tiny_model_still_gets_the_margin(self):
        files = {
            "player_a.py": {"submissionId": self.submit(1, model=b"W")["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        self.assertEqual(self.deadline_span(self.payload()), 1 + 120 + 30)

    def test_the_configured_rate_and_margin_are_what_is_used(self):
        dispatch_api.configure(
            handlers={}, problems_dir=self.problems, advancers={},
            prefetch_bytes_per_second=1024, prefetch_margin_seconds=7)
        self.addCleanup(dispatch_api.configure, handlers={},
                        problems_dir=self.problems, advancers={})
        files = {
            "player_a.py": {"submissionId": self.submit(
                1, model=b"W" * 4096)["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        self.assertEqual(self.deadline_span(self.payload()), 4 + 7 + 30)

    def test_the_server_window_outlasts_the_drivers(self):
        """The driver must give up and report before this side reclaims the
        record; a silent reclaim would re-dispatch the same download."""
        driver_rate = 10 * 1024
        driver_margin = 60
        model = b"W" * (5 * 1024 * 400)
        files = {
            "player_a.py": {"submissionId": self.submit(1, model=model)["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        self.start_game(files=files)
        server_span = self.deadline_span(self.payload())
        driver_span = len(model) // driver_rate + driver_margin
        self.assertGreater(server_span, driver_span)


def _ceil(milliseconds):
    return -(-milliseconds // 1000)


class TestLiteralRecords(WorkCase):
    """A record that stores code instead of a reference still produces sides.

    No resolver is passed for such a record (production always passes one, but
    a problem type that stores literal files needs none).
    """

    def test_literal_player_files_become_sides(self):
        self.start_game(files={"player_a.py": "A", "player_b.py": "B"})
        payload = dispatch_api.work(
            self.cur, token=TOKEN, now=NOW, grace_seconds=30).payload
        self.assertEqual(payload["players"]["a"]["source"], "A")
        self.assertEqual(payload["players"]["b"]["source"], "B")
        self.assertIsNone(payload["players"]["a"]["modelRef"])

    def test_a_literal_non_player_file_is_not_a_side(self):
        self.start_game(files={"judge.py": "EVIL", "player_a.py": "A"})
        payload = dispatch_api.work(
            self.cur, token=TOKEN, now=NOW, grace_seconds=30).payload
        self.assertEqual(set(payload["players"]), {"a"})


if __name__ == "__main__":
    unittest.main()