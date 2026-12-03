"""Which responses reset, and is it the unread request body?

Hypothesis: the 415 comes from a middleware that returns before reading the
request body. uvicorn then closes a connection whose receive buffer still
holds the client's JSON. The kernel sends RST rather than FIN, and a client
still reading the response loses the tail.

If that is it, the reset depends on the *body being unread*, not on the
status code. Three predictions:

  1. a 415 with an empty body never resets
  2. a 400 (body read, then rejected) never resets
  3. a 415 with a large body resets more often than with a tiny one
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
PORT = int(os.environ.get("PORT", "8821"))
ROUNDS = int(os.environ.get("ROUNDS", "300"))
BASE = f"http://127.0.0.1:{PORT}"

urllib.request.install_opener(
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
)


def seed(db_path, invite):
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from heurena_server.api.app import ALL_SCHEMAS
    from heurena_server.core import db

    conn = db.connect(db_path)
    db.create_schema(conn, ALL_SCHEMAS)
    with db.transaction(conn) as cur:
        cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)",
                    (invite, "2026-11-19T00:00:00Z"))
    conn.close()


def request(method, path, body, cookie, ctype):
    data = json.dumps(body).encode() if body is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = ctype
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, "ok"
    except urllib.error.HTTPError as exc:
        try:
            exc.read()
            return exc.code, "ok"
        except Exception as nested:                     # noqa: BLE001
            return exc.code, type(nested).__name__
    except Exception as exc:                            # noqa: BLE001
        return None, type(exc).__name__


def trial(label, *, method, path, body, cookie, ctype, rounds=ROUNDS):
    failures = 0
    for _ in range(rounds):
        status, note = request(method, path, body, cookie, ctype)
        if note != "ok":
            failures += 1
    print(f"  {label:<46} {failures}/{rounds} reset")


def main():
    workdir = "/tmp/heurena-reset"
    subprocess.run(["rm", "-rf", workdir], check=True)
    os.makedirs(workdir)
    db_path = os.path.join(workdir, "db.sqlite")
    invite = "reset-" + secrets.token_hex(6)
    seed(db_path, invite)

    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
    log = open(os.path.join(workdir, "server.log"), "w")
    server = subprocess.Popen(
        [PY, "-m", "heurena_server", "--db", db_path,
         "--problems-dir", os.path.join(ROOT, "problems"),
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        ready = False
        for _ in range(150):
            try:
                with urllib.request.urlopen(BASE + "/api/problem", timeout=2) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:                           # noqa: BLE001
                time.sleep(0.2)
        if not ready:
            print("server never started:")
            log.flush()
            with open(os.path.join(workdir, "server.log")) as f:
                print(f.read()[-2000:])
            return 1

        req = urllib.request.Request(
            BASE + "/api/auth/register",
            data=json.dumps({"inviteCode": invite, "username": "resetter",
                             "password": "password1"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as response:
            cookie = response.headers["Set-Cookie"].split(";")[0]

        print("415, request body present (the failing case):")
        trial("PUT submission, text/plain, body {\"code\":\"x\"}",
              method="PUT", path="/api/problem/gomoku/tracks/main/mysubmission",
              body={"code": "x"}, cookie=cookie, ctype="text/plain")

        print("415, no request body at all:")
        trial("POST match, text/plain, no body",
              method="POST", path="/api/problem/gomoku/tracks/main/match",
              body=None, cookie=cookie, ctype="text/plain")

        print("415, a much larger body:")
        trial("PUT submission, text/plain, 200 KB body",
              method="PUT", path="/api/problem/gomoku/tracks/main/mysubmission",
              body={"code": "x" * 200_000}, cookie=cookie, ctype="text/plain")

        print("400 from inside the handler (body was read first):")
        trial("PUT submission, JSON, empty code",
              method="PUT", path="/api/problem/gomoku/tracks/main/mysubmission",
              body={"code": ""}, cookie=cookie, ctype="application/json")

        print("401 from a dependency (no body read either):")
        trial("PUT submission, JSON, no cookie",
              method="PUT", path="/api/problem/gomoku/tracks/main/mysubmission",
              body={"code": "x"}, cookie=None, ctype="application/json")

        print("200, the happy path:")
        trial("GET problems",
              method="GET", path="/api/problem", body=None, cookie=None,
              ctype="application/json")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())