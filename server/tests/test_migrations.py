"""Upgrading a v1 database to v2 (tracks), and the two paths agreeing.

The property that matters is not "the migration runs". It is that a database
that was upgraded and one that was created fresh are **the same database**:
same columns, same primary keys, same indices, same meaning for every old row.
A server started on an upgraded database and a server started on a fresh one
must answer identically, or the upgrade is a fork.

`v1.sql` is the real v1 schema, frozen from git before the change. It is never
edited; the point is to migrate the structure that actually shipped.
"""

import sqlite3
import unittest
from pathlib import Path

from heurena_server import migrations
from heurena_server.core.db import create_schema, transaction as db_transaction
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.engineering.schema import SCHEMA as ENGINEERING_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA, ENGINEERING_SCHEMA)
V1 = Path(migrations.__file__).parent / "v1.sql"
NOW = "2026-11-19T10:00:00Z"


def open_memory() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def build_v1(conn) -> None:
    conn.executescript(V1.read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version=1")


def build_v2(conn) -> None:
    create_schema(conn, ALL_SCHEMAS)


def shape(conn) -> dict:
    """Every table's columns, primary keys, and indices.

    Columns are keyed by name, not position: `ALTER TABLE ADD COLUMN` appends,
    so an upgraded table lists `track` last while a fresh one has it where the
    schema file puts it. SQLite has no positional INSERT here and no
    `SELECT *` over these tables (checked), so position carries no meaning --
    but the name, type, nullability and default must match exactly.
    """
    tables = {}
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        columns = {
            row[1]: (row[2].upper(), row[3], row[4], row[5])
            for row in conn.execute(f"PRAGMA table_info({name})")
        }
        indices = sorted(
            (row[1], row[2])
            for row in conn.execute(f"PRAGMA index_list({name})")
            if not row[1].startswith("sqlite_autoindex")
        )
        tables[name] = (columns, indices)
    return tables


class UpgradeCase(unittest.TestCase):
    def setUp(self):
        self.conn = open_memory()
        build_v1(self.conn)
        self.seed()

    def tearDown(self):
        self.conn.close()

    def seed(self):
        c = self.conn
        c.execute("INSERT INTO users (id,username,password_hash,created_at)"
                  " VALUES (1,'alice','x',?)", (NOW,))
        c.execute("INSERT INTO users (id,username,password_hash,created_at)"
                  " VALUES (2,'bob','x',?)", (NOW,))
        c.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('gomoku','G','versus','s.md',"
            " 'judge.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,'fp',?)", (NOW,))
        c.execute("INSERT INTO submissions (id,user_id,problem_id,code,"
                  "submitted_at) VALUES (10,1,'gomoku','old','2026-02-01T00:00:00Z')")
        c.execute("INSERT INTO submissions (id,user_id,problem_id,code,"
                  "submitted_at,is_active,frozen_at)"
                  " VALUES (11,1,'gomoku','newer',?,0,?)",
                  ("2026-02-02T00:00:00Z", "2026-02-03T00:00:00Z"))
        c.execute("INSERT INTO ratings (user_id,problem_id,value,updated_at)"
                  " VALUES (1,'gomoku',1620,?)", (NOW,))
        c.execute("INSERT INTO ratings (user_id,problem_id,value,updated_at)"
                  " VALUES (2,'gomoku',1380,?)", (NOW,))
        c.execute(
            "INSERT INTO matches (id,user_id,problem_id,status,queued_at,"
            " games_target) VALUES (20,1,'gomoku','finished',?,10)", (NOW,))
        c.execute(
            "INSERT INTO records (id,problem_id,seed,files,players,state,created_at)"
            " VALUES (30,'gomoku','s','{}',2,'finished',?)", (NOW,))
        c.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b,outcome) VALUES (30,20,1,1,2,'{\"result\": \"a_win\", \"reason\": \"test\", \"aTags\": [], \"bTags\": []}')")
        c.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,rating,rank,frozen_at)"
            " VALUES ('gomoku',1,1620,1,?)", (NOW,))
        c.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,rating,rank,frozen_at)"
            " VALUES ('gomoku',2,1380,2,?)", (NOW,))


