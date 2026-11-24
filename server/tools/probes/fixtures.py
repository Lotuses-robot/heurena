"""Where the probes are in a run: server fixtures, tokens, invites."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(REPO, "src")

#: The interpreter that runs the server. `sys.executable` by default, so a
#: probe started with the repository's venv uses that venv. Override with
#: PROBE_PYTHON when the server has to run somewhere other than where the
#: probe does -- the Windows/WSL split, which is how the cross-machine probes
#: are run.
PYTHON = os.environ.get("PROBE_PYTHON") or sys.executable


def load_env(workdir):
    """The env.json that tools/integration/server.py writes."""
    with open(os.path.join(workdir, "env.json"), encoding="utf-8") as f:
        return json.load(f)


def start_server(workdir, *, port, problems_dir, python=PYTHON, extra=()):
    """Start the server against `workdir`'s database. Returns the process."""
    # Refuse a busy port. Without this the health check below answers from
    # whatever was already listening, and the probe silently tests the wrong
    # server -- which happened: a stale integration server on 8802 listed
    # `gomoku` while this probe was asserting on a pack directory of its own.
    _require_free(port)
    log_path = os.path.join(workdir, "server.log")
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC
    env["PYTHONIOENCODING"] = "utf-8"
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen(
        [python, "-m", "heurena_server",
         "--db", os.path.join(workdir, "db.sqlite"),
         "--problems-dir", problems_dir,
         "--host", "0.0.0.0", "--port", str(port),
         "--log-level", "info", *extra],
        cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    _wait_healthy(port, process, log_path)
    return process, log


def _require_free(port):
    """Distinguish "a server is running" from "TIME_WAIT sockets linger".

    SO_REUSEADDR is on, as any server has it: without it a port stays
    unusable for the whole TIME_WAIT period, and this probe starts servers
    repeatedly. With it, a real listener still fails the bind (the address is
    genuinely occupied) while leftover closed connections do not.
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise AssertionError(
                f"port {port} is already in use; stop whatever is on it first"
            ) from None


def _wait_healthy(port, process, log_path, timeout=60):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise AssertionError(
                f"server exited with {process.returncode}:\n" + _tail(log_path))
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/problems", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:                     # noqa: BLE001
            pass
        time.sleep(0.2)
    raise AssertionError("server never became healthy:\n" + _tail(log_path))


def _tail(path, lines=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return "(no log)"


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def fresh_invites(db_path, count, *, prefix="probe"):
    """Insert `count` new invite codes directly. Returns the codes.

    Direct SQL because the server has no admin endpoint by design (接口契约
    §0). The probe owns the database file, so this is the same access an
    organiser has.
    """
    sys.path.insert(0, SRC)
    from heurena_server.core import db  # noqa: E402

    codes = []
    conn = db.connect(db_path)
    with db.transaction(conn) as cur:
        for index in range(count):
            code = f"{prefix}-{os.urandom(6).hex()}"
            cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)",
                        (code, "2026-11-19T00:00:00Z"))
            codes.append(code)
    conn.close()
    return codes


def sql(db_path, statement, params=()):
    """Run one statement against a stopped server's database."""
    sys.path.insert(0, SRC)
    from heurena_server.core import db  # noqa: E402

    conn = db.connect(db_path)
    try:
        with db.transaction(conn) as cur:
            cur.execute(statement, params)
            return cur.fetchall()
    finally:
        conn.close()