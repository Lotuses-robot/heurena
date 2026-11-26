"""`PUT /mysubmission` over HTTP: JSON and multipart, and the two limits.

The route is the only one that accepts a content type other than JSON, and it
has two things the unit tests cannot see:

* the **415 middleware** still refuses multipart everywhere else, so opening
  this one path did not open the door generally;
* **`Content-Length` is checked before the body is read**. Without it a 64 MiB
  upload is bounded only by whatever the client sends -- the design measured
  170.7 MiB of peak memory for that payload, and multipart reduces it but does
  not bound it (`规格-model.bin提交.md` §3.4).

Everything below drives a real ASGI app through Starlette's test client.
"""

import json
import os
import sqlite3
import tempfile
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db
from heurena_server.versus import store

NOW = "2026-11-19T00:00:00Z"
MIB = 1024 * 1024


class RouteCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.models = os.path.join(self._tmp.name, "models")
        os.makedirs(self.models)

        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.token = "f" * 43
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at)"
                " VALUES ('gomoku','G','versus','s.md','j.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',40000,1120,"
                " 'fp',?)", (NOW,))
            cur.execute("INSERT INTO users (username,password_hash,created_at)"
                        " VALUES ('alice','x',?)", (NOW,))
            uid = cur.lastrowid
            cur.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,"
                "last_seen_at,expires_at) VALUES (?,?,?,?,?)",
                (accounts.hash_token(self.token), uid, NOW, NOW,
                 "2027-11-19T00:00:00Z"))
        self.app = create_app(
            db_path=":memory:", cfg=config_module.Config(),
            problems_dir=os.path.join(
                os.path.dirname(__file__), "..", "problems"),
            conn=self.conn, models_dir=self.models)
        self.path = "/api/problem/gomoku/tracks/main/mysubmission"

    def tearDown(self):
        self._tmp.cleanup()
        self.conn.close()

    def client(self):
        client = TestClient(self.app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        client.cookies.set("heurena_session", self.token)
        return client

    def put_json(self, payload):
        return self.client().put(self.path, json=payload)

    def put_form(self, *, code="code", language=None, model=None,
                 extra=None, as_field=False):
        """A real multipart PUT.

        httpx only chooses multipart when at least one part is a file, so a
        submission with no model would go as urlencoded and hit the 415
        middleware instead of the route. Sending `code` and `language` as
        filename-less file tuples keeps every call on the multipart path,
        which is what a browser's form upload does too.
        """
        files = {"code": (None, code)}
        if language is not None:
            files["language"] = (None, language)
        if model is not None:
            if as_field:
                files["model"] = (None, model.decode())
            else:
                files["model"] = ("model.bin", model,
                                  "application/octet-stream")
        files.update(extra or {})
        return self.client().put(self.path, files=files)


class TestJSONPathStillWorks(RouteCase):
    """The original contract, unchanged: no model, one JSON object."""

    def test_a_json_submission_is_accepted(self):
        response = self.put_json({"code": "print(1)", "language": "python"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["language"], "python")
        self.assertEqual(body["modelBytes"], 0)

    def test_a_json_submission_defaults_to_no_model(self):
        body = self.put_json({"code": "print(1)"}).json()
        self.assertEqual(body["modelBytes"], 0)
        self.assertEqual(body["quotaUsedBytes"], 0)

    def test_an_unknown_language_is_still_a_400(self):
        response = self.put_json({"code": "x", "language": "rust"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "unknown_language")


class TestMultipart(RouteCase):
    def test_a_multipart_submission_is_accepted(self):
        response = self.put_form(code="print(1)", language="python")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["codeHash"],
                         store.code_hash("print(1)"))

    def test_a_model_is_stored_and_charged(self):
        body = self.put_form(model=b"WEIGHTS").json()
        self.assertEqual(body["modelBytes"], len(b"WEIGHTS"))
        self.assertEqual(body["quotaUsedBytes"], len(b"WEIGHTS"))
        self.assertTrue(os.listdir(self.models),
                        "the blob must be on disk for modelRef to find it")

    def test_a_multipart_submission_without_a_model_still_works(self):
        body = self.put_form(code="print(2)").json()
        self.assertEqual(body["modelBytes"], 0)
        self.assertEqual(os.listdir(self.models), [])

    def test_an_empty_model_file_is_no_model(self):
        """A 0-byte file is what a form sends when the picker was left empty
        and the browser still included the part."""
        body = self.put_form(model=b"").json()
        self.assertEqual(body["modelBytes"], 0)
        self.assertEqual(os.listdir(self.models), [])

    def test_a_missing_code_field_is_a_400(self):
        """An absent part is `None`, which is not a string -- `code_empty`
        is for an *empty* one."""
        response = self.client().put(
            self.path, files={"language": (None, "python")})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "bad_request")

    def test_an_empty_code_field_is_refused(self):
        response = self.put_form(code="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "code_empty")

    def test_the_language_part_is_honoured(self):
        body = self.put_form(code="int main(){}", language="cpp").json()
        self.assertEqual(body["language"], "cpp")

    def test_a_text_part_named_model_is_refused(self):
        """A client that sends `model` as a form field is confused about the
        contract; encoding its text as a binary model would be a guess."""
        response = self.put_form(model=b"text", as_field=True)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "bad_request")


class TestContentLengthLimit(RouteCase):
    """The limit is checked before the body is read.

    TestClient does not let a test send a body larger than the server will
    read without actually reading it, so the important half -- "answered
    without consuming 64 MiB into memory" -- is asserted structurally: the
    refusal comes from the header, and a body one byte over is refused with
    the code the header check raises.
    """

    def test_an_over_large_body_is_a_413(self):
        limit = (config_module.Config().code_max_bytes
                 + store.MODEL_MAX_BYTES + MIB)
        # Declare more than the limit without sending it: `Content-Length` is
        # what the route reads, and a client that lies is exactly the case the
        # check exists for.
        response = self.client().put(
            self.path,
            content=b"x",
            headers={"Content-Type": "multipart/form-data; boundary=b",
                     "Content-Length": str(limit + 1)})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"]["code"], "request_too_large")

    def test_a_model_over_64_mib_is_a_413(self):
        """The per-model limit is checked after parsing, against the bytes
        actually received -- the header can only bound the total."""
        body = self.put_form(model=b"x" * (store.MODEL_MAX_BYTES + 1))
        self.assertEqual(body.status_code, 413)
        self.assertEqual(body.json()["error"]["code"], "model_too_large")


class TestTheMiddlewareIsNotOpenEverywhere(RouteCase):
    """Only the submission upload takes multipart; every other write is JSON.

    Widening the middleware to every route would let a cross-site form post
    reach endpoints that were written assuming a JSON body.
    """

    def test_a_multipart_post_to_match_is_still_a_415(self):
        response = self.client().post(
            "/api/problem/gomoku/tracks/main/match",
            files={"x": ("x", b"y")},
        )
        self.assertEqual(response.status_code, 415)

    def test_a_plain_text_put_to_the_submission_is_still_a_415(self):
        response = self.client().put(
            self.path, content=b"code", headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)


class TestQuotaOverHTTP(RouteCase):
    def test_the_response_carries_the_quota(self):
        body = self.put_form(model=b"x" * MIB).json()
        self.assertEqual(body["quotaUsedBytes"], MIB)
        self.assertEqual(body["quotaTotalBytes"], store.UPLOAD_QUOTA_BYTES)

    def test_a_second_upload_is_charged_again(self):
        self.put_form(model=b"x" * MIB)
        body = self.put_form(model=b"x" * MIB, code="changed").json()
        self.assertEqual(body["quotaUsedBytes"], 2 * MIB,
                         "the same content twice is two uploads")

    def test_reuse_over_http_does_not_move_the_quota(self):
        self.put_form(model=b"x" * MIB)
        body = self.put_form(code="changed").json()
        self.assertEqual(body["modelBytes"], 0)
        self.assertEqual(body["quotaUsedBytes"], MIB)


class TestTheModelIsVisibleWithoutUploading(RouteCase):
    """`GET /mysubmission` has to answer "what am I carrying".

    Resubmitting without a file reuses the previous model and charges nothing,
    so a client that has just loaded the page cannot otherwise tell whether a
    model is attached or how much of the 512 MiB quota is gone. Quota is never
    refunded, so this is not cosmetic.
    """

    get_path = "/api/problem/gomoku/tracks/main/mysubmission"

    def get(self):
        return self.client().get(self.get_path).json()

    def test_a_page_load_after_an_upload_sees_the_model(self):
        uploaded = self.put_form(model=b"WEIGHTS" * 1000).json()
        body = self.get()
        self.assertEqual(body["modelBytes"], uploaded["modelBytes"])
        self.assertEqual(body["modelHash"], uploaded["modelHash"])
        self.assertEqual(body["quotaUsedBytes"], uploaded["quotaUsedBytes"])

    def test_a_reused_model_still_shows_its_size(self):
        """A resubmission with no file pays nothing, but the model it inherited
        is still attached -- so the size must still be the model's, not 0.

        This asserted 0 until 2026-11-26, reading `submissions.model_bytes`
        (the charge) as the answer to "how big is my model". The page showed
        `当前模型 0.0 MiB` for a 0.47 MiB model, which is how it surfaced.
        """
        self.put_form(model=b"W" * 5000)
        self.put_form(code="a second submission, no file")
        body = self.get()
        self.assertEqual(body["modelBytes"], 5000,
                         "the inherited model is still 5000 bytes")
        self.assertIsNotNone(body["modelHash"],
                             "the inherited model is still attached")

    def test_the_quota_still_counts_the_charge_not_the_size(self):
        """The other half of the split: showing the size must not change what
        was charged. A reused model costs nothing, so the quota does not move."""
        first = self.put_form(model=b"W" * 5000).json()
        second = self.put_form(code="reuse it").json()
        self.assertEqual(first["modelBytes"], 5000)
        self.assertEqual(second["modelBytes"], 0, "nothing was uploaded")
        self.assertEqual(second["quotaUsedBytes"], first["quotaUsedBytes"],
                         "a reused model does not consume quota again")

    def test_a_submission_without_a_model_reports_none(self):
        self.put_form(code="no model here")
        body = self.get()
        self.assertEqual(body["modelBytes"], 0)
        self.assertIsNone(body["modelHash"])

    def test_the_quota_total_is_the_store_constant(self):
        self.put_form(model=b"x")
        self.assertEqual(self.get()["quotaTotalBytes"],
                         store.UPLOAD_QUOTA_BYTES)


class TestCollectedModelsStayAnswerable(RouteCase):
    """Collection drops the content, not the row (`011_models.sql`).

    The size and hash survive so "this program carried a 16.8 MB model, hash
    abc…" stays true after the bytes are gone. That is the whole reason the
    row is never deleted.
    """

    def test_the_public_detail_reports_the_model_without_the_bytes(self):
        model = b"WEIGHTS" * 100          # 7 bytes each
        body = self.put_form(model=model, code="print(1)").json()
        sid = body["id"]

        detail = self.client().get(
            f"/api/problem/gomoku/submission/{sid}").json()
        self.assertEqual(detail["modelBytes"], len(model))
        self.assertEqual(detail["modelHash"], body["modelHash"])
        # The bytes are not in the response, and neither is the internal id.
        self.assertNotIn("models", json.dumps(detail))
        self.assertNotIn("modelId", detail)

    def test_a_submission_without_a_model_says_zero(self):
        sid = self.put_form(code="print(2)").json()["id"]
        detail = self.client().get(
            f"/api/problem/gomoku/submission/{sid}").json()
        self.assertEqual(detail["modelBytes"], 0)
        self.assertIsNone(detail["modelHash"])


if __name__ == "__main__":
    unittest.main()