class TestNothingIsLost(UpgradeCase):
    def test_the_version_advances(self):
        self.assertEqual(migrations.run(self.conn),
                         migrations.latest_version())
        self.assertEqual(
            self.conn.execute("PRAGMA user_version").fetchone()[0],
            migrations.latest_version())

    def test_a_v1_snapshot_gains_the_record_columns_as_zero(self):
        """v1 snapshots never recorded a record, so zeros are the honest value.

        Recomputing would be a lie: games can be played after a freeze (L14),
        so counting now gives a different number from the one the frozen table
        showed at the time. Zero and a NULL `last_game_at` read as "not
        recorded".
        """
        migrations.run(self.conn)
        rows = self.conn.execute(
            "SELECT user_id, wins, losses, draws, forfeits, matches_played,"
            " last_game_at FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.assertEqual(rows, [
            (1, 0, 0, 0, 0, 0, None),
            (2, 0, 0, 0, 0, 0, None),
        ])

    def test_every_row_survives_and_lands_in_main(self):
        migrations.run(self.conn)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM ratings").fetchone()[0], 2)
        self.assertEqual(
            self.conn.execute(
                "SELECT value FROM ratings WHERE user_id=1").fetchone()[0], 1620)
        tracks = {row[0] for row in self.conn.execute("SELECT track FROM ratings")}
        self.assertEqual(tracks, {"main"})

    def test_submission_history_and_freeze_flags_survive(self):
        migrations.run(self.conn)
        rows = self.conn.execute(
            "SELECT id, is_active, frozen_at, track FROM submissions ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [
            (10, 1, None, "main"),
            (11, 0, "2026-02-03T00:00:00Z", "main"),
        ])

    def test_the_snapshot_survives(self):
        migrations.run(self.conn)
        rows = self.conn.execute(
            "SELECT user_id, rating, rank, track FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.assertEqual(rows, [(1, 1620, 1, "main"), (2, 1380, 2, "main")])

    def test_games_still_join_to_their_match(self):
        migrations.run(self.conn)
        (verdict,) = self.conn.execute(
            "SELECT v.verdict FROM versus_records v JOIN matches m ON m.id=v.match_id"
            " WHERE m.track='main'").fetchone()
        self.assertEqual(verdict, "a_win")

    def test_problems_get_the_default_track_list(self):
        migrations.run(self.conn)
        import json
        (raw,) = self.conn.execute(
            "SELECT tracks FROM problems WHERE id='gomoku'").fetchone()
        self.assertEqual(json.loads(raw), [{"id": "main", "name": "默认"}])

    def test_no_dangling_references(self):
        migrations.run(self.conn)
        self.assertEqual(
            self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestTheTwoPathsAgree(unittest.TestCase):
    """An upgraded database and a fresh one must be indistinguishable."""

    def _shape(self, build, migrate):
        conn = open_memory()
        try:
            build(conn)
            if migrate:
                migrations.run(conn)
            return shape(conn)
        finally:
            conn.close()

    def test_same_tables_columns_and_indices(self):
        upgraded = self._shape(build_v1, migrate=True)
        fresh = self._shape(build_v2, migrate=False)
        self.assertEqual(upgraded, fresh)

    def test_fresh_databases_are_born_at_the_latest_version(self):
        conn = open_memory()
        try:
            build_v2(conn)
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0],
                migrations.latest_version())
        finally:
            conn.close()

    def test_migrating_twice_is_a_no_op(self):
        conn = open_memory()
        try:
            build_v1(conn)
            migrations.run(conn)
            before = shape(conn)
            self.assertEqual(migrations.run(conn), migrations.latest_version())
            self.assertEqual(shape(conn), before)
        finally:
            conn.close()

    def test_a_version_zero_database_is_left_to_create_schema(self):
        conn = open_memory()
        try:
            self.assertEqual(migrations.run(conn), 0)
        finally:
            conn.close()


