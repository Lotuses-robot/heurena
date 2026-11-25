"""`model.bin`: upload, quota, reuse and collection.

The three rules here came from the user and are not open to "optimisation":

* **Quota is charged per submission and never refunded.** Uploading the same
  bytes twice costs twice. The obvious implementation -- `SUM(size_bytes)`
  over `models` -- would deduplicate and quietly give the quota back.
* **Not uploading a model reuses the previous one.** Otherwise "I only fixed a
  typo" would cost the player their model, and their program would crash with
  a missing file rather than a rejected form.
* **Collection is "nothing can still need it", not "not the newest".** A
  player may resubmit while an opponent's game is in flight -- record #157 is
  the measured case -- and collecting on "newest" would leave that game with
  no model and charge the opponent a violation they did not commit.
"""

import json
import os
import sqlite3
import tempfile
import unittest

from heurena_server.core import accounts, db
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import api as versus_api, store
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
MIB = 1024 * 1024


class ModelCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.models = os.path.join(self._tmp.name, "models")
        os.makedirs(self.models)
        dispatch_api.configure_models_dir(self.models)

        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " tracks,fingerprint,loaded_at)"
                " VALUES ('p','P','versus','s.md','j.py','2026-01-01T00:00:00Z',"
                " '2027-01-01T00:00:00Z',40000,1120,"
                " '[{\"id\":\"main\",\"name\":\"M\"},"
                "   {\"id\":\"human\",\"name\":\"H\"}]','fp',?)", (NOW,))
            for uid, name in ((1, "alice"), (2, "bob")):
                cur.execute("INSERT INTO users (id,username,password_hash,"
                            "created_at) VALUES (?,?,?,?)",
                            (uid, name, "x", NOW))

    def tearDown(self):
        self._tmp.cleanup()
        self.conn.close()

    def submit(self, user_id=1, *, model=None, code="code", track="main",
               collected=None):
        """Submit through the same two steps the route performs.

        `versus.api.put_submission` records the row and reports the hash;
        writing the blob is the composition point's job (it owns the
        directory). This helper does both, then deletes collected files after
        the transaction -- which is the production order (delete after
        commit), not before.
        """
        own = collected is None
        collected = [] if own else collected
        with db.transaction(self.conn) as cur:
            result = versus_api.put_submission(
                cur, user_id=user_id, problem_id="p", track=track, code=code,
                language="python", now=NOW, max_bytes=256 * 1024,
                model=model, collected=collected)
            if model is not None:
                store.write_model_file(
                    self.models, digest=result["modelHash"], content=model)
        if own:
            versus_api.collect_model_files(self.models, collected)
        return result

    def model_row(self, submission_id):
        return self.cur.execute(
            "SELECT m.id, m.hash, m.content IS NOT NULL, m.size_bytes"
            "  FROM submissions s JOIN models m ON m.id = s.model_id"
            " WHERE s.id=?", (submission_id,)).fetchone()


class TestStorage(ModelCase):
    def test_an_upload_creates_a_model_row_and_a_file(self):
        result = self.submit(model=b"WEIGHTS")
        model_id, digest, present, size = self.model_row(result["id"])
        self.assertTrue(present)
        self.assertEqual(size, 7)
        self.assertTrue(os.path.isfile(
            os.path.join(self.models, f"{digest}.bin")))

    def test_the_hash_is_the_sha256_of_the_content(self):
        import hashlib
        result = self.submit(model=b"WEIGHTS")
        _id, digest, _present, _size = self.model_row(result["id"])
        self.assertEqual(digest, hashlib.sha256(b"WEIGHTS").hexdigest())

    def test_the_same_content_twice_shares_one_row(self):
        """Bytes on disk are deduplicated; the quota is not (see
        `TestQuota`)."""
        first = self.submit(model=b"WEIGHTS")
        second = self.submit(model=b"WEIGHTS", code="changed")
        self.assertEqual(self.model_row(first["id"])[0],
                         self.model_row(second["id"])[0])
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM models").fetchone()[0], 1)

    def test_a_submission_without_a_model_stores_none(self):
        result = self.submit()
        self.assertIsNone(self.model_row(result["id"]))
        self.assertEqual(self.cur.execute(
            "SELECT COUNT(*) FROM models").fetchone()[0], 0)

    def test_an_empty_upload_is_treated_as_no_model(self):
        """A 0-byte `model.bin` on disk makes `os.path.exists()` true and sends
        `np.load` down an error path that reads like corruption."""
        result = self.submit(model=b"")
        self.assertIsNone(self.model_row(result["id"]))
        self.assertEqual(result["modelBytes"], 0)


