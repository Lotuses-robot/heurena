"""Does the 51st failed login get a 429?

End-to-end through the real app: the unit tests prove the window arithmetic,
this proves the route actually consults it before verifying the password.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, "src")
from starlette.testclient import TestClient          # noqa: E402

from heurena_server import config as config_module   # noqa: E402
from heurena_server.api.app import ALL_SCHEMAS, create_app  # noqa: E402
from heurena_server.core import db                   # noqa: E402


def main() -> int:
    tmp = tempfile.mkdtemp()
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA foreign_keys=ON")
    db.create_schema(conn, ALL_SCHEMAS)
    cfg = config_module.Config()
    app = create_app(db_path=":memory:", cfg=cfg, problems_dir="problems",
                     conn=conn, models_dir=os.path.join(tmp, "m"))

    with TestClient(app) as client:
        codes = []
        for _ in range(cfg.login_attempts + 2):
            r = client.post("/api/auth/login",
                            json={"username": "nobody", "password": "x"})
            codes.append(r.status_code)

        print(f"attempts allowed: {cfg.login_attempts}")
        print(f"  1st  -> {codes[0]}")
        print(f"  {cfg.login_attempts}th -> {codes[cfg.login_attempts - 1]}")
        print(f"  {cfg.login_attempts + 1}st -> {codes[cfg.login_attempts]}  (expect 429)")
        print(f"  {cfg.login_attempts + 2}nd -> {codes[cfg.login_attempts + 1]}")
        print(f"body: {r.json()}")

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())