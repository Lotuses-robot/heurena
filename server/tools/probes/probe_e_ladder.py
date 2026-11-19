"""Direction E: the ladder, live and frozen.

The suspicion under test: `store.ladder`'s live query decides membership from
`versus_records.player_a/b`, while `advance._freeze_ended_problems` decides it
from `matches.user_id IN (...)`. Those are different questions.

  * live   -- "did I play an effective game on this problem"
  * frozen -- "did I *start a match* on this problem and play an effective game
              in some match of mine"

A player who only ever appears as the *opponent* (their own match already
finished, or they never queued) has rows in versus_records but no qualifying
`matches` row -- so the freeze drops them. If that is real, it is a data loss
bug: L14 says the snapshot is authoritative after the end, and a player who
played the whole contest would vanish from the final standings.
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402
import sandbox as sandbox_mod  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-e")
PORT = int(os.environ.get("PROBE_PORT", "8806"))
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


def main():
    import shutil
    import subprocess
    shutil.rmtree(WORKDIR, ignore_errors=True)
    os.makedirs(WORKDIR)
    token = subprocess.run(
        [sys.executable, os.path.join(HERE, "make_db.py"), WORKDIR, "--invites", "4"],
        capture_output=True, text=True, check=True).stdout.strip()
    db_path = os.path.join(WORKDIR, "db.sqlite")

    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    server, _ = fixtures.start_server(
        WORKDIR, port=PORT, problems_dir=os.path.join(fixtures.REPO, "tests", "fixtures"))
    try:
        invites = fixtures.fresh_invites(db_path, 2, prefix="e")
        people = {}
        for name, invite in zip(("holder", "opponent"), invites):
            status, _, cookie, _ = client.register(name, invite)
            assert status == 201, status
            status, _, _, _ = client.submit(cookie, "gomoku", TEMPLATE)
            assert status == 200, status
            people[name] = cookie

        print("1. one match, both players play every game")
        # `holder` starts the match; the scheduler draws `opponent` each game.
        status, payload, _, _ = client.post_match(people["holder"], "gomoku")
        check("holder queued", status == 201, str(payload))

        played = []
        deadline = time.time() + 120
        while len(played) < 10 and time.time() < deadline:
            status, payload, _, _ = client.work(token, timeout=6)
            if status != 200:
                continue
            played.append(payload)
            client.result(token, payload["key"], outcome={"result": "a_win"})

        check("ten games ran", len(played) == 10, f"{len(played)}")

        sandbox_mod.wait_until(
            lambda: client.get_match(people["holder"], "gomoku")[1]["match"] is None,
            timeout=20, label="the match to finish")

        print("2. both are on the live ladder")
        status, live, _, _ = client.ladder("gomoku", people["holder"])
        names = [row["username"] for row in live["items"]]
        check("holder is ranked", "holder" in names, str(names))
        check("opponent is ranked", "opponent" in names, str(names))
        check("both played ten games",
              all(row.get("gamesPlayed") == 10 for row in live["items"]),
              str([(r["username"], r.get("gamesPlayed")) for r in live["items"]]))
        live_ratings = {row["username"]: row["rating"] for row in live["items"]}

        print("3. the problem ends")
        fixtures.sql(db_path,
                     "UPDATE problems SET ends_at=? WHERE id=?",
                     ("2026-11-19T00:00:01Z", "gomoku"))
        sandbox_mod.wait_until(
            lambda: client.call("GET", "/api/problems/gomoku")[1]["status"] == "ended",
            timeout=20, label="the snapshot")

        status, frozen, _, _ = client.ladder("gomoku", people["holder"])
        frozen_names = [row["username"] for row in frozen["items"]]
        check("status is ended", frozen["status"] == "ended", frozen["status"])
        check("holder survived the freeze", "holder" in frozen_names, str(frozen_names))
        check("opponent survived the freeze", "opponent" in frozen_names,
              f"only {frozen_names} -- the opponent was dropped by the snapshot")
        check("the ratings match the live ladder",
              {r["username"]: r["rating"] for r in frozen["items"]} == live_ratings,
              f"live {live_ratings} vs frozen "
              f"{ {r['username']: r['rating'] for r in frozen['items']} }")

        print("4. the snapshot is authoritative, live ratings do not leak")
        # Submit again: the problem is ended but L14 says it stays playable, so
        # a new rating row must not change the frozen ladder.
        status, _, _, _ = client.submit(people["holder"], "gomoku",
                                        TEMPLATE + "\n# changed\n")
        check("submitting after the end is allowed", status == 200, str(status))
        status, again, _, _ = client.ladder("gomoku", people["holder"])
        check("the ladder is unchanged",
              again["items"] == frozen["items"], "the frozen ladder moved")

    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())