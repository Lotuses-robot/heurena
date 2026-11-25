"""Play one real renju game through the real sandbox and the real judge.

Everything else in `probes/` uses a fake sandbox, because a fake is what you
want when the server is what you are testing. This one is the opposite: the
question is whether the *problem pack* works, so the whole chain has to be
real -- server, dispatch, sandbox, unisolate, the judge, and two player
processes.

It drives the two sides with different code, so the game does not end in a
draw and the outcome has something to say:

  * a player that takes the first empty square (the template), and
  * a player that builds a straight row, which ends the game one way or the
    other within a dozen moves.

    python tools/probes/probe_renju.py --base http://127.0.0.1:8808
"""

import argparse
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-renju")

TEMPLATE = open(os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku",
                             "template.py"), encoding="utf-8").read()

#: A player that fills row 7 from the left. It plays only legal moves, so the
#: game reaches a real verdict (five in a row, or a foul if black) rather than
#: a forfeit -- which is what makes it a useful smoke test of the whole pack.
ROW_PLAYER = '''\
import sys

SIZE = 15
ROW = 7


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def main():
    header = read_line().split()
    colour = header[1] if len(header) > 1 else "black"
    my_turn = colour == "black"
    occupied = set()          # columns of row ROW already taken

    while True:
        if not my_turn:
            parts = read_line().split()
            if not parts:
                continue
            if parts[0] == "move":
                r, c = int(parts[1]), int(parts[2])
                if r == ROW:
                    occupied.add(c)
            my_turn = True
            continue

        c = 0
        while c in occupied and c < SIZE:
            c += 1
        if c >= SIZE:
            print("pass", flush=True)
            my_turn = False
            continue
        occupied.add(c)
        print(f"move {ROW} {c}", flush=True)
        my_turn = False


main()
'''

PASSED, FAILED = [], []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8808")
    parser.add_argument("--data-dir", default=WORKDIR,
                        help="where the running server keeps its database")
    args = parser.parse_args()

    os.environ["PROBE_BASE"] = args.base
    workdir = os.path.abspath(args.data_dir)
    db_path = os.path.join(workdir, "db.sqlite")
    if not os.path.exists(db_path):
        raise SystemExit(
            f"no database at {db_path} -- start a server first:\n"
            f"  python tools/integration/server.py --port 8808 "
            f"--data-dir {workdir}")

    invites = fixtures.fresh_invites(db_path, 2, prefix="renju")
    tag = os.urandom(3).hex()

    players = {}
    for name, invite, code in (
        (f"row{tag}", invites[0], ROW_PLAYER),
        (f"tpl{tag}", invites[1], TEMPLATE),
    ):
        status, payload, cookie, _ = client.register(name, invite)
        if status != 201:
            raise SystemExit(f"register {name}: {status} {payload}")
        status, payload, _, _ = client.submit(cookie, "gomoku", code)
        if status != 200:
            raise SystemExit(f"submit {name}: {status} {payload}")
        players[name] = cookie

    first = next(iter(players))
    print(f"1. {first} starts a match")
    status, payload, _, _ = client.post_match(players[first], "gomoku")
    check("match created", status == 201, str(payload))

    # Ten games at a few seconds each, plus dispatch overhead.
    deadline = time.time() + 240
    finished = False
    while time.time() < deadline:
        _, view, _, _ = client.get_match(players[first], "gomoku")
        if view["match"] is None:
            finished = True
            break
        time.sleep(1.0)
    check("the match ended", finished, "still running after 180s")

    print("2. the outcome the real judge produced")
    _, history, _, _ = client.games(players[first], "gomoku")
    check("a game is recorded", history["total"] >= 1, str(history))
    if history["items"]:
        row = history["items"][0]
        # Neutral verdicts (L54/L59). The old relative words -- win/loss from
        # one reader's side, `void_self`, `void_opponent` -- are gone.
        check("it has a verdict", row["result"] in
              ("a_win", "b_win", "draw", "a_violation", "b_violation"),
              str(row))
        check("it moved the rating or was voided",
              row["ratingABefore"] is not None or row["result"].endswith("violation"),
              str(row))

    print("3. the judge's full record is stored")
    # The *settled* record, not the newest one: with several games played the
    # newest may still be in flight, and its outcome is legitimately NULL.
    rows = fixtures.sql(
        db_path,
        "SELECT v.outcome FROM versus_records v"
        " JOIN records r ON r.id = v.record_id"
        " WHERE r.state = 'finished' AND v.outcome IS NOT NULL"
        " ORDER BY v.record_id DESC LIMIT 1")
    check("an outcome is stored", bool(rows) and rows[0][0], str(rows))
    if rows and rows[0][0]:
        outcome = json.loads(rows[0][0])
        check("it names the winner", "winner" in outcome, str(outcome.keys()))
        check("it records every move", len(outcome.get("moves", [])) > 0,
              str(outcome.get("moves")))
        check("it records who had black", outcome.get("black") in ("a", "b"),
              str(outcome.get("black")))
        check("it records per-side timing", "timing" in outcome,
              str(sorted(outcome)))
        check("it records the final board",
              len(outcome.get("board", [])) == 15, "board missing or wrong size")
        check("the reason is one the pack defines",
              outcome.get("reason") in
              ("five_in_a_row", "board_full", "illegal_move")
              or str(outcome.get("reason", "")).startswith(("forfeit:", "foul:")),
              str(outcome.get("reason")))
        size = len(json.dumps(outcome, ensure_ascii=False).encode())
        check("it is well under the 1 MB platform cap", size < 256 * 1024,
              f"{size} bytes")

    print("4. the platform saw no violation")
    rows = fixtures.sql(db_path, "SELECT COUNT(*) FROM refusals")
    check("no sandbox refused the evaluation", rows[0][0] == 0, str(rows))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())