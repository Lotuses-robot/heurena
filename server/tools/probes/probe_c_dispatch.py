"""Direction C: dispatch -- long polling, expiry, restart, two sandboxes.

Everything here is about the key's lifetime, which is the part no unit test
can see because it depends on the wall clock and on the process restarting.

  C1  an empty queue holds the poll, then answers 204
  C2  a dispatch wakes a waiting poll quickly
  C3  an answer with a stale key is 409
  C4  an unanswered dispatch is reclaimed and re-dispatched with a new key
  C5  two sandboxes never get the same record
  C6  a restart invalidates an in-flight key
  C7  a duplicate answer is 200 and changes nothing
"""

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402
import sandbox as sandbox_mod  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-c")
PORT = int(os.environ.get("PROBE_PORT", "8805"))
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


def two_players(db_path, prefix):
    """Two registered players with the template submitted. Returns cookies."""
    invites = fixtures.fresh_invites(db_path, 2, prefix=prefix)
    cookies = []
    for index, invite in enumerate(invites):
        status, payload, cookie, _ = client.register(f"{prefix}{index}", invite)
        assert status == 201, payload
        status, payload, _, _ = client.submit(cookie, "gomoku", TEMPLATE)
        assert status == 200, payload
        cookies.append(cookie)
    return cookies


def start_match(cookie):
    status, payload, _, _ = client.post_match(cookie, "gomoku")
    assert status == 201, payload
    return payload["match"]["id"]


