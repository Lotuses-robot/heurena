"""POST /api/sandbox/ready: the beat that moves the wall clock off the download.

A dispatch that names models spends its first minutes fetching bytes. The
evaluation's wall clock must not include them, so the driver reports readiness
and this endpoint re-anchors the record's dispatch moment and expiry there
(`heurena-deploy/docs/模型就绪预取.md`).

Three properties are worth more than the happy path:

* **only the current key re-anchors.** A ready for a reclaimed or settled
  dispatch must not resurrect it, or the same game runs twice with two answers.
* **one window replaces the other.** After readiness the record's expiry is
  exactly "ready + evaluation wall + grace" -- the prefetch allowance is gone.
* **the new moment travels in the body.** `Date` stays the claim moment's
  channel; two meanings for one header is what the design rejected.
"""

import json
import os
import sqlite3
import tempfile
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, clock, db, packs
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.versus import api as versus_api, store

NOW = "2026-12-11T10:00:00Z"
TOKEN = "c" * 64
PACKS = os.path.join(os.path.dirname(__file__), "..", "problems")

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
    "resources": [],
}


def later(seconds):
    return clock.plus(NOW, seconds=seconds)


class ReadyCase(unittest.TestCase):
    """A real pack on disk, a real database, one claimed dispatch."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.problems = os.path.join(self.root, "problems")
        self.models = os.path.join(self.root, "models")
        pack = os.path.join(self.problems, "gomoku")
        os.makedirs(pack)
        os.makedirs(self.models)
        for name, content in (("statement.md", "# 五子棋"),
                              ("judge.py", "print('judge')\n"),
                              ("meta.json", json.dumps(META, ensure_ascii=False))):
            with open(os.path.join(pack, name), "w", encoding="utf-8") as f:
                f.write(content)

        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at)"
                " VALUES (?,?,?)", (accounts.hash_token(TOKEN), "t", NOW))
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
                " VALUES ('gomoku','G','versus','statement.md','judge.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',1120,'fp',?)",
                (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (1,'alice','x',?)", (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (2,'bob','x',?)", (NOW,))

        self.cfg = config_module.Config()
        self.app = create_app(db_path=":memory:", cfg=self.cfg,
                              problems_dir=self.problems, conn=self.conn,
                              models_dir=self.models)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.conn.close)

    # ── helpers ──────────────────────────────────────────────────────────────

    def submit(self, user_id, *, model=None):
        with db.transaction(self.conn) as cur:
            result = versus_api.put_submission(
                cur, user_id=user_id, problem_id="gomoku", track="main",
                code="print(1)\n", language="python", now=NOW,
                max_bytes=256 * 1024, model=model)
            if model:
                store.write_model_file(
                    self.models, digest=result["modelHash"], content=model)
        return result

    def claim(self, *, model=None, now=NOW):
        files = {
            "player_a.py": {"submissionId": self.submit(1, model=model)["id"]},
            "player_b.py": {"submissionId": self.submit(2)["id"]},
        }
        with db.transaction(self.conn) as cur:
            records.create(cur, problem_id="gomoku", seed="s", files=files,
                           players=2, now=now)
            dispatch = dispatch_api.work(
                cur, token=TOKEN, now=now,
                grace_seconds=self.cfg.key_grace_seconds,
                resolve_files=versus_api.resolve_files)
        self.assertIsNotNone(dispatch)
        return dispatch

    def row(self, record_id):
        return records.get(self.cur, record_id)

    def ready(self, key, *, token=TOKEN, body=None):
        with TestClient(self.app) as client:
            return client.post(
                "/api/sandbox/ready",
                json=body if body is not None else {"evaluationId": "1", "key": key},
                headers={"Authorization": f"Bearer {token}"})

    def span(self, record_id):
        row = self.row(record_id)
        return (clock.parse(row.deadline_at)
                - clock.parse(row.dispatched_at)).total_seconds()

    def evaluation_seconds(self):
        with open(os.path.join(self.problems, "gomoku", "meta.json"),
                  encoding="utf-8") as f:
            limits = json.load(f)["limits"]
        return -(-packs.evaluation_wall_ms(limits) // 1000)


class TestReadyRoute(ReadyCase):
    def test_the_answer_carries_the_new_dispatch_moment(self):
        dispatch = self.claim()
        response = self.ready(dispatch.payload["key"])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        moment = body["startedAt"]
        self.assertEqual(self.row(int(dispatch.payload["evaluationId"])).dispatched_at,
                         moment)
        self.assertGreaterEqual(clock.parse(moment), clock.parse(NOW))

    def test_the_window_after_ready_is_the_evaluations_own(self):
        dispatch = self.claim(model=b"W" * (5 * 1024 * 40))
        record_id = int(dispatch.payload["evaluationId"])
        before = self.span(record_id)
        self.assertEqual(before, 40 + self.cfg.prefetch_margin_seconds
                         + self.cfg.key_grace_seconds)
        self.assertEqual(self.ready(dispatch.payload["key"]).status_code, 200)
        self.assertEqual(self.span(record_id),
                         self.evaluation_seconds() + self.cfg.key_grace_seconds)

    def test_the_record_stays_dispatched_and_keeps_its_key(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        self.ready(dispatch.payload["key"])
        row = self.row(record_id)
        self.assertEqual(row.state, "dispatched")
        self.assertEqual(row.key, dispatch.payload["key"])
        self.assertEqual(row.dispatches, 1)

    def test_the_date_header_is_not_the_ready_moment(self):
        """`Date` belongs to /work. A ready answer carries its moment in the
        body, so nothing may set the request-scope dispatch value here."""
        dispatch = self.claim(model=b"WEIGHTS")
        response = self.ready(dispatch.payload["key"])
        self.assertLessEqual(len(response.headers.get_list("date")), 1)
        self.assertEqual(response.json()["startedAt"],
                         self.row(int(dispatch.payload["evaluationId"])).dispatched_at)

    def test_a_second_ready_reanchors_again(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        first = self.ready(dispatch.payload["key"]).json()["startedAt"]
        second = self.ready(dispatch.payload["key"]).json()["startedAt"]
        self.assertGreaterEqual(clock.parse(second), clock.parse(first))
        self.assertEqual(self.row(record_id).dispatched_at, second)
        self.assertEqual(self.span(record_id),
                         self.evaluation_seconds() + self.cfg.key_grace_seconds)

    def test_an_unknown_key_is_409(self):
        self.claim(model=b"WEIGHTS")
        response = self.ready("no-such-key")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "key_expired")

    def test_a_reclaimed_key_is_409_and_stays_in_the_pool(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        with db.transaction(self.conn) as cur:
            records.reclaim_expired(cur, now=later(999999))
        response = self.ready(dispatch.payload["key"])
        self.assertEqual(response.status_code, 409)
        row = self.row(record_id)
        self.assertEqual(row.state, "created")
        self.assertIsNone(row.key)

    def test_a_settled_key_is_409(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        with db.transaction(self.conn) as cur:
            records.finish(cur, key=dispatch.payload["key"], now=later(10))
        self.assertEqual(self.ready(dispatch.payload["key"]).status_code, 409)
        self.assertEqual(self.row(record_id).state, "finished")

    def test_a_key_from_a_previous_dispatch_is_409(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        with db.transaction(self.conn) as cur:
            records.reclaim_expired(cur, now=later(999999))
            again = records.claim(cur, token=TOKEN, now=later(1000000),
                                  deadline=later(1009000))
        self.assertEqual(again.id, record_id)
        self.assertEqual(self.ready(dispatch.payload["key"]).status_code, 409)
        self.assertEqual(self.row(record_id).key, again.key)

    def test_an_unknown_token_is_401(self):
        dispatch = self.claim(model=b"WEIGHTS")
        response = self.ready(dispatch.payload["key"], token="d" * 64)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.row(int(dispatch.payload["evaluationId"])).dispatched_at,
                         NOW)

    def test_a_missing_key_is_400(self):
        self.claim(model=b"WEIGHTS")
        response = self.ready("unused", body={"evaluationId": "1"})
        self.assertEqual(response.status_code, 400)

    def test_a_modelless_dispatch_needs_no_ready_and_keeps_its_window(self):
        dispatch = self.claim()
        record_id = int(dispatch.payload["evaluationId"])
        self.assertEqual(dispatch.payload["models"], [])
        self.assertEqual(self.span(record_id),
                         self.evaluation_seconds() + self.cfg.key_grace_seconds)


class TestServerRestart(unittest.TestCase):
    """A prefetch in flight when the server restarts is reclaimed, not resumed.

    Nothing about the fetch is stored, so the only recovery is the one every
    interrupted evaluation already uses: startup invalidates the keys, the
    record goes back to the pool, and a late ready is refused.

    A **file** database, because a restart is a second connection to the same
    bytes -- an in-memory one would test a different thing entirely.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.problems = os.path.join(self.root, "problems")
        self.models = os.path.join(self.root, "models")
        pack = os.path.join(self.problems, "gomoku")
        os.makedirs(pack)
        os.makedirs(self.models)
        for name, content in (("statement.md", "# 五子棋"),
                              ("judge.py", "print('judge')\n"),
                              ("meta.json", json.dumps(META, ensure_ascii=False))):
            with open(os.path.join(pack, name), "w", encoding="utf-8") as f:
                f.write(content)
        self.db_path = os.path.join(self.root, "heurena.db")
        self.cfg = config_module.Config()
        dispatch_api.configure(handlers={}, problems_dir=self.problems,
                               advancers={})
        dispatch_api.configure_models_dir(self.models)
        conn = db.connect(self.db_path)
        db.create_schema(conn, ALL_SCHEMAS)
        with db.transaction(conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at)"
                " VALUES (?,?,?)", (accounts.hash_token(TOKEN), "t", NOW))
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
                " VALUES ('gomoku','G','versus','statement.md','judge.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',1120,'fp',?)",
                (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (1,'alice','x',?)", (NOW,))
            cur.execute("INSERT INTO users (id,username,password_hash,created_at)"
                        " VALUES (2,'bob','x',?)", (NOW,))
            files = {
                "player_a.py": {"submissionId": self._submit(cur, 1, b"WEIGHTS")},
                "player_b.py": {"submissionId": self._submit(cur, 2, None)},
            }
            records.create(cur, problem_id="gomoku", seed="s", files=files,
                           players=2, now=NOW)
            self.dispatch = dispatch_api.work(
                cur, token=TOKEN, now=NOW,
                grace_seconds=self.cfg.key_grace_seconds,
                resolve_files=versus_api.resolve_files)
        conn.close()
        self.addCleanup(self._tmp.cleanup)

    def _submit(self, cur, user_id, model):
        result = versus_api.put_submission(
            cur, user_id=user_id, problem_id="gomoku", track="main",
            code="print(1)\n", language="python", now=NOW,
            max_bytes=256 * 1024, model=model)
        if model:
            store.write_model_file(self.models, digest=result["modelHash"],
                                   content=model)
        return result["id"]

    def restart(self):
        from heurena_server import lifecycle

        return lifecycle.open_and_prepare(
            self.db_path, problems_dir=self.problems, schemas=ALL_SCHEMAS)

    def record_id(self):
        return int(self.dispatch.payload["evaluationId"])

    def test_startup_returns_a_prefetching_record_to_the_pool(self):
        conn = self.restart()
        self.addCleanup(conn.close)
        row = records.get(conn.cursor(), self.record_id())
        self.assertEqual(row.state, "created")
        self.assertIsNone(row.key)
        self.assertEqual(row.dispatches, 1)

    def test_a_ready_after_the_restart_is_409(self):
        conn = self.restart()
        self.addCleanup(conn.close)
        app = create_app(db_path=self.db_path, cfg=self.cfg,
                         problems_dir=self.problems, models_dir=self.models)
        with TestClient(app) as client:
            response = client.post(
                "/api/sandbox/ready",
                json={"evaluationId": str(self.record_id()),
                      "key": self.dispatch.payload["key"]},
                headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(response.status_code, 409)

    def test_the_record_is_dispatched_again_with_its_manifest(self):
        conn = self.restart()
        self.addCleanup(conn.close)
        with db.transaction(conn) as cur:
            again = dispatch_api.work(
                cur, token=TOKEN, now=later(10),
                grace_seconds=self.cfg.key_grace_seconds,
                resolve_files=versus_api.resolve_files)
        self.assertIsNotNone(again)
        self.assertEqual(int(again.payload["evaluationId"]), self.record_id())
        self.assertEqual(again.payload["models"],
                         self.dispatch.payload["models"])
        self.assertEqual(records.get(conn.cursor(), self.record_id()).dispatches, 2)


class TestPrefetchFailure(ReadyCase):
    """A fetch that cannot finish settles as a failed evaluation, not a refusal."""

    def failure(self, key, detail):
        with db.transaction(self.conn) as cur:
            return dispatch_api.result(
                cur, token=TOKEN, now=later(10),
                body={"evaluationId": "1", "key": key, "ok": False,
                      "error": {"kind": "internal_error", "detail": detail}})

    def test_the_record_settles_with_no_verdict(self):
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        digest = dispatch.payload["players"]["a"]["modelRef"]
        self.assertEqual(self.failure(dispatch.payload["key"],
                                      f"model {digest}: 404"), "ok")
        row = self.row(record_id)
        self.assertEqual(row.state, "finished")
        self.assertEqual(self.cur.execute(
            "SELECT COUNT(*) FROM versus_records WHERE record_id=?",
            (record_id,)).fetchone()[0], 0)

    def test_it_is_not_a_refusal(self):
        """Returning it to the pool would make this machine fetch the same
        bytes again and fail again, forever."""
        dispatch = self.claim(model=b"WEIGHTS")
        record_id = int(dispatch.payload["evaluationId"])
        self.failure(dispatch.payload["key"], "model download failed")
        self.assertEqual(self.row(record_id).state, "finished")
        self.assertEqual(self.row(record_id).dispatches, 1)
        self.assertEqual(self.cur.execute("SELECT COUNT(*) FROM refusals")
                         .fetchone()[0], 0)

    def test_a_ready_after_the_failure_is_409(self):
        dispatch = self.claim(model=b"WEIGHTS")
        self.failure(dispatch.payload["key"], "model download failed")
        self.assertEqual(self.ready(dispatch.payload["key"]).status_code, 409)


if __name__ == "__main__":
    unittest.main()