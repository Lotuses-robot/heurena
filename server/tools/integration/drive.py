#!/usr/bin/env python3
"""Drive one real match against a running server, by hand.

Registers two fresh users, submits the gomoku demo for both, starts a
match, and prints the server's view of it once a second. Nothing is asserted:
this is for watching a real judge run through the real protocol.

    python tools/integration/drive.py --base http://127.0.0.1:8802

Needs a server started by `tools/integration/server.py`, because it reads the
sandbox token and invites that script wrote.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

urllib.request.install_opener(
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
)


def call(base, method, path, body=None, cookie=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(base + path, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            header = response.headers.get("set-cookie")
            return (
                response.status,
                json.loads(raw) if raw else None,
                header.split(";")[0] if header else None,
            )
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, (json.loads(raw) if raw else None), None
        except json.JSONDecodeError:
            return exc.code, raw.decode(errors="replace")[:200], None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8801")
    parser.add_argument("--data-dir",
                        default=os.path.join("/tmp", "heurena-integ"))
    parser.add_argument("--games", type=int, default=3,
                        help="stop after this many completed games")
    args = parser.parse_args()

    env = json.load(open(os.path.join(args.data_dir, "env.json"),
                         encoding="utf-8"))

    from heurena_server.core import db

    def fresh_invite():
        code = "drv-" + uuid.uuid4().hex[:10]
        conn = db.connect(env["db"])
        with db.transaction(conn) as cur:
            cur.execute(
                "INSERT INTO invites (code, created_at) VALUES (?,?)",
                (code, "2026-11-19T00:00:00Z"),
            )
        conn.close()
        return code

    tag = uuid.uuid4().hex[:5]
    players = {}
    for side in ("a", "b"):
        name = f"p{tag}{side}"
        status, payload, cookie = call(
            args.base, "POST", "/api/auth/register",
            {"inviteCode": fresh_invite(), "username": name,
             "password": name + "pass"},
        )
        print(f"{name}: register {status}")
        if status != 201:
            print(payload)
            return 1
        players[name] = cookie

    demo = open(os.path.join(ROOT, "problems", "gomoku", "demo.py"),
                encoding="utf-8").read()
    for name, cookie in players.items():
        status, _, _ = call(args.base, "PUT", "/api/problem/gomoku/tracks/ai/mysubmission",
                            {"code": demo}, cookie)
        print(f"{name}: submit {status}")

    first_name, first_cookie = next(iter(players.items()))
    status, payload, _ = call(args.base, "POST", "/api/problem/gomoku/tracks/ai/match",
                              {}, first_cookie)
    print(f"{first_name}: match {status} {payload}")

    for tick in range(60):
        time.sleep(1)
        _, payload, _ = call(args.base, "GET", "/api/problem/gomoku/tracks/ai/match",
                             cookie=first_cookie)
        match = (payload or {}).get("match")
        if match is None:
            print(f"t={tick}s: match finished")
            break
        print(f"t={tick}s: {match['status']} "
              f"{match['gamesCompleted']}/{match['gamesTarget']}")
        if match["gamesCompleted"] >= args.games:
            break

    _, payload, _ = call(args.base, "GET",
                         "/api/problem/gomoku/tracks/ai/games?page=1&limit=3",
                         cookie=first_cookie)
    print("games:", json.dumps(payload, ensure_ascii=False, indent=2)[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main())