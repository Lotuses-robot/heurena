"""Direction D: violations, voids, and unfreezing.

The rules (L22, L24, L25, L26):
  * a violation voids the game -- no rating moves
  * the violator's submission is frozen (that problem only)
  * the violator's own match stops, at once
  * the opponent's match is untouched, and the game does not count toward it
  * resubmitting unfreezes, and only for that problem

Driven with the fake sandbox: this is about the server's settlement, not about
whether a judge can detect an illegal move. That is verified separately
against the real judge.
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
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-d")
PORT = int(os.environ.get("PROBE_PORT", "8807"))
PASSED, FAILED = [], []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


TEMPLATE = open(os.path.join(fixtures.REPO, "problems", "gomoku", "template.py"),
                encoding="utf-8").read()
PROBLEMS = os.path.join(fixtures.REPO, "problems")


def main():
    import shutil
    import subprocess
    shutil.rmtree(WORKDIR, ignore_errors=True)
    os.makedirs(WORKDIR)
    token = subprocess.run(
        [sys.executable, os.path.join(HERE, "make_db.py"), WORKDIR, "--invites", "6"],
        capture_output=True, text=True, check=True).stdout.strip()
    db_path = os.path.join(WORKDIR, "db.sqlite")

    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    server, _ = fixtures.start_server(WORKDIR, port=PORT, problems_dir=PROBLEMS)
    try:
        invites = fixtures.fresh_invites(db_path, 3, prefix="d")
        people = {}
        for name, invite in zip(("cheat", "fair", "third"), invites):
            status, _, cookie, _ = client.register(name, invite)
            assert status == 201, status
            status, _, _, _ = client.submit(cookie, "gomoku", TEMPLATE)
            assert status == 200, status
            people[name] = cookie

        print("D1. the match owner violates")
        status, payload, _, _ = client.post_match(people["cheat"], "gomoku")
        check("match queued", status == 201, str(payload))

        pack = sandbox_mod.wait_until(
            lambda: client.work(token, timeout=6) or None,
            timeout=20, interval=0.5, label="the first game")
        status, pack, _, _ = pack
        check("a game was dispatched", status == 200, str(pack))

        status, payload, _, _ = client.result(token, pack["key"],
                                              outcome={"result": "a_violation",
                                                       "reason": "probe"})
        check("the violation was accepted", status == 200, f"{status} {payload}")

        status, view, _, _ = client.get_match(people["cheat"], "gomoku")
        check("the violator's match is gone from view",
              view["match"] is None, str(view))

        rows = fixtures.sql(
            db_path,
            "SELECT status, end_reason FROM matches WHERE user_id IN"
            " (SELECT id FROM users WHERE username='cheat')")
        check("the match is aborted",
              rows and rows[0][0] == "aborted", str(rows))
        check("with end_reason='violation'",
              rows and rows[0][1] == "violation", str(rows))

        rows = fixtures.sql(
            db_path,
            "SELECT s.frozen_at FROM submissions s JOIN users u ON u.id=s.user_id"
            " WHERE u.username='cheat' AND s.is_active=1")
        check("the violator's submission is frozen",
              rows and rows[0][0] is not None, str(rows))

        _, ladder, _, _ = client.ladder("gomoku", people["cheat"])
        check("nobody is on the ladder after a voided game",
              ladder["items"] == [], str(ladder["items"]))

        rows = fixtures.sql(
            db_path,
            "SELECT rating_a_before, rating_b_before FROM versus_records")
        check("no rating snapshot was written",
              rows and rows[0] == (None, None), str(rows))

        print("D2. the frozen player cannot match, but can resubmit")
        status, payload, _, _ = client.post_match(people["cheat"], "gomoku")
        check("matching while frozen is 409", status == 409, f"{status} {payload}")
        check("with submission_frozen",
              payload.get("error", {}).get("code") == "submission_frozen",
              str(payload))

        status, payload, _, _ = client.submit(people["cheat"], "gomoku",
                                              TEMPLATE + "\n# again\n")
        check("resubmitting is allowed", status == 200, f"{status} {payload}")
        check("and unfreezes", payload.get("frozen") is False, str(payload))

        status, payload, _, _ = client.post_match(people["cheat"], "gomoku")
        check("now matching works", status == 201, f"{status} {payload}")

        # Clean up that match so the gate is free for the next case.
        client.delete_match(people["cheat"], "gomoku")
        sandbox_mod.wait_until(
            lambda: client.get_match(people["cheat"], "gomoku")[1]["match"] is None,
            timeout=10, label="the queued match to clear")

        print("D3. the opponent's match survives, and the game does not count")
        # `fair` owns a match; `cheat` is drawn as the opponent and violates.
        # The fair match must still be running, with zero effective games.
        status, payload, _, _ = client.post_match(people["fair"], "gomoku")
        check("fair is queued", status == 201, str(payload))

        deadline = time.time() + 20
        while time.time() < deadline:
            _, view, _, _ = client.get_match(people["fair"], "gomoku")
            if view["match"] and view["match"]["status"] == "running":
                break
            time.sleep(0.3)
        check("fair is running", view["match"] and view["match"]["status"] == "running",
              str(view))

        # `cheat` now queues too; it will be drawn as player_b for fair's game.
        # Wait for a dispatch and answer it as b_violation.
        status, pack, _, _ = sandbox_mod.wait_until(
            lambda: client.work(token, timeout=6) or None,
            timeout=20, interval=0.5, label="fair's game")
        status, payload, _, _ = client.result(token, pack["key"],
                                              outcome={"result": "b_violation",
                                                       "reason": "probe"})
        check("the b_violation was accepted", status == 200, f"{status} {payload}")

        time.sleep(2.5)
        _, view, _, _ = client.get_match(people["fair"], "gomoku")
        check("the opponent's match is still running",
              view["match"] is not None and view["match"]["status"] == "running",
              str(view))
        check("and the voided game did not advance the count",
              view["match"] and view["match"]["gamesCompleted"] == 0, str(view))

        print("D4. the voided game still appears in the history")
        status, history, _, _ = client.games(people["fair"], "gomoku")
        check("200", status == 200, str(history))
        results = [row["result"] for row in history["items"]]
        check("seen from the fair player as void_opponent",
              "void_opponent" in results, str(results))
        check("with no delta",
              all(row["delta"] is None for row in history["items"]), str(history))

        status, cheat_history, _, _ = client.games(people["cheat"], "gomoku")
        results = [row["result"] for row in cheat_history["items"]]
        check("seen from the violator as void_self",
              "void_self" in results, str(results))

    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())