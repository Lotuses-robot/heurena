"""An early error response must not reset the connection.

The 415 middleware returns before anything reads the request body. uvicorn
closes a connection whose receive buffer still holds unread request bytes, and
closing with unread data sends RST rather than FIN -- which discards the
response queued behind it. The client sees `ConnectionResetError` instead of
the error it was supposed to get, and sees it at random: the race is between
the response and the rest of the upload.

Measured against a real uvicorn on WSL before the fix:

    an 8-byte body      11 / 200 resets
    a 200 KB body      115 / 200 resets
    no body              0 / 200
    a 400 (body read)    0 / 200

The ratio tracks the body size, which is what identified the cause. It never
reproduced on Windows, so a test that ran on one platform would have missed
it -- these use a real socket against a real uvicorn rather than TestClient,
because TestClient has no socket and cannot reset anything.
"""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import unittest
import urllib.request

from heurena_server import config as config_module
from heurena_server.api.app import ALL_SCHEMAS, create_app
from heurena_server.core import accounts, db


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RealServerCase(unittest.TestCase):
    """A uvicorn process on a loopback socket, started once per class."""

    @classmethod
    def setUpClass(cls):
        import tempfile

        cls.port = free_port()
        cls.tmp = tempfile.mkdtemp(prefix="heurena-reset-")
        cls.db_path = os.path.join(cls.tmp, "db.sqlite")
        cls.token_invite = "inv-" + os.urandom(6).hex()

        conn = db.connect(cls.db_path)
        db.create_schema(conn, ALL_SCHEMAS)
        with db.transaction(conn) as cur:
            cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)",
                        (cls.token_invite, "2026-11-19T00:00:00Z"))
        conn.close()

        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(
            os.path.dirname(__file__), "..", "src")
        cls.log = open(os.path.join(cls.tmp, "server.log"), "w")
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "heurena_server",
             "--db", cls.db_path,
             "--problems-dir", os.path.join(
                 os.path.dirname(__file__), "..", "problems"),
             "--host", "127.0.0.1", "--port", str(cls.port),
             "--log-level", "warning"],
            env=env, stdout=cls.log, stderr=subprocess.STDOUT,
        )
        cls.base = f"http://127.0.0.1:{cls.port}"

        deadline = time.time() + 60
        while time.time() < deadline:
            if cls.server.poll() is not None:
                raise RuntimeError("server exited; see the log")
            try:
                with urllib.request.urlopen(cls.base + "/api/problems",
                                            timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:                       # noqa: BLE001
                time.sleep(0.2)
        else:
            raise RuntimeError("server never became healthy")

        request = urllib.request.Request(
            cls.base + "/api/auth/register",
            data=json.dumps({"inviteCode": cls.token_invite,
                             "username": "resetter",
                             "password": "password1"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=10) as response:
            cls.cookie = response.headers["Set-Cookie"].split(";")[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            cls.server.kill()
        cls.log.close()

    def write_with(self, *, ctype, body, path="/api/problems/gomoku/submission",
                   method="PUT", cookie=True):
        """Return (status, note). `note` is "ok" or the exception type.

        The note matters: an HTTPError whose body cannot be read is the bug.
        urllib raises HTTPError for any 4xx, so reading it is the step that
        has to succeed.
        """
        data = json.dumps(body).encode() if body is not None else None
        headers = {}
        if data is not None:
            headers["Content-Type"] = ctype
        if cookie:
            headers["Cookie"] = self.cookie
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                response.read()
                return response.status, "ok"
        except urllib.error.HTTPError as exc:
            try:
                exc.read()
                return exc.code, "ok"
            except Exception as nested:              # noqa: BLE001
                return exc.code, type(nested).__name__
        except Exception as exc:                     # noqa: BLE001
            return None, type(exc).__name__


class TestTheResponseSurvives(RealServerCase):
    def test_415_with_a_small_body_is_readable(self):
        for attempt in range(20):
            status, note = self.write_with(
                ctype="text/plain", body={"code": "x"})
            self.assertEqual(status, 415)
            self.assertEqual(
                note, "ok",
                f"attempt {attempt}: the 415 could not be read ({note}) -- "
                f"an unread request body makes uvicorn close with RST")

    def test_415_with_a_large_body_is_readable(self):
        # The case that failed roughly half the time before the fix.
        for attempt in range(10):
            status, note = self.write_with(
                ctype="text/plain", body={"code": "x" * 200_000})
            self.assertEqual(status, 415)
            self.assertEqual(
                note, "ok", f"attempt {attempt}: 200 KB body reset ({note})")

    def test_the_415_still_carries_its_error_envelope(self):
        import urllib.error

        request = urllib.request.Request(
            self.base + "/api/problems/gomoku/submission",
            data=json.dumps({"code": "x"}).encode(),
            headers={"Content-Type": "text/plain", "Cookie": self.cookie},
            method="PUT")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        payload = json.loads(caught.exception.read())
        self.assertEqual(payload["error"]["code"], "unsupported_media_type")


if __name__ == "__main__":
    unittest.main()