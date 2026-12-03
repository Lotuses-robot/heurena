"""A throwaway server with a prepared database, for the probes.

Unlike tools/integration/server.py this does not exec into the server: it
prepares the database and exits, so a probe can start and stop the server
several times against the same data (that is how the restart probe works).

    python setup.py <workdir> [--problems DIR] [--label L]

Prints the sandbox token. The invites are written to <workdir>/env.json.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixtures  # noqa: E402

sys.path.insert(0, fixtures.SRC)
from heurena_server.api.app import ALL_SCHEMAS   # noqa: E402
from heurena_server.core import accounts, db     # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("workdir")
    parser.add_argument("--invites", type=int, default=8)
    parser.add_argument("--keep", action="store_true",
                        help="reuse an existing database instead of recreating")
    args = parser.parse_args()

    os.makedirs(args.workdir, exist_ok=True)
    db_path = os.path.join(args.workdir, "db.sqlite")

    token = os.environ.get("PROBE_SANDBOX_TOKEN") or os.urandom(32).hex()
    invites = {}

    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(db_path + suffix)
            except FileNotFoundError:
                pass

        conn = db.connect(db_path)
        db.create_schema(conn, ALL_SCHEMAS)
        now = "2026-11-19T00:00:00Z"
        with db.transaction(conn) as cur:
            for index in range(args.invites):
                code = f"inv-{os.urandom(6).hex()}"
                cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)",
                            (code, now))
                invites[f"player{index}"] = code
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
                (accounts.hash_token(token), "probe", now))
        conn.close()

        with open(os.path.join(args.workdir, "env.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"db": db_path, "token": token, "invites": invites}, f)

    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())