class TestTheNewUniqueness(UpgradeCase):
    """The partial indices now include the track, which is the whole point."""

    def test_one_active_submission_per_track(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO submissions (user_id,problem_id,track,code,submitted_at)"
            " VALUES (1,'gomoku','human','hand written',?)", (NOW,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO submissions (user_id,problem_id,track,code,submitted_at)"
                " VALUES (1,'gomoku','human','second',?)", (NOW,))

    def test_one_active_match_per_track_but_two_tracks_at_once(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO matches (user_id,problem_id,track,status,queued_at,"
            " games_target) VALUES (1,'gomoku','ai','queued',?,10)", (NOW,))
        self.conn.execute(
            "INSERT INTO matches (user_id,problem_id,track,status,queued_at,"
            " games_target) VALUES (1,'gomoku','human','queued',?,10)", (NOW,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO matches (user_id,problem_id,track,status,queued_at,"
                " games_target) VALUES (1,'gomoku','ai','running',?,10)", (NOW,))

    def test_a_rating_exists_per_track(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO ratings (user_id,problem_id,track,value,updated_at)"
            " VALUES (1,'gomoku','human',1500,?)", (NOW,))
        rows = self.conn.execute(
            "SELECT track FROM ratings WHERE user_id=1 ORDER BY track").fetchall()
        self.assertEqual(rows, [("human",), ("main",)])


class TestSubmissionDigests(UpgradeCase):
    """v8 stores each submission's digest and size beside its source.

    The property that matters is not "the columns exist" -- it is that the
    stored values are the ones `store.code_hash`/`store.size_bytes` produce
    for that source. A stored digest that disagrees with the code is worse
    than no digest at all: every endpoint would report a program's identity
    wrongly, and nothing would ever recompute it.
    """

    def test_both_columns_start_null_for_pre_v8_rows(self):
        """The migration makes room; it cannot hash, so it must not invent."""
        migrations.run(self.conn)
        rows = self.conn.execute(
            "SELECT code_hash, size_bytes FROM submissions ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [(None, None), (None, None)])

    def test_the_startup_pass_fills_them_and_they_match_the_source(self):
        from heurena_server import lifecycle
        from heurena_server.versus import store

        migrations.run(self.conn)
        with db_transaction(self.conn) as cur:
            filled = lifecycle._backfill_submission_digests(cur)
        self.assertEqual(filled, 2)
        for code, digest, size in self.conn.execute(
                "SELECT code, code_hash, size_bytes FROM submissions ORDER BY id"):
            self.assertEqual(digest, store.code_hash(code))
            self.assertEqual(size, store.size_bytes(code))

    def test_size_is_utf8_bytes_not_characters(self):
        """The reason `LENGTH(code)` is the wrong function, made concrete.

        SQLite's `LENGTH` on TEXT counts characters. A submission of Chinese
        characters would report fewer "bytes" than the limit that admitted it,
        so the column has to be written from the encoded form.
        """
        from heurena_server import lifecycle

        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO submissions (id,user_id,problem_id,code,submitted_at,"
            " is_active) VALUES (12,1,'gomoku','打印',?,0)", (NOW,))
        with db_transaction(self.conn) as cur:
            lifecycle._backfill_submission_digests(cur)
        size = self.conn.execute(
            "SELECT size_bytes FROM submissions WHERE id=12").fetchone()[0]
        self.assertEqual(size, 6)
        self.assertEqual(
            self.conn.execute(
                "SELECT LENGTH(code) FROM submissions WHERE id=12").fetchone()[0],
            2,
        )

    def test_running_the_pass_twice_changes_nothing(self):
        from heurena_server import lifecycle

        migrations.run(self.conn)
        with db_transaction(self.conn) as cur:
            lifecycle._backfill_submission_digests(cur)
        first = self.conn.execute(
            "SELECT id, code_hash, size_bytes FROM submissions ORDER BY id"
        ).fetchall()
        with db_transaction(self.conn) as cur:
            self.assertEqual(lifecycle._backfill_submission_digests(cur), 0)
        self.assertEqual(
            self.conn.execute(
                "SELECT id, code_hash, size_bytes FROM submissions ORDER BY id"
            ).fetchall(),
            first,
        )


class TestProblemKindsAndTheDroppedColumn(UpgradeCase):
    """v12: `kind` may be `engineering`, and `estimated_duration_ms` is gone.

    The migration rebuilds `problems` rather than altering it -- SQLite cannot
    change a CHECK in place -- so the things worth proving are the things a
    rebuild can get wrong: every row copied, every default still applied, the
    new CHECK enforced, the old column absent, and no child row orphaned.
    `migrations.run` checks the last one for every migration; the test asserts
    it here too, so a failure names v12 instead of "somewhere".
    """

    def test_the_version_reaches_twelve(self):
        migrations.run(self.conn)
        self.assertGreaterEqual(migrations.latest_version(), 12)

    def test_engineering_can_be_written_after_the_migration(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
            " VALUES ('eng','E','engineering','s.md','j.py',?,?,1120,'fp',?)",
            (NOW, NOW, NOW))
        (kind,) = self.conn.execute(
            "SELECT kind FROM problems WHERE id='eng'").fetchone()
        self.assertEqual(kind, "engineering")

    def test_an_unknown_kind_is_still_refused(self):
        """The rebuild must not have widened the CHECK by accident."""
        migrations.run(self.conn)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
                " VALUES ('x','X','nonsense','s.md','j.py',?,?,1120,'fp',?)",
                (NOW, NOW, NOW))

    def test_estimated_duration_ms_is_gone(self):
        migrations.run(self.conn)
        columns = [row[1] for row in
                   self.conn.execute("PRAGMA table_info(problems)")]
        self.assertNotIn("estimated_duration_ms", columns)

    def test_the_existing_problem_survives_with_its_values(self):
        migrations.run(self.conn)
        row = self.conn.execute(
            "SELECT id, title, kind, statement_path, judge_path,"
            " total_memory_mb, fingerprint, loaded_at, tracks"
            " FROM problems WHERE id='gomoku'").fetchone()
        self.assertEqual(row[:8], (
            "gomoku", "G", "versus", "s.md", "judge.py", 512, "fp", NOW))
        self.assertIn('"main"', row[8])

    def test_a_row_inserted_without_tracks_gets_the_default(self):
        """The default is copied into the rebuilt table, so a problem written
        by hand between migrations still lands on a valid track list."""
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
            " VALUES ('bare','B','versus','s.md','j.py',?,?,64,'fp',?)",
            (NOW, NOW, NOW))
        import json
        (raw,) = self.conn.execute(
            "SELECT tracks FROM problems WHERE id='bare'").fetchone()
        self.assertEqual(json.loads(raw), [{"id": "main", "name": "默认"}])

    def test_every_child_row_still_points_at_its_problem(self):
        """The rebuild drops and recreates the parent table. With foreign keys
        off during the run, a copy that missed a row would only show up here
        -- or in the `foreign_key_check` the runner does.
        """
        migrations.run(self.conn)
        self.assertEqual(
            self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        for table in ("submissions", "ratings", "matches", "records",
                      "rating_snapshots"):
            with self.subTest(table=table):
                orphans = self.conn.execute(
                    f"SELECT COUNT(*) FROM {table} t"
                    f" LEFT JOIN problems p ON p.id=t.problem_id"
                    f" WHERE p.id IS NULL").fetchone()[0]
                self.assertEqual(orphans, 0)

    def test_a_record_cannot_be_inserted_for_a_missing_problem(self):
        """Foreign keys are enforced *after* the rebuild, not just clean:
        a fresh reference to a problem that does not exist is still refused."""
        migrations.run(self.conn)
        self.conn.execute("PRAGMA foreign_keys=ON")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO records (problem_id,seed,files,players,state,"
                " created_at) VALUES ('ghost','s','{}',2,'created',?)", (NOW,))

    def test_the_upgraded_problems_table_matches_a_fresh_one(self):
        upgraded = open_memory()
        fresh = open_memory()
        try:
            build_v1(upgraded)
            migrations.run(upgraded)
            build_v2(fresh)
            self.assertEqual(shape(upgraded)["problems"],
                             shape(fresh)["problems"])
        finally:
            upgraded.close()
            fresh.close()


class TestModelsTable(UpgradeCase):
    """v11: `models` plus `submissions.model_id` / `model_bytes`.

    The property that matters is the same one §TheTwoPathsAgree asserts for
    everything else, applied here: an upgraded database and a fresh one must
    agree, and every pre-v11 row must read as "paid nothing, no model".
    """

    def test_the_version_reaches_eleven(self):
        migrations.run(self.conn)
        self.assertGreaterEqual(migrations.latest_version(), 11)

    def test_a_pre_v11_submission_has_no_model_and_paid_nothing(self):
        """`model_bytes` is `NOT NULL DEFAULT 0` on purpose: every row that
        existed before models did paid nothing, and that is the truth."""
        migrations.run(self.conn)
        rows = self.conn.execute(
            "SELECT model_id, model_bytes FROM submissions ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [(None, 0), (None, 0)])

    def test_a_model_survives_a_cleared_content(self):
        """Collection sets `content = NULL`; the row and hash stay so the
        reference is still valid."""
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO models (id,hash,content,size_bytes,created_at)"
            " VALUES (1,'abc',X'00',1,?)", (NOW,))
        self.conn.execute("UPDATE submissions SET model_id=1, model_bytes=1"
                          " WHERE id=10")
        self.conn.execute("UPDATE models SET content=NULL WHERE id=1")
        row = self.conn.execute(
            "SELECT m.hash, m.size_bytes, s.model_bytes"
            "  FROM submissions s JOIN models m ON m.id=s.model_id"
            " WHERE s.id=10").fetchone()
        self.assertEqual(row, ("abc", 1, 1))

    def test_a_model_row_cannot_be_deleted_while_referenced(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO models (id,hash,content,size_bytes,created_at)"
            " VALUES (1,'abc',X'00',1,?)", (NOW,))
        self.conn.execute("UPDATE submissions SET model_id=1 WHERE id=10")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM models WHERE id=1")

    def test_the_hash_is_unique(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO models (id,hash,content,size_bytes,created_at)"
            " VALUES (1,'abc',X'00',1,?)", (NOW,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO models (id,hash,content,size_bytes,created_at)"
                " VALUES (2,'abc',X'01',1,?)", (NOW,))

    def test_a_fresh_database_has_the_same_model_columns(self):
        """The `TestTheTwoPathsAgree` check in miniature, named after v11 so a
        failure points at the right migration."""
        upgraded = open_memory()
        fresh = open_memory()
        try:
            build_v1(upgraded)
            migrations.run(upgraded)
            build_v2(fresh)
            self.assertEqual(shape(upgraded)["models"], shape(fresh)["models"])
            self.assertEqual(shape(upgraded)["submissions"],
                             shape(fresh)["submissions"])
        finally:
            upgraded.close()
            fresh.close()


if __name__ == "__main__":
    unittest.main()

class TestEvaluationFailedAndDroppedDeadline(unittest.TestCase):
    """v13: `evaluation_failed` in both CHECKs, deadline column dropped.

    A v12 engineering database is built from the frozen v12 schema and seeded
    with pre-migration rows, then upgraded. The assertions cover the things a
    table rebuild can break: rows copied, new CHECK values accepted, old
    values still accepted, the deadline column gone, indices restored, and the
    upgraded shape equal to a fresh database built from the current schema.
    """

    ENGINEERING_V12 = (Path(__file__).parent / "fixtures" / "engineering_v12.sql")
    DISPATCH_V13 = (Path(__file__).parent / "fixtures" / "dispatch_v13.sql")

    def setUp(self):
        self.conn = open_memory()
        self.conn.executescript(CORE_SCHEMA)
        self.conn.executescript(self.DISPATCH_V13.read_text(encoding="utf-8"))
        self.conn.executescript(VERSUS_SCHEMA)
        self.conn.executescript(self.ENGINEERING_V12.read_text(encoding="utf-8"))
        self.conn.execute("PRAGMA user_version=12")
        self.conn.execute(
            "INSERT INTO users (id,username,password_hash,created_at)"
            " VALUES (1,'alice','x',?)", (NOW,))
        self.conn.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
            " VALUES ('eng','E','engineering','s.md','j.py',?,?,128,'fp',?)",
            (NOW, NOW, NOW))
        self.conn.execute(
            "INSERT INTO engineering_submissions (id,user_id,problem_id,track,"
            " code,code_hash,size_bytes,language,submitted_at,status,"
            " cases_done,cases_failed,score)"
            " VALUES (1,1,'eng','main','code','hash',4,'python',?,'done',"
            " 1,0,5)", (NOW,))
        self.conn.execute(
            "INSERT INTO engineering_case_results"
            " (submission_id,phase,case_index,verdict,score)"
            " VALUES (1,'contest',0,'ok',5)")
        self.conn.execute(
            "INSERT INTO engineering_problem_state (problem_id,phase,"
            " system_test_started_at,system_test_done_at,"
            " system_test_deadline_at) VALUES ('eng','ending',?,?,?)",
            (NOW, None, NOW))

    def tearDown(self):
        self.conn.close()

    def test_the_version_reaches_thirteen(self):
        self.assertGreaterEqual(migrations.run(self.conn), 13)

    def test_existing_rows_survive(self):
        migrations.run(self.conn)
        self.assertEqual(
            self.conn.execute(
                "SELECT id, status, score FROM engineering_submissions"
            ).fetchall(), [(1, "done", 5)])
        self.assertEqual(
            self.conn.execute(
                "SELECT submission_id, verdict, score"
                " FROM engineering_case_results").fetchall(), [(1, "ok", 5)])
        self.assertEqual(
            self.conn.execute(
                "SELECT problem_id, phase FROM engineering_problem_state"
            ).fetchall(), [("eng", "ending")])

    def test_evaluation_failed_verdict_is_accepted_after_upgrade(self):
        migrations.run(self.conn)
        self.conn.execute(
            "INSERT INTO engineering_case_results"
            " (submission_id,phase,case_index,verdict,score)"
            " VALUES (1,'contest',1,'evaluation_failed',0)")

    def test_evaluation_failed_status_is_accepted_after_upgrade(self):
        migrations.run(self.conn)
        self.conn.execute(
            "UPDATE engineering_submissions SET status='evaluation_failed'"
            " WHERE id=1")

    def test_unknown_verdict_and_status_are_still_refused(self):
        migrations.run(self.conn)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO engineering_case_results"
                " (submission_id,phase,case_index,verdict,score)"
                " VALUES (1,'contest',2,'nonsense',0)")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE engineering_submissions SET status='nonsense'"
                " WHERE id=1")

    def test_the_deadline_column_is_gone(self):
        migrations.run(self.conn)
        columns = [row[1] for row in
                   self.conn.execute("PRAGMA table_info(engineering_problem_state)")]
        self.assertNotIn("system_test_deadline_at", columns)

    def test_the_indices_are_restored(self):
        migrations.run(self.conn)
        names = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
            " AND tbl_name='engineering_submissions'")}
        self.assertIn("engineering_submissions_by_user", names)
        self.assertIn("engineering_submissions_by_problem", names)

    def test_no_dangling_references(self):
        migrations.run(self.conn)
        self.assertEqual(
            self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_the_upgraded_shape_matches_a_fresh_one(self):
        upgraded = open_memory()
        fresh = open_memory()
        try:
            upgraded.executescript(CORE_SCHEMA)
            upgraded.executescript(
                self.DISPATCH_V13.read_text(encoding="utf-8"))
            upgraded.executescript(VERSUS_SCHEMA)
            upgraded.executescript(
                self.ENGINEERING_V12.read_text(encoding="utf-8"))
            upgraded.execute("PRAGMA user_version=12")
            migrations.run(upgraded)
            fresh.executescript(CORE_SCHEMA)
            fresh.executescript(DISPATCH_SCHEMA)
            fresh.executescript(VERSUS_SCHEMA)
            fresh.executescript(ENGINEERING_SCHEMA)
            for table in ("engineering_submissions",
                          "engineering_case_results",
                          "engineering_problem_state"):
                with self.subTest(table=table):
                    self.assertEqual(shape(upgraded)[table], shape(fresh)[table])
        finally:
            upgraded.close()
            fresh.close()


class TestSandboxTokenHash(unittest.TestCase):
    """v14: `records.sandbox_token` / `refusals.sandbox_token` become hash columns.

    A v13 database is built from the frozen v1 schema plus every migration up
    to 13, then seeded with the plaintext values v13 really wrote. The upgrade
    must rename both columns, clear runtime state that cannot be hashed in SQL,
    and leave the upgraded shape identical to a fresh database.
    """

    DISPATCH_V13 = (Path(__file__).parent / "fixtures" / "dispatch_v13.sql")

    def setUp(self):
        self.conn = open_memory()
        self.conn.executescript(CORE_SCHEMA)
        self.conn.executescript(self.DISPATCH_V13.read_text(encoding="utf-8"))
        self.conn.execute("PRAGMA user_version=13")
        self.conn.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
            " VALUES ('p','P','versus','s.md','j.py',?,?,512,'fp',?)",
            (NOW, NOW, NOW))
        self.conn.execute(
            "INSERT INTO records (id,problem_id,seed,files,players,state,"
            " sandbox_token,created_at)"
            " VALUES (1,'p','s','{}',2,'created','plaintext-token',?)", (NOW,))
        self.conn.execute(
            "INSERT INTO refusals (sandbox_token,record_id,refused_at,detail)"
            " VALUES ('plaintext-token',1,?,'x')", (NOW,))

    def tearDown(self):
        self.conn.close()

    def test_the_version_reaches_fourteen(self):
        self.assertEqual(migrations.run(self.conn), 14)

    def test_columns_are_renamed(self):
        migrations.run(self.conn)
        for table in ("records", "refusals"):
            with self.subTest(table=table):
                columns = [row[1] for row in
                           self.conn.execute(f"PRAGMA table_info({table})")]
                self.assertIn("sandbox_token_hash", columns)
                self.assertNotIn("sandbox_token", columns)

    def test_existing_runtime_values_are_cleared(self):
        migrations.run(self.conn)
        values = self.conn.execute(
            "SELECT sandbox_token_hash FROM records").fetchall()
        self.assertEqual(values, [(None,)])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM refusals").fetchone()[0], 0)

    def test_refusals_primary_key_uses_the_hash_column(self):
        migrations.run(self.conn)
        info = list(self.conn.execute("PRAGMA table_info(refusals)"))
        pk_columns = [row[1] for row in sorted(info, key=lambda r: r[5])
                      if row[5] > 0]
        self.assertEqual(pk_columns, ["sandbox_token_hash", "record_id",
                                      "refused_at"])

    def test_the_upgraded_shape_matches_a_fresh_one(self):
        upgraded = open_memory()
        fresh = open_memory()
        try:
            upgraded.executescript(CORE_SCHEMA)
            upgraded.executescript(
                self.DISPATCH_V13.read_text(encoding="utf-8"))
            upgraded.execute("PRAGMA user_version=13")
            migrations.run(upgraded)
            fresh.executescript(CORE_SCHEMA)
            fresh.executescript(DISPATCH_SCHEMA)
            for table in ("records", "refusals"):
                with self.subTest(table=table):
                    self.assertEqual(shape(upgraded)[table], shape(fresh)[table])
        finally:
            upgraded.close()
            fresh.close()
