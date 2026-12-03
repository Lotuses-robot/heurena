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


TEMPLATE = open(os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku", "template.py"),
                encoding="utf-8").read()
PROBLEMS = os.path.join(fixtures.REPO, "tests", "fixtures")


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
        # L64 changed the threshold: submitting puts you on the ladder with
        # 1500 and an empty record. What a voided game must not do is give
        # anyone a *result* -- no games played, no wins.
        #
        # The old assertion here was `ladder["items"] == []`, which was true
        # before L64 and is now wrong for the opposite reason: the whole point
        # of the change is that "submitted but never played" is on the ladder
        # and visible.
        check("the voided game left nobody with a record",
              all(row["gamesPlayed"] == 0 and row["wins"] == 0
                  for row in ladder["items"]), str(ladder["items"]))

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
        # With other players in the pool this starts at once rather than
        # queueing, so it has to be drained, not cancelled: a running match
        # cannot be cancelled (L18 -- "cannot back out mid-way").
        check("and starts immediately, because opponents exist",
              payload["match"]["status"] == "running", str(payload))
        status, pack, _, _ = sandbox_mod.wait_until(
            lambda: client.work(token, timeout=6) or None,
            timeout=20, interval=0.5, label="cheat's reinstated game")
        status, payload, _, _ = client.result(token, pack["key"],
                                              outcome={"result": "draw"})
        check("the reinstated match runs a game", status == 200,
              f"{status} {payload}")

        # Close that match so the gate is free for D3. Ten games would take
        # the rest of the probe to play, and this case is about the frozen
        # flag clearing, not about finishing a match. Organiser access is
        # what L12 permits, and it is what an operator would do.
        cheat_name = next(k for k in people if k.startswith("cheat"))
        fixtures.sql(
            db_path,
            "UPDATE matches SET status='finished', finished_at=?"
            " WHERE user_id IN (SELECT id FROM users WHERE username=?)"
            "   AND status='running'",
            ("2026-11-19T00:00:00Z", cheat_name))
        # No drain needed: the scheduler only starts another game for a match
        # that is still 'running', so closing this one stops the queue at
        # source. The settled game stays in the history, which D1 already
        # checked for the previous match.

        print("D3. the opponent's match survives, and the game does not count")
        # `fair` owns a match; `cheat` is drawn as the opponent and violates.
        # The fair match must still be running, with zero effective games.
        fair_name = next(k for k in people if k.startswith("fair"))

        # The gate is 1, so D2's match has to be closed before fair can start.
        # Its game is still in flight; settling it as a draw is what an
        # evaluation that comes back normally would do, and it leaves the
        # ratings alone.
        leftover = client.work_or_none(token, timeout=5)
        if leftover is not None:
            client.result(token, leftover["key"], outcome={"result": "draw"})
        fixtures.sql(
            db_path,
            "UPDATE matches SET status='finished', finished_at=?, end_reason='probe'"
            " WHERE status IN ('queued','running')",
            ("2026-11-19T00:00:00Z",))

        status, payload, _, _ = client.post_match(people["fair"], "gomoku")
        check("fair matches", status == 201, str(payload))

        deadline = time.time() + 20
        while time.time() < deadline:
            _, view, _, _ = client.get_match(people["fair"], "gomoku")
            if view["match"] and view["match"]["status"] == "running":
                break
            time.sleep(0.3)
        check("fair is running", view["match"] and view["match"]["status"] == "running",
              str(view))

        # The verdict names the *side*, so it must match the slot the cheater
        # landed in. Guessing one would blame the wrong player and abort the
        # very match this case is about -- which is what the first version of
        # this probe did. The side is read from the database, which is the
        # only place that knows it: the payload carries two opaque files.
        status, pack, _, _ = sandbox_mod.wait_until(
            lambda: client.work(token, timeout=6) or None,
            timeout=20, interval=0.5, label="fair's game")
        (record_id,) = fixtures.sql(
            db_path,
            "SELECT record_id FROM versus_records ORDER BY record_id DESC LIMIT 1")[0]
        (a_side,) = fixtures.sql(
            db_path,
            "SELECT player_a FROM versus_records WHERE record_id=?", (record_id,))[0]
        (a_name,) = fixtures.sql(
            db_path, "SELECT username FROM users WHERE id=?", (a_side,))[0]
        check("cheat was drawn into fair's match",
              a_name == fair_name, f"player_a is {a_name}, not {fair_name}")
        blamed_side = "b" if a_name == fair_name else "a"
        status, payload, _, _ = client.result(
            token, pack["key"],
            outcome={"result": f"{blamed_side}_violation", "reason": "probe"})
        check("the violation was accepted", status == 200, f"{status} {payload}")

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
        # The feed is **neutral** (L54/L59): `result` is the platform's
        # verdict, identical for both readers, not a relative win/loss.
        #
        # This used to assert `void_opponent` / `void_self` -- two values that
        # existed when the feed rendered one player's point of view. Those
        # words are gone from the server entirely; a probe still looking for
        # them fails against a correct server.
        results = [row["result"] for row in history["items"]]
        check("the violation appears in the feed",
              "a_violation" in results or "b_violation" in results, str(results))
        # Only the voided rows: the effective ones legitimately carry a
        # rating change, and this probe settles a few as draws to free the gate.
        voided = [row for row in history["items"]
                  if row["result"] in ("a_violation", "b_violation")]
        check("the voided games carry no rating change",
              voided and all(row["ratingABefore"] is None for row in voided),
              str(voided))

        status, cheat_history, _, _ = client.games(people["cheat"], "gomoku")
        cheat_results = [row["result"] for row in cheat_history["items"]]
        check("the violator sees the same verdict",
              "a_violation" in cheat_results or "b_violation" in cheat_results,
              str(cheat_results))

    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())