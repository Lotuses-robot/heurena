"""The single-resource endpoint returns the file, not a JSON envelope.

`GET /api/problems/{id}/resources/{name}` answers with the file's bytes and a
content type chosen from its extension. A client that wants to show a template
in an editor, or save it, does not have to unwrap a `{"content": "..."}` object
first -- and a non-UTF-8 file would not survive being put in a JSON string.

The list endpoint keeps its JSON; it is metadata, not a file.
"""

import os
import sqlite3
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db

PACKS = os.path.join(os.path.dirname(__file__), "..", "problems")


class ResourceFileCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at) VALUES ('gomoku','G','versus',"
                " 'statement.md','judge.py','2026-01-01T00:00:00Z',"
                " '2027-01-01T00:00:00Z',60000,512,'fp',"
                " '2026-11-19T00:00:00Z')")
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('alice','x','2026-11-19T00:00:00Z')")
            uid = cur.lastrowid
            token = "a" * 43
            cur.execute("INSERT INTO sessions (token_hash,user_id,created_at,"
                        "last_seen_at,expires_at) VALUES (?,?,?,?,?)",
                        (accounts.hash_token(token), uid,
                         "2026-11-19T00:00:00Z", "2026-11-19T00:00:00Z",
                         "2027-11-19T00:00:00Z"))
        self.token = token
        self.app = create_app(db_path=":memory:", cfg=config_module.Config(),
                              problems_dir=PACKS, conn=self.conn)

    def tearDown(self):
        self.conn.close()

    def get(self, path):
        with TestClient(self.app) as client:
            client.cookies.set("heurena_session", self.token)
            return client.get(path)

    def expected(self, name):
        path = os.path.join(PACKS, "gomoku", name)
        with open(path, "rb") as f:
            return f.read()


class TestTheBodyIsTheFile(ResourceFileCase):
    def test_the_bytes_are_exactly_the_file(self):
        response = self.get("/api/problems/gomoku/resources/template.py")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.expected("template.py"))

    def test_it_is_not_json(self):
        response = self.get("/api/problems/gomoku/resources/template.py")
        self.assertFalse(response.headers["content-type"].startswith(
            "application/json"), response.headers["content-type"])
        self.assertEqual(response.text,
                         self.expected("template.py").decode("utf-8"))

    def test_the_content_type_follows_the_extension(self):
        response = self.get("/api/problems/gomoku/resources/template.py")
        ctype = response.headers["content-type"]
        self.assertTrue(ctype.startswith("text/x-python") or
                        ctype.startswith("text/plain"), ctype)

    def test_a_second_resource_works_too(self):
        response = self.get("/api/problems/gomoku/resources/renju.py")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.expected("renju.py"))


class TestTheListStaysJson(ResourceFileCase):
    def test_the_list_is_still_an_object(self):
        response = self.get("/api/problems/gomoku/resources")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith(
            "application/json"))
        names = [f["name"] for f in response.json()["files"]]
        self.assertEqual(names, ["template.py", "renju.py"])


class TestRefusals(ResourceFileCase):
    def test_the_judge_is_still_unreachable(self):
        self.assertEqual(
            self.get("/api/problems/gomoku/resources/judge.py").status_code, 404)

    def test_an_unknown_name_is_404(self):
        self.assertEqual(
            self.get("/api/problems/gomoku/resources/nope.py").status_code, 404)

    def test_anonymous_is_401(self):
        with TestClient(self.app) as client:
            response = client.get("/api/problems/gomoku/resources/template.py")
        self.assertEqual(response.status_code, 401)

    def test_the_error_is_still_the_json_envelope(self):
        """A refusal is an error, not a file: it keeps the standard shape."""
        response = self.get("/api/problems/gomoku/resources/nope.py")
        self.assertEqual(response.json()["error"]["code"], "resource_not_found")


if __name__ == "__main__":
    unittest.main()