def main():
    import subprocess
    os.makedirs(WORKDIR, exist_ok=True)
    __import__("shutil").rmtree(WORKDIR, ignore_errors=True)
    os.makedirs(WORKDIR)
    token = subprocess.run(
        [sys.executable, os.path.join(HERE, "make_db.py"), WORKDIR, "--invites", "4"],
        capture_output=True, text=True, check=True).stdout.strip()
    db_path = os.path.join(WORKDIR, "db.sqlite")

    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    server, _ = fixtures.start_server(
        WORKDIR, port=PORT, problems_dir=os.path.join(fixtures.REPO, "tests", "fixtures"))
    try:
        print("C1. an empty queue holds the poll")
        started = time.time()
        status, payload, _, headers = client.work(token, timeout=45)
        elapsed = time.time() - started
        check("204 after a hold", status == 204, f"{status} {payload}")
        check("the hold lasted about 30s", 27 <= elapsed <= 38, f"{elapsed:.1f}s")

        print("C2. a dispatch wakes a waiting poll")
        cookies = two_players(db_path, "p")
        waiting = {}

        def poll():
            waiting["start"] = time.time()
            waiting["result"] = client.work(token, timeout=45)

        thread = threading.Thread(target=poll)
        thread.start()
        # Make sure the poll is actually in the server before creating work.
        time.sleep(2.5)
        start_match(cookies[0])
        thread.join(timeout=30)
        status, payload, _, headers = waiting["result"]
        woke = time.time() - waiting["start"]
        check("200 with a dispatch", status == 200, f"{status} {payload}")
        check("it woke well inside the hold", woke < 10, f"{woke:.1f}s")
        check("the dispatch carries a Date", headers.get("Date") is not None)
        # email.utils, not time.mktime: mktime reads the string as LOCAL time,
        # and this machine is UTC+8, so it reported an 8-hour skew for a
        # correct header -- the same class of mistake the Date header itself
        # was fixed for.
        stamped = __import__("email.utils", fromlist=["x"]).parsedate_to_datetime(
            headers["Date"]).timestamp()
        check("the Date parses as now", abs(stamped - time.time()) < 120,
              headers.get("Date"))
        first = payload
        check("the payload names the evaluation", first["evaluationId"].isdigit(),
              first["evaluationId"])
        check("with files for both players",
              "player_a.py" in first["files"] and "player_b.py" in first["files"],
              str(sorted(first["files"])))
        check("plus the judge", "judge.py" in first["files"])
        check("and heurena.json", "heurena.json" in first["files"])
        check("heurena.json carries only a seed",
              set(__import__("json").loads(first["files"]["heurena.json"])) == {"seed"},
              first["files"]["heurena.json"])
        check("maxPlayers is 2", first["maxPlayers"] == 2, str(first.get("maxPlayers")))
        check("wallMs is twice the estimate",
              first["killLimits"]["wallMs"] == 120000,
              str(first["killLimits"]))
        check("memMb comes from the pack",
              first["killLimits"]["memMb"] == 512, str(first["killLimits"]))

        print("C3. a stale key is 409")
        status, payload, _, _ = client.result(token, "not-a-real-key",
                                              outcome={"result": "draw"})
        check("409", status == 409, f"{status} {payload}")

        print("C7. a duplicate answer is accepted and changes nothing")
        status, payload, _, _ = client.result(token, first["key"],
                                              outcome={"result": "a_win"})
        check("the first answer is 200", status == 200, f"{status} {payload}")
        status, payload, _, _ = client.result(token, first["key"],
                                              outcome={"result": "b_win"})
        check("the duplicate is 200, not 409", status == 200, f"{status} {payload}")

        # The rating must reflect the FIRST answer. Read it from the ladder.
        _, ladder, _, _ = client.ladder("gomoku", cookies[0])
        ratings = {row["username"]: row["rating"] for row in ladder["items"]}
        check("the first verdict stands (a won)",
              ratings.get("p0") == 1516, str(ratings))

        print("C4. an unanswered dispatch is reclaimed")
        # Claim the next game and never answer it. The sandbox's own key grace
        # plus the wall clock decide when the scheduler reclaims it.
        pack = None
        deadline = time.time() + 20
        while pack is None and time.time() < deadline:
            status, payload, _, _ = client.work(token, timeout=5)
            if status == 200:
                pack = payload
        check("there was another game to claim", pack is not None)

        if pack is not None:
            # The wall clock is 120 s. Waiting it out is too slow for a probe,
            # so the deadline is moved back directly: this is the organiser's
            # access L12 permits, and it isolates exactly the reclaim step.
            fixtures.sql(db_path,
                         "UPDATE records SET deadline_at=? WHERE key=?",
                         ("2026-11-19T00:00:00Z", pack["key"]))
            reclaimed = sandbox_mod.wait_until(
                lambda: client.work(token, timeout=5),
                timeout=15, interval=1.0, label="a re-dispatch")
            status, again, _, _ = reclaimed
            check("the record came back", status == 200, str(again))
            check("with a new key", again["key"] != pack["key"],
                  "the same key came back")
            check("for the same evaluation",
                  again["evaluationId"] == pack["evaluationId"],
                  f"{again['evaluationId']} vs {pack['evaluationId']}")
            check("and the same seed",
                  again["files"]["heurena.json"] == pack["files"]["heurena.json"],
                  "the seed changed on a re-dispatch")

            status, payload, _, _ = client.result(token, pack["key"],
                                                  outcome={"result": "draw"})
            check("the old key is now dead", status == 409, f"{status} {payload}")
            client.result(token, again["key"], outcome={"result": "draw"})

        print("C5. two sandboxes never get the same record")
        # A second whitelisted token, then a burst of polls from both.
        second = os.urandom(32).hex()
        fixtures.sql(db_path,
                     "INSERT INTO sandboxes (token_hash,label,created_at)"
                     " VALUES (?,?,?)",
                     (__import__("hashlib").sha256(second.encode()).hexdigest(),
                      "second", "2026-11-19T00:00:00Z"))

        # Eight more players, so both sandboxes have a steady supply. With
        # only two, the faster thread claimed everything before the other had
        # issued its first poll -- which says nothing about the claim being
        # atomic, and the check below is about exactly that.
        for cookie in cookies:
            client.delete_match(cookie, "gomoku")
        more = fixtures.fresh_invites(db_path, 8, prefix="c5")
        for index, invite in enumerate(more):
            status, _, cookie, _ = client.register(f"c5_{index}", invite)
            assert status == 201
            client.submit(cookie, "gomoku", TEMPLATE)
            client.post_match(cookie, "gomoku")

        got = {"a": [], "b": []}
        lock = threading.Lock()

        def race(name, bearer, rounds):
            for _ in range(rounds):
                status, payload, _, _ = client.work(bearer, timeout=8)
                if status == 200:
                    with lock:
                        got[name].append(payload["evaluationId"])
                    client.result(bearer, payload["key"],
                                  outcome={"result": "draw"})
                else:
                    time.sleep(0.2)

        t_a = threading.Thread(target=race, args=("a", token, 25))
        t_b = threading.Thread(target=race, args=("b", second, 25))
        t_a.start(); t_b.start()
        t_a.join(); t_b.join()

        all_evaluations = got["a"] + got["b"]
        check("both sandboxes got work",
              got["a"] and got["b"], str({k: len(v) for k, v in got.items()}))
        check("no evaluation was handed out twice",
              len(all_evaluations) == len(set(all_evaluations)),
              str(sorted(all_evaluations)))

    finally:
        fixtures.stop(server)

    print("\nC6. a restart invalidates an in-flight key")
    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    server, _ = fixtures.start_server(
        WORKDIR, port=PORT, problems_dir=os.path.join(fixtures.REPO, "tests", "fixtures"))
    try:
        cookies = two_players(db_path, "r")
        start_match(cookies[0])
        pack = None
        deadline = time.time() + 15
        while pack is None and time.time() < deadline:
            status, payload, _, _ = client.work(token, timeout=5)
            if status == 200:
                pack = payload
        check("a game was in flight", pack is not None)
    finally:
        fixtures.stop(server)

    # Restart. The old key must be dead, and the game must come back.
    server, _ = fixtures.start_server(
        WORKDIR, port=PORT, problems_dir=os.path.join(fixtures.REPO, "tests", "fixtures"))
    try:
        status, payload, _, _ = client.result(token, pack["key"],
                                              outcome={"result": "draw"})
        check("the pre-restart key is 409", status == 409,
              f"{status} {payload}")
        status, again, _, _ = client.work(token, timeout=10)
        check("the game is re-dispatched", status == 200, str(again))
        check("with a new key", again and again["key"] != pack["key"])
        check("for the same evaluation",
              again and again["evaluationId"] == pack["evaluationId"],
              f"{again.get('evaluationId')} vs {pack['evaluationId']}")
        client.result(token, again["key"], outcome={"result": "draw"})
    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())