"""Stress the 415 path from inside WSL, where the reset was seen once.

The only intermittent failure in eight full e2e runs was a ConnectionReset
while reading the body of a 415. It did not reproduce in 400 requests from
Windows. WSL's loopback is the difference, so this runs the same 400 requests
from there -- against a server it starts itself, with no dependency on the
Windows-side probe helpers.

    python flaky_wsl.py            # 400 requests
    ROUNDS=2000 python flaky_wsl.py
"""

import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.environ.get(
    "HEURENA_SERVER_DIR",
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PY = os.path.join(ROOT, ".venv", "bin", "python")
PORT = int(os.environ.get("PORT", "8820"))
ROUNDS = int(os.environ.get("ROUNDS", "400"))
BASE = f"http://127.0.0.1:{PORT}"

urllib.request.install_opener(
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
)


def seed_database(db_path, invite):
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from heurena_server.api.app import ALL_SCHEMAS
    from heurena_server.core import db

    conn = db.connect(db_path)
    db.create_schema(conn, ALL_SCHEMAS)
    with db.transaction(conn) as cur:
        cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)",
                    (invite, "2026-11-19T00:00:00Z"))
    conn.close()


def call(method, path, body=None, cookie=None, ctype="application/json"):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = ctype
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(BASE + path, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def main():
    workdir = "/tmp/heurena-flaky"
    subprocess.run(["rm", "-rf", workdir], check=True)
    os.makedirs(workdir)
    db_path = os.path.join(workdir, "db.sqlite")
    invite = "flaky-" + secrets.token_hex(6)
    seed_database(db_path, invite)

    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
    log = open(os.path.join(workdir, "server.log"), "w")
    server = subprocess.Popen(
        [PY, "-m", "heurena_server", "--db", db_path,
         "--problems-dir", os.path.join(ROOT, "problems"),
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "info"],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

    try:
        for _ in range(100):
            try:
                call("GET", "/api/problem")
                break
            except Exception:                          # noqa: BLE001
                time.sleep(0.2)
        else:
            raise SystemExit("server never started")

        status, payload = call("POST", "/api/auth/register",
                               {"inviteCode": invite, "username": "flaky",
                                "password": "password1"})
        assert status == 201, payload
        # Registration sets the cookie; log in to get it explicitly.
        request = urllib.request.Request(
            BASE + "/api/auth/login",
            data=json.dumps({"username": "flaky",
                             "password": "password1"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request) as response:
            cookie = response.headers["Set-Cookie"].split(";")[0]

        failures = []
        started = time.time()
        for index in range(ROUNDS):
            try:
                status, payload = call(
                    "PUT", "/api/problem/gomoku/tracks/main/mysubmission",
                    body={"code": "x"}, cookie=cookie, ctype="text/plain")
                if status != 415:
                    failures.append((index, f"status {status}"))
            except Exception as exc:                   # noqa: BLE001
                failures.append((index, f"{type(exc).__name__}: {exc}"))

        elapsed = time.time() - started
        print(f"{ROUNDS} requests in {elapsed:.1f}s, {len(failures)} failures")
        for failure in failures[:10]:
            print("  ", failure)
        return 1 if failures else 0
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())