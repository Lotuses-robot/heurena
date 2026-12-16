"""Shared setup for the engineering tests.

A real database (in memory), a real pack on disk, and the pieces wired the way
`create_app` wires them -- but built by hand so each test can drive one
function without going through HTTP. The route tests build the whole app.

The pack is written to a temp directory rather than read from `problems/` so a
test can change its seeds without touching the shipped example, and so the
suite does not depend on a pack the author may rename.
"""

import json
import os
import sqlite3
import tempfile
import unittest

from heurena_server.core import db, events
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.engineering import advance, judge, settle, store
from heurena_server.engineering import type as engineering_type
from heurena_server.engineering.schema import SCHEMA as ENGINEERING_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA, ENGINEERING_SCHEMA)

NOW = "2026-11-19T10:00:00Z"

#: A submission's default code. Never executed by these tests -- the record
#: carries a reference, not the source -- so its content only has to be a
#: stable string whose hash is stable.
CODE = "print('hello')\n"


def meta(**overrides):
    base = {
        "title": "工程题",
        "kind": "engineering",
        "statement": "statement.md",
        "judge": "judge.py",
        "startsAt": "2026-01-01T00:00:00Z",
        "endsAt": "2027-01-01T00:00:00Z",
        "limits": {"cpuMs": 2000, "wallMs": 4000,
                   "playerMemMb": 128, "procLimit": 4,
                   "evaluationMs": 60000},
        "judgeMemMb": 64,
        "tracks": [{"id": "main", "name": "正式赛道"}],
        "seeds": ["0", "1", "2", "3", "4"],
        "systemTest": {"seeds": ["10", "11", "12"]},
    }
    base.update(overrides)
    return base


def write_pack(root, problem_id="eng", **overrides):
    """Create a pack directory and return its path."""
    directory = os.path.join(root, problem_id)
    os.makedirs(directory, exist_ok=True)
    for name, body in (("statement.md", "# 工程题\n"), ("judge.py", "print('j')\n")):
        with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
            f.write(body)
    with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta(**overrides), f, ensure_ascii=False)
    return directory


class EngineeringCase(unittest.TestCase):
    """A database with one engineering problem and a few players."""

    problem_id = "eng"
    track = "main"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.problems_dir = self._tmp.name
        self.pack_dir = write_pack(self.problems_dir, self.problem_id)

        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()

        # Point core's pack reader and dispatch's at the temp directory.
        from heurena_server.core import api as core_api
        from heurena_server.dispatch import api as dispatch_api
        core_api.configure(problems_dir=self.problems_dir)
        dispatch_api.configure(handlers={}, problems_dir=self.problems_dir,
                               advancers={})

        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,tracks,fingerprint,loaded_at)"
            " VALUES (?,?,'engineering','statement.md','judge.py',"
            " ?,?,128,?, 'fp',?)",
            (self.problem_id, "工程题", "2026-01-01T00:00:00Z",
             "2027-01-01T00:00:00Z",
             '[{"id":"main","name":"正式赛道"}]', NOW),
        )
        self.alice = self._user("alice")
        self.bob = self._user("bob")
        self.carol = self._user("carol")

        events.reset()

    def tearDown(self):
        events.reset()
        self._tmp.cleanup()
        self.conn.close()

    def _user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        return self.cur.lastrowid

    # ── helpers ──────────────────────────────────────────────────────────────

    def pack(self):
        from heurena_server.core import packs
        return packs.load_pack(self.pack_dir)

    def new_submission(self, user_id=None, *, code=CODE, language="python",
                       problem_id=None, now=NOW):
        """Insert a submission row directly, in `evaluating`."""
        return store.submit(
            self.cur,
            user_id=user_id if user_id is not None else self.alice,
            problem_id=problem_id or self.problem_id,
            track=self.track,
            code=code,
            language=language,
            now=now,
        )

    def records_of(self, submission_id, *, phase="contest"):
        self.cur.execute(
            "SELECT j.record_id, j.case_index FROM engineering_jobs j"
            " WHERE j.submission_id=? AND j.phase=? ORDER BY j.case_index",
            (submission_id, phase))
        return self.cur.fetchall()

    def state_of(self, record_id):
        self.cur.execute("SELECT state FROM records WHERE id=?", (record_id,))
        return self.cur.fetchone()[0]

    def finish_record(self, record_id, *, now=NOW):
        """Drive one record to finished the way dispatch does.

        Settles the record, then calls the handler and the advancer exactly as
        `dispatch.api.result` would -- so a test exercises the same seam the
        server does, including the advance step.
        """
        from heurena_server.dispatch import record as records
        records.claim(self.cur, token="t" * 64, now=now,
                      deadline="2099-01-01T00:00:00Z")
        self.cur.execute("SELECT key FROM records WHERE id=?", (record_id,))
        key = self.cur.fetchone()[0]
        finished = records.finish(self.cur, key=key, now=now)
        self.assertEqual(finished.status, "ok")
        return key

    def settle_record(self, record_id, outcome, *, now=NOW):
        """Finish a record with a judge outcome, through settle + advance."""
        self.finish_record(record_id, now=now)
        settle.apply(self.cur, record_id=record_id, outcome=outcome, now=now)
        advance.on_result(self.cur, record_id=record_id, now=now, gate=1)

    def declare_stats_tags(self, *words):
        """Give the pack a `statsTags` vocabulary, for the zero-fill tests."""
        path = os.path.join(self.pack_dir, "meta.json")
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        raw["statsTags"] = list(words)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)

    def system_records(self, submission_id):
        """Queue and create the system-test batch for one finished submission.

        Every contest record is finished first: `records.claim` takes the oldest
        `created` row regardless of phase, so a contest case left in flight
        would be handed out instead of the system case the caller asked for.
        """
        pack = self.pack()
        submission = store.submission(self.cur, submission_id)
        while store.job_count(self.cur, submission_id,
                              phase=store.PHASE_CONTEST) < len(pack.seeds):
            judge.top_up(self.cur, submission=submission, pack=pack, now=NOW)
        for rid, _index in self.records_of(submission_id):
            if self.state_of(rid) != "finished":
                self.settle_record(rid, {"score": 0, "reason": "ok"})
        store.set_status(self.cur, submission_id, status="done")
        store.mark_pending_system(self.cur, submission_id)
        judge.create_records(
            self.cur, submission=store.submission(self.cur, submission_id),
            pack=pack, phase=store.PHASE_SYSTEM,
            seeds=pack.system_test, now=NOW, limit=4)
        return self.records_of(submission_id, phase=store.PHASE_SYSTEM)
