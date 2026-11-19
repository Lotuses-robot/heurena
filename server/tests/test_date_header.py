"""The Date header, which is the difference between a working evaluation and a
permanent wall kill.

Found the hard way during the first cross-machine run: the server sent

    Date: Thu, 19 Nov 2026 05:26:05 GMT, Thu, 19 Nov 2026 05:26:05 GMT

because uvicorn appends its own Date to every response and assigning on the
Response object appends rather than replaces. `parsedate_to_datetime` takes the
first value and ignores the timezone on the second, so a sandbox in UTC+8
computed an elapsed of 28800 seconds and killed every evaluation one second
after it started.

Both tests here run a real ASGI app through a real client. An assertion that
the header merely exists would have passed while every game was being killed,
which is exactly what happened.
"""

import email.utils
import os
import sqlite3
import time
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db

#: The real pack: /work reads the judge and statement off disk on every
#: dispatch, so a fake directory would make it fail for an unrelated reason.
PACKS = os.path.join(os.path.dirname(__file__), "..", "problems")


class DateCase(unittest.TestCase):
    def setUp(self):
        # check_same_thread=False for the test only: TestClient runs the app in
        # its own thread. Production keeps sqlite3's default, which is what
        # caught the real thread mismatch during integration.
        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False
        )
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.token = "a" * 64
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
                (accounts.hash_token(self.token), "t", "2026-11-19T00:00:00Z"),
            )
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at)"
                " VALUES ('gomoku','G','versus','s.md','judge.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',60000,512,'fp',"
                " '2026-11-19T00:00:00Z')"
            )
            cur.execute(
                "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
                " VALUES ('gomoku','seed','{}',2,'created','2026-11-19T00:00:00Z')"
            )
        self.app = create_app(
            db_path=":memory:", cfg=config_module.Config(),
            problems_dir=PACKS, conn=self.conn,
        )

    def tearDown(self):
        self.conn.close()


class TestExactlyOneDate(DateCase):
    def test_the_dispatch_response_carries_one_date(self):
        with TestClient(self.app) as client:
            response = client.get(
                "/api/sandbox/work",
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(response.status_code, 200)
        dates = response.headers.get_list("date")
        self.assertEqual(
            len(dates), 1,
            f"a Date list makes clients read one value and ignore the rest: {dates}",
        )

    def test_the_date_is_the_dispatch_moment_not_now(self):
        # The header must be within a second or two of the request, not hours
        # off. A timezone-skewed or stale value is what killed every game.
        before = time.time()
        with TestClient(self.app) as client:
            response = client.get(
                "/api/sandbox/work",
                headers={"Authorization": f"Bearer {self.token}"},
            )
        after = time.time()
        dates = response.headers.get_list("date")
        self.assertEqual(len(dates), 1)
        stamped = email.utils.parsedate_to_datetime(dates[0]).timestamp()
        self.assertGreaterEqual(stamped, before - 1)
        self.assertLessEqual(stamped, after + 1)

    def test_a_response_without_a_dispatch_has_no_date_of_ours(self):
        # Ordinary endpoints must not carry a stale dispatch timestamp.
        with TestClient(self.app) as client:
            response = client.get("/api/problems")
        self.assertEqual(response.status_code, 200)
        # Zero or one: whatever the framework does, never two.
        self.assertLessEqual(len(response.headers.get_list("date")), 1)


if __name__ == "__main__":
    unittest.main()