class TestReuse(ModelCase):
    def test_not_uploading_reuses_the_previous_model(self):
        first = self.submit(model=b"WEIGHTS")
        second = self.submit(code="changed")
        self.assertEqual(self.model_row(first["id"])[0],
                         self.model_row(second["id"])[0])

    def test_reuse_is_free(self):
        self.submit(model=b"WEIGHTS")
        second = self.submit(code="changed")
        self.assertEqual(second["modelBytes"], 0)

    def test_reuse_does_not_recharge_the_quota(self):
        self.submit(model=b"WEIGHTS")
        self.submit(code="changed")
        self.assertEqual(store.upload_quota_used(
            self.cur, user_id=1, problem_id="p", track="main"), len(b"WEIGHTS"))

    def test_reuse_is_per_track(self):
        """Each track has its own submission, and reuse looks only at that
        row's predecessor. A model uploaded on the human track is not silently
        carried onto the main track."""
        self.submit(model=b"HUMAN-WEIGHTS", track="human")
        main = self.submit(code="main code", track="main")
        self.assertIsNone(self.model_row(main["id"]))

    def test_a_first_submission_without_a_model_stays_null(self):
        result = self.submit()
        self.assertIsNone(self.model_row(result["id"]))


class TestQuota(ModelCase):
    """512 MiB per person per problem, charged per submission, never refunded."""

    def test_uploading_the_same_content_twice_charges_twice(self):
        """The user's rule, and the reason the quota is not `SUM(models)`.

        Deduplicating would make two uploads of the same file a net refund --
        the player could "move" quota back by re-uploading something old.
        """
        size = 16 * MIB
        self.submit(model=b"x" * size)
        self.submit(model=b"x" * size, code="changed")
        self.assertEqual(
            store.upload_quota_used(self.cur, user_id=1, problem_id="p", track="main"),
            2 * size)

    def test_over_the_quota_is_a_409(self):
        from heurena_server.core.errors import ApiError

        with self.assertRaises(ApiError) as caught:
            self.submit(model=b"x" * (store.UPLOAD_QUOTA_BYTES + 1))
        self.assertEqual(caught.exception.status, 413,
                         "one upload over 64 MiB is a size error, not a "
                         "total-quota error")

    def test_filling_the_quota_exactly_is_allowed(self):
        """512 MiB is the limit, not the last admissible value minus one."""
        used = 0
        while used + store.MODEL_MAX_BYTES <= store.UPLOAD_QUOTA_BYTES:
            self.submit(model=b"x" * store.MODEL_MAX_BYTES, code=f"c{used}")
            used += store.MODEL_MAX_BYTES
        self.assertEqual(used, store.UPLOAD_QUOTA_BYTES)
        self.assertEqual(
            store.upload_quota_used(self.cur, user_id=1, problem_id="p", track="main"),
            store.UPLOAD_QUOTA_BYTES)

    def test_going_over_the_total_is_a_409(self):
        from heurena_server.core.errors import ApiError

        for index in range(8):
            self.submit(model=b"x" * store.MODEL_MAX_BYTES, code=f"c{index}")
        # Eight x 64 MiB = 512 MiB: exactly full.
        with self.assertRaises(ApiError) as caught:
            self.submit(model=b"y", code="one more")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "upload_budget_exhausted")

    def test_a_single_upload_over_64_mib_is_refused_before_the_total(self):
        from heurena_server.core.errors import ApiError

        with self.assertRaises(ApiError) as caught:
            self.submit(model=b"x" * (store.MODEL_MAX_BYTES + 1))
        self.assertEqual(caught.exception.code, "model_too_large")

    def test_the_quota_is_per_person(self):
        self.submit(1, model=b"x" * MIB)
        self.assertEqual(
            store.upload_quota_used(self.cur, user_id=2, problem_id="p", track="main"), 0)

    def test_the_quota_is_per_problem(self):
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at)"
                " VALUES ('q','Q','versus','s.md','j.py','2026-01-01T00:00:00Z',"
                " '2027-01-01T00:00:00Z',40000,1120,'fp',?)", (NOW,))
        self.submit(1, model=b"x" * MIB)
        self.assertEqual(
            store.upload_quota_used(self.cur, user_id=1, problem_id="q", track="main"), 0)

    def test_the_quota_is_per_track(self):
        """The AI and human tracks are separate contests.

        A player may want a different model in each -- a network for the AI
        track and something hand-built for the human one. Charging one against
        the other would make entering both cost twice for the same work.

        The consequence is that one person can occupy `tracks x 512 MiB` on a
        problem. That is the intended reading.
        """
        self.submit(model=b"x" * MIB, track="main")
        self.assertEqual(
            store.upload_quota_used(
                self.cur, user_id=1, problem_id="p", track="main"), MIB)
        self.assertEqual(
            store.upload_quota_used(
                self.cur, user_id=1, problem_id="p", track="human"), 0,
            "a different track must start at zero")

    def test_filling_one_track_leaves_the_other_untouched(self):
        for index in range(8):                     # 8 x 64 MiB = the full 512
            self.submit(model=b"x" * store.MODEL_MAX_BYTES, code=f"c{index}",
                        track="main")
        from heurena_server.core.errors import ApiError
        with self.assertRaises(ApiError):
            self.submit(model=b"y", code="one more", track="main")

        # The human track is a fresh budget.
        result = self.submit(model=b"y", code="human", track="human")
        self.assertEqual(result["modelBytes"], 1)

    def test_the_same_model_on_two_tracks_is_stored_once_but_charged_twice(self):
        """Disk and quota answer different questions, on purpose.

        `_model_id_for` dedups by hash across tracks, so the blob exists once.
        Quota is about uploads, so each track pays. This test pins both halves
        so neither can quietly become the other.
        """
        weights = b"WEIGHTS" * 100
        first = self.submit(model=weights, track="main")
        second = self.submit(model=weights, track="human")

        self.assertEqual(first["modelHash"], second["modelHash"],
                         "one blob, found by hash")
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM models").fetchone()[0], 1,
            "the bytes are stored once")
        self.assertEqual(
            store.upload_quota_used(
                self.cur, user_id=1, problem_id="p", track="main"),
            len(weights))
        self.assertEqual(
            store.upload_quota_used(
                self.cur, user_id=1, problem_id="p", track="human"),
            len(weights))

    def test_the_response_reports_what_was_charged_and_what_is_left(self):
        result = self.submit(model=b"x" * MIB)
        self.assertEqual(result["modelBytes"], MIB)
        self.assertEqual(result["quotaUsedBytes"], MIB)
        self.assertEqual(result["quotaTotalBytes"], store.UPLOAD_QUOTA_BYTES)

    def test_a_reused_model_reports_zero_charged(self):
        self.submit(model=b"x" * MIB)
        result = self.submit(code="changed")
        self.assertEqual(result["modelBytes"], 0)
        self.assertEqual(result["quotaUsedBytes"], MIB,
                         "reuse must not move the total either")


