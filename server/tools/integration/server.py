#!/usr/bin/env python3
"""Start a server with a throwaway database, for integration work by hand.

Creates a temporary SQLite file, seeds two invites and one sandbox token, then
execs the real server against it. Prints the token and invites on stdout so a
sandbox and a browser can be pointed at it.

    python tools/integration/server.py --port 8802
    python tools/integration/server.py --port 8802 --data-dir /tmp/heurena-integ

Run from the server directory with the venv interpreter. The database goes
under a temp directory, never on /mnt (9p makes SQLite locking unreliable, and
__main__ refuses it).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from heurena_server.api.app import ALL_SCHEMAS
from heurena_server.core import accounts, db


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8801)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument(
        "--data-dir",
        default=os.path.join(tempfile.gettempdir(), "heurena-integ"),
    )
    parser.add_argument("--players", type=int, default=3)
    parser.add_argument("--models-dir", default=None,
                        help="where model blobs live; defaults to the "
                             "server's configured path, which a non-root "
                             "server usually cannot write")
    args = parser.parse_args()

    os.makedirs(args.data_dir, exist_ok=True)
    db_path = os.path.join(args.data_dir, "db.sqlite")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(db_path + suffix):
            os.remove(db_path + suffix)

    invites = {f"player{i}": "inv-" + os.urandom(6).hex()
               for i in range(args.players)}
    token = os.urandom(32).hex()

    conn = db.connect(db_path)
    db.create_schema(conn, ALL_SCHEMAS)
    now = "2026-11-19T00:00:00Z"
    with db.transaction(conn) as cur:
        for code in invites.values():
            cur.execute(
                "INSERT INTO invites (code, created_at) VALUES (?,?)", (code, now)
            )
        cur.execute(
            "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
            (accounts.hash_token(token), "integration", now),
        )
    conn.close()

    with open(os.path.join(args.data_dir, "env.json"), "w", encoding="utf-8") as f:
        json.dump({"db": db_path, "token": token, "invites": invites}, f)

    # Written to stdout rather than a file so a human can copy them out of the
    # terminal, which is how these are actually used.
    print(f"TOKEN={token}", flush=True)
    print(f"INVITES={json.dumps(invites)}", flush=True)
    print(f"DB={db_path}", flush=True)
    print(f"URL=http://127.0.0.1:{args.port}", flush=True)

    problems = os.path.join(
        os.path.dirname(__file__), "..", "..", "problems"
    )
    argv = [
        sys.executable, "-m", "heurena_server",
        "--db", db_path, "--problems-dir", os.path.abspath(problems),
        "--host", args.host, "--port", str(args.port), "--log-level", "info",
    ]
    if args.models_dir:
        argv += ["--models-dir", os.path.abspath(args.models_dir)]
    os.execv(sys.executable, argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())