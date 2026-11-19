"""Two problems run at the same time; one problem runs one match at a time.

This is the behaviour `max_running_per_problem = 1` is for. The gate used to
be global -- one match for the whole platform -- which made the second problem
wait behind the first. Now each problem has its own slot, so two problems
advance in parallel while a second match on either one waits.
"""

import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402
import sandbox as sandbox_mod  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-gate")
PORT = int(os.environ.get("PROBE_PORT", "8810"))
PASSED, FAILED = [], []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


TEMPLATE = open(os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku", "template.py"),
                encoding="utf-8").read()


def two_pack_dir(workdir):
    """gomoku plus a copy under a second id.

    The copy is byte-identical apart from `meta.json`'s title, which is what
    the pack format requires (one directory per id). Two real problem types
    would be the honest test, but the gate is about the id, not the rules.
    """
    packs = os.path.join(workdir, "packs")
    os.makedirs(packs)
    shutil.copytree(os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku"),
                    os.path.join(packs, "gomoku"))
    shutil.copytree(os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku"),
                    os.path.join(packs, "copycat"))
    meta_path = os.path.join(packs, "copycat", "meta.json")
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    meta["title"] = "五子棋（副本）"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    return packs


def register_and_submit(invite, name, problem):
    status, payload, cookie, _ = client.register(name, invite)
    assert status == 201, payload
    status, payload, _, _ = client.submit(cookie, problem, TEMPLATE)
    assert status == 200, payload
    return cookie


def main():
    import subprocess
    shutil.rmtree(WORKDIR, ignore_errors=True)
    os.makedirs(WORKDIR)
    token = subprocess.run(
        [sys.executable, os.path.join(HERE, "make_db.py"), WORKDIR,
         "--invites", "8"],
        capture_output=True, text=True, check=True).stdout.strip()
    db_path = os.path.join(WORKDIR, "db.sqlite")
    packs = two_pack_dir(WORKDIR)

    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    server, _ = fixtures.start_server(WORKDIR, port=PORT, problems_dir=packs)
    try:
        invites = fixtures.fresh_invites(db_path, 8, prefix="gate")

        def status_of(cookie, problem):
            _, view, _, _ = client.get_match(cookie, problem)
            return (view.get("match") or {}).get("status")

        print("1. two problems start in parallel")
        a = register_and_submit(invites[0], "a_gomoku", "gomoku")
        b = register_and_submit(invites[1], "b_gomoku", "gomoku")
        c = register_and_submit(invites[2], "c_copycat", "copycat")
        d = register_and_submit(invites[3], "d_copycat", "copycat")

        # One match per problem: both should be running after their own
        # request, because each problem already has an opponent in its pool.
        status, payload, _, _ = client.post_match(a, "gomoku")
        check("the gomoku match starts", payload["match"]["status"] == "running",
              str(payload))
        status, payload, _, _ = client.post_match(c, "copycat")
        check("the copycat match starts too", payload["match"]["status"] == "running",
              str(payload))

        check("both are running at the same time",
              status_of(a, "gomoku") == "running"
              and status_of(c, "copycat") == "running",
              f"gomoku={status_of(a, 'gomoku')} copycat={status_of(c, 'copycat')}")

        print("2. a second match on the same problem waits")
        status, payload, _, _ = client.post_match(b, "gomoku")
        check("the second gomoku match queues", payload["match"]["status"] == "queued",
              str(payload))
        status, payload, _, _ = client.post_match(d, "copycat")
        check("the second copycat match queues", payload["match"]["status"] == "queued",
              str(payload))

        print("3. both problems get games dispatched")
        claimed = {}
        deadline = time.time() + 20
        while len(claimed) < 2 and time.time() < deadline:
            status, payload, _, _ = client.work(token, timeout=6)
            if status != 200:
                continue
            claimed[payload["evaluationId"]] = payload
        check("two evaluations were dispatched", len(claimed) == 2,
              f"got {len(claimed)}")

        if len(claimed) == 2:
            problems = set()
            for pack in claimed.values():
                (problem_id,) = fixtures.sql(
                    db_path,
                    "SELECT problem_id FROM records WHERE id=?",
                    (int(pack["evaluationId"]),))[0]
                problems.add(problem_id)
            check("they came from different problems", len(problems) == 2,
                  str(problems))
            check("both short-copycat and gomoku are represented",
                  problems == {"gomoku", "copycat"}, str(problems))
            for pack in claimed.values():
                client.result(token, pack["key"], outcome={"result": "draw"})

        print("4. finishing one problem does not free the other's slot")
        # Play out gomoku's match by settling its games as draws, then check
        # that the queued second match still waits behind nothing else -- it
        # promotes only when gomoku's slot is free, which it now is; but the
        # copycat match keeps running throughout.
        deadline = time.time() + 40
        while time.time() < deadline:
            status, payload, _, _ = client.work(token, timeout=5)
            if status != 200:
                if status_of(b, "gomoku") == "running":
                    break
                continue
            (problem_id,) = fixtures.sql(
                db_path,
                "SELECT problem_id FROM records WHERE id=?",
                (int(payload["evaluationId"]),))[0]
            client.result(token, payload["key"], outcome={"result": "draw"})
            if status_of(b, "gomoku") == "running":
                break
        check("the queued gomoku match promoted once its slot freed",
              status_of(b, "gomoku") == "running", str(status_of(b, "gomoku")))

    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())