class TestCollection(ModelCase):
    """The rule that is easiest to get wrong (record #157).

    **Reuse means most models are never collected at all.** A resubmission
    without a model points at the previous model, so the old *submission* is
    inactive but its model is still the active one. Collection only fires when
    a player uploads a **different** model -- the old one then has no active
    submission pointing at it, and the only thing that can keep it alive is an
    unrun record.
    """

    def start_record(self, *, submission_a, submission_b=None, state="created"):
        """One versus record whose two sides ran these submissions."""
        with db.transaction(self.conn) as cur:
            record_id = records.create(
                cur, problem_id="p", seed="s",
                files={"player_a.py": {"submissionId": submission_a}},
                players=2, now=NOW)
            cur.execute(
                "INSERT INTO versus_records (record_id,match_id,game_index,"
                "player_a,player_b,submission_a,submission_b)"
                " VALUES (?,?,1,1,2,?,?)",
                (record_id, self._match(), submission_a, submission_b))
            if state != "created":
                cur.execute("UPDATE records SET state=? WHERE id=?",
                            (state, record_id))
        return record_id

    def _match(self):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,"
            "games_target) VALUES (1,'p','finished',?,10)", (NOW,))
        return self.cur.lastrowid

    def test_an_active_submission_keeps_its_model(self):
        result = self.submit(model=b"WEIGHTS")
        with db.transaction(self.conn) as cur:
            store.collect_models(cur)
        self.assertTrue(self.model_row(result["id"])[2])

    def test_a_reused_model_is_never_collected(self):
        """The common case: the player changes only their code. The old
        submission is inactive, but its model is the one the new submission
        reuses -- so it is still referenced by an active row."""
        first = self.submit(model=b"WEIGHTS")
        self.submit(code="changed")
        self.assertTrue(self.model_row(first["id"])[2])

    def test_a_superseded_model_loses_its_content(self):
        """A **different** model replaces it, and no record needs the old."""
        first = self.submit(model=b"WEIGHTS-1")
        self.submit(model=b"WEIGHTS-2", code="changed")
        self.assertFalse(self.model_row(first["id"])[2])

    def test_the_row_and_hash_survive_collection(self):
        """`submissions.model_id` must stay valid and the interface must still
        be able to say what the model was."""
        first = self.submit(model=b"WEIGHTS-1")
        model_id, digest, _present, size = self.model_row(first["id"])
        self.submit(model=b"WEIGHTS-2", code="changed")
        self.assertIsNotNone(self.model_row(first["id"]),
                             "the row must not be deleted")
        _id, digest_after, present, size_after = self.model_row(first["id"])
        self.assertEqual((_id, digest_after, size_after), (model_id, digest, size))
        self.assertFalse(present)

    def test_a_created_record_protects_the_old_submission(self):
        """Record #157: the opponent resubmits while this game is queued.

        The old submission is inactive, but a record that has not run yet
        names it -- and the game will read its model at dispatch.
        """
        first = self.submit(model=b"WEIGHTS-1")
        self.start_record(submission_a=first["id"])
        self.submit(model=b"WEIGHTS-2", code="changed")
        self.assertTrue(self.model_row(first["id"])[2],
                        "a created record has not run yet; its model is needed")

    def test_a_dispatched_record_protects_it_too(self):
        first = self.submit(model=b"WEIGHTS-1")
        self.start_record(submission_a=first["id"], state="dispatched")
        self.submit(model=b"WEIGHTS-2", code="changed")
        self.assertTrue(self.model_row(first["id"])[2])

    def test_a_finished_record_does_not_protect_it(self):
        first = self.submit(model=b"WEIGHTS-1")
        self.start_record(submission_a=first["id"], state="finished")
        self.submit(model=b"WEIGHTS-2", code="changed")
        self.assertFalse(self.model_row(first["id"])[2])

    def test_a_record_referencing_it_on_side_b_protects_it(self):
        """#157's actual shape: the model belongs to player b, and it is the
        *opponent* who resubmits while the game is queued."""
        self.submit(1, model=b"ALICE-WEIGHTS")
        bob = self.submit(2, model=b"BOB-WEIGHTS")
        self.start_record(submission_a=self._active(1), submission_b=bob["id"])
        self.submit(2, model=b"BOB-WEIGHTS-2", code="bob changed")
        self.assertTrue(self.model_row(bob["id"])[2],
                        "side b's model is as load-bearing as side a's")

    def _active(self, user_id):
        return store.active_submission(
            self.cur, user_id=user_id, problem_id="p", track="main")["id"]

    def test_the_file_is_deleted_after_commit(self):
        first = self.submit(model=b"WEIGHTS-1")
        _id, digest, _present, _size = self.model_row(first["id"])
        path = os.path.join(self.models, f"{digest}.bin")
        self.assertTrue(os.path.isfile(path))

        collected: list = []
        self.submit(model=b"WEIGHTS-2", code="changed", collected=collected)
        # Inside the transaction the file is still there; the route deletes it
        # after the commit (`api/app.py`), where a rollback cannot restore a
        # row whose file is already gone.
        self.assertTrue(os.path.isfile(path),
                        "deletion must not happen inside the transaction")
        self.assertEqual([name for name, _size in collected], [digest],
                         "the collected blob must be reported to the caller")
        versus_api.collect_model_files(self.models, collected)
        self.assertFalse(os.path.isfile(path))

    def test_reuploading_collected_content_revives_it(self):
        """The row is the model's identity; the content coming back is not a
        new model."""
        first = self.submit(model=b"WEIGHTS-1")
        model_id = self.model_row(first["id"])[0]
        collected: list = []
        self.submit(model=b"WEIGHTS-2", code="changed", collected=collected)
        versus_api.collect_model_files(self.models, collected)
        self.assertFalse(self.model_row(first["id"])[2])

        revived = self.submit(model=b"WEIGHTS-1", code="again")
        self.assertEqual(self.model_row(revived["id"])[0], model_id)
        self.assertTrue(self.model_row(revived["id"])[2])

    def test_the_hashed_file_is_rewritten_by_a_reupload(self):
        first = self.submit(model=b"WEIGHTS-1")
        _id, digest, _present, _size = self.model_row(first["id"])
        path = os.path.join(self.models, f"{digest}.bin")
        collected: list = []
        self.submit(model=b"WEIGHTS-2", code="changed", collected=collected)
        versus_api.collect_model_files(self.models, collected)
        self.assertFalse(os.path.isfile(path))

        self.submit(model=b"WEIGHTS-1", code="again")
        self.assertTrue(os.path.isfile(path),
                        "a revived model must be back on disk, or modelRef "
                        "points at nothing")

    def test_reviving_does_not_charge_less_than_a_fresh_upload(self):
        """The quota is per submission, so a revive is charged in full even
        though the row already existed."""
        self.submit(model=b"WEIGHTS-1")
        collected: list = []
        self.submit(model=b"WEIGHTS-2", code="changed", collected=collected)
        versus_api.collect_model_files(self.models, collected)
        result = self.submit(model=b"WEIGHTS-1", code="again")
        self.assertEqual(result["modelBytes"], len(b"WEIGHTS-1"))
        self.assertEqual(
            store.upload_quota_used(self.cur, user_id=1, problem_id="p", track="main"),
            3 * len(b"WEIGHTS-1"))


