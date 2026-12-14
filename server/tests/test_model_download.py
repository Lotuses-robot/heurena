"""`GET /api/sandbox/model/{hash}`: the other half of `modelRef`.

The payload names a model by its sha256 and nothing else, so this endpoint is
the only way bytes reach a sandbox that shares no filesystem with the server.
Three things are load-bearing:

* **the token is the sandbox whitelist**, the same one `/work` checks -- a
  model is uploaded by a person and read by the judging fleet, never by a
  browser;
* **two sources**: a fresh upload leaves a file, a migrated database has only
  `content`, and a model that has neither is collected (404, which is the
  server side of `modelRef: null`);
* **the answer is streamed**, so a 64 MiB model is not one allocation. The
  database fallback reads it in slices; the test drives a model larger than a
  slice to prove more than one read happens.
"""

import hashlib
import os
import sqlite3
import tempfile
import unittest

from starlette.testclient import TestClient

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, MODEL_CHUNK_BYTES, create_app
from heurena_server.core import accounts, db

NOW = "2026-12-11T00:00:00Z"
TOKEN = "5" * 64


class DownloadCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.models = os.path.join(self._tmp.name, "models")
        os.makedirs(self.models)

        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash, label, created_at)"
                " VALUES (?,?,?)", (accounts.hash_token(TOKEN), "t", NOW))
        self.app = create_app(
            db_path=":memory:", cfg=config_module.Config(),
            problems_dir=os.path.join(
                os.path.dirname(__file__), "..", "problems"),
            conn=self.conn, models_dir=self.models)

    def tearDown(self):
        self._tmp.cleanup()
        self.conn.close()

    def client(self):
        client = TestClient(self.app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def add_model(self, content, *, on_disk=True, in_db=True):
        digest = hashlib.sha256(content).hexdigest()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO models (hash, content, size_bytes, created_at)"
                " VALUES (?,?,?,?)",
                (digest, content if in_db else None, len(content), NOW))
        if on_disk:
            with open(os.path.join(self.models, f"{digest}.bin"), "wb") as f:
                f.write(content)
        return digest

    def get(self, digest, *, token=TOKEN):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client().get(f"/api/sandbox/model/{digest}", headers=headers)


class TestAuthentication(DownloadCase):
    def test_no_token_is_401(self):
        digest = self.add_model(b"WEIGHTS")
        self.assertEqual(self.get(digest, token=None).status_code, 401)

    def test_an_unknown_token_is_401(self):
        digest = self.add_model(b"WEIGHTS")
        self.assertEqual(self.get(digest, token="f" * 64).status_code, 401)


class TestNotFound(DownloadCase):
    def test_an_unknown_hash_is_404(self):
        response = self.get("0" * 64)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "model_not_found")

    def test_a_collected_model_is_404(self):
        """No file and `content = NULL`: the model is gone, not broken."""
        digest = self.add_model(b"WEIGHTS", on_disk=False, in_db=False)
        self.assertEqual(self.get(digest).status_code, 404)

    def test_a_path_shaped_value_is_404_not_a_file_read(self):
        response = self.get("../../etc/passwd")
        self.assertEqual(response.status_code, 404)


class TestTheBytes(DownloadCase):
    def test_the_file_is_served(self):
        content = b"WEIGHTS-FROM-DISK"
        digest = self.add_model(content)
        response = self.get(digest)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, content)
        self.assertEqual(len(response.content), len(content))

    def test_the_database_is_the_fallback_when_the_file_is_missing(self):
        """A migrated database has the BLOB and no file: the normal shape on
        ECS after the split, because the old host's disk did not come along."""
        content = b"WEIGHTS-IN-THE-DATABASE"
        digest = self.add_model(content, on_disk=False)
        response = self.get(digest)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, content)

    def test_a_model_larger_than_one_slice_arrives_intact(self):
        content = bytes(range(256)) * (MODEL_CHUNK_BYTES * 2 // 256 + 7)
        self.assertGreater(len(content), MODEL_CHUNK_BYTES * 2)
        digest = self.add_model(content, on_disk=False)
        response = self.get(digest)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, content)
        self.assertEqual(hashlib.sha256(response.content).hexdigest(), digest)
