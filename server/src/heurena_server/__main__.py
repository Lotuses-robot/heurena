"""Entry point: parse args, open the database, load packs, serve.

Startup order matters in two places and both are enforced here rather than
documented and hoped for:

* the three schemas are applied core -> dispatch -> versus, because each refers
  to tables created by the one before;
* every in-flight dispatch is invalidated before serving, so a result that
  arrives for a game the previous process started cannot settle normally.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn

from heurena_server import config as config_module
from heurena_server.api.app import create_app


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="heurena-server",
        epilog="Run with --check-pack to validate a pack without starting the "
               "server. Everything else starts it.",
    )
    p.add_argument("--db", default="heurena.db", help="SQLite file (not on /mnt)")
    p.add_argument("--problems-dir", default="problems")
    p.add_argument("--models-dir", default=None,
                   help="where model.bin blobs live (default: the configured "
                        "path, /srv/heurena/models). Must be a directory the "
                        "server can write to -- a non-root server cannot use "
                        "the default, which is root:root 755.")
    p.add_argument("--driver-models-dir", default=None,
                   help="how the SANDBOX spells --models-dir, when the two "
                        "processes see the same directory differently. Only "
                        "needed when the server and the driver are in "
                        "different worlds: a Windows server writing "
                        "C:/.../models and a WSL driver reading "
                        "/mnt/c/.../models. Defaults to the same path, which "
                        "is right whenever both run on Linux.")
    p.add_argument("--static-dir", default=None, help="built frontend (optional)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--trust-forwarded-for", action="store_true",
                   help="believe X-Forwarded-For when identifying a client. "
                        "Required behind a reverse proxy, or every request "
                        "looks like it came from the proxy: one shared "
                        "login-attempt budget for the whole site. Never turn "
                        "this on when the server is directly reachable -- a "
                        "client can forge the header and get a fresh identity "
                        "per request.")
    p.add_argument("--secure-cookies", action="store_true",
                   help="set Secure on the login cookie (required in production)")
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--check-pack", metavar="DIR", nargs="+", default=None,
                   help="validate problem pack directories and exit; "
                        "no server, no database")
    return p





def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # `--log-level warning` is how an operator writes it; logging wants
    # WARNING. Accept the lowercase spelling rather than failing at startup
    # with "Unknown level", which is a confusing way to die.
    level = getattr(logging, str(args.log_level).upper(), None)
    if not isinstance(level, int):
        print(f"unknown log level: {args.log_level}", file=sys.stderr)
        return 2
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.db.startswith("/mnt/"):
        print("refusing to use a database on /mnt: SQLite locking is unreliable on 9p",
              file=sys.stderr)
        return 2

    if args.check_pack:
        from heurena_server.core import checkpack
        return checkpack.main(args.check_pack)

    cfg = config_module.Config(
        secure_cookies=args.secure_cookies,
        trust_forwarded_for=args.trust_forwarded_for,
        driver_models_dir=args.driver_models_dir,
    )
    app = create_app(db_path=args.db, cfg=cfg, problems_dir=args.problems_dir,
                     static_dir=args.static_dir, models_dir=args.models_dir,
                     driver_models_dir=args.driver_models_dir)
    # One worker, always: the scheduler and the long-poll registry live in this
    # process, and a second one would run a second scheduler.
    uvicorn.run(
        app, host=args.host, port=args.port, workers=1,
        log_level=args.log_level.lower(),
        # uvicorn appends its own Date to every response, one second stale.
        # The dispatch response must carry the dispatch moment (S80), and two
        # Date values in one header make a client read the wrong one -- see
        # api/app.py's DateHeaderMiddleware. With this off, the application is
        # the only source.
        date_header=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