class TestMigrationShape(unittest.TestCase):
    """v11's columns, on both the fresh and the upgraded path.

    `test_migrations` proves the two paths agree structurally; this pins the
    meaning of the new columns.
    """

    def _fresh(self):
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(conn, ALL_SCHEMAS)
        return conn

    def test_a_model_row_can_be_deleted_only_by_clearing_content(self):
        conn = self._fresh()
        try:
            from heurena_server.core.db import transaction
            with transaction(conn) as cur:
                cur.execute(
                    "INSERT INTO problems (id,title,kind,statement_path,"
                    "judge_path,starts_at,ends_at,estimated_duration_ms,"
                    "total_memory_mb,fingerprint,loaded_at)"
                    " VALUES ('p','P','versus','s.md','j.py',"
                    " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',40000,1120,"
                    " 'fp','2026-01-01T00:00:00Z')")
                cur.execute("INSERT INTO users (id,username,password_hash,"
                            "created_at) VALUES (1,'a','x','2026-01-01T00:00:00Z')")
                cur.execute("INSERT INTO models (id,hash,content,size_bytes,"
                            "created_at) VALUES (1,'h',X'00',1,"
                            " '2026-01-01T00:00:00Z')")
                cur.execute("INSERT INTO submissions (user_id,problem_id,code,"
                            "submitted_at,model_id,model_bytes)"
                            " VALUES (1,'p','c','2026-01-01T00:00:00Z',1,1)")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM models WHERE id=1")
        finally:
            conn.close()

    def test_model_bytes_defaults_to_zero_for_a_row_without_one(self):
        conn = self._fresh()
        try:
            from heurena_server.core.db import transaction
            with transaction(conn) as cur:
                cur.execute(
                    "INSERT INTO problems (id,title,kind,statement_path,"
                    "judge_path,starts_at,ends_at,estimated_duration_ms,"
                    "total_memory_mb,fingerprint,loaded_at)"
                    " VALUES ('p','P','versus','s.md','j.py',"
                    " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',40000,1120,"
                    " 'fp','2026-01-01T00:00:00Z')")
                cur.execute("INSERT INTO users (id,username,password_hash,"
                            "created_at) VALUES (1,'a','x','2026-01-01T00:00:00Z')")
                cur.execute("INSERT INTO submissions (user_id,problem_id,code,"
                            "submitted_at) VALUES (1,'p','c',"
                            " '2026-01-01T00:00:00Z')")
            self.assertEqual(
                conn.execute("SELECT model_bytes, model_id FROM submissions"
                             ).fetchone(), (0, None))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()