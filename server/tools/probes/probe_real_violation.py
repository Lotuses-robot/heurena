"""Direction D against the REAL sandbox and the REAL judge.

`probe_d_violations.py` proves the server settles a violation correctly when
it is *told* one. This proves the whole chain: a submitted player that plays
an illegal move, spawned by the real judge inside isolate, makes the judge
report a violation, and the server blames the player who actually did it.

Needs:
  * the server running on this machine, reachable from the sandbox host
  * heurena-sandbox running on a Linux host with isolate, pointed at that server
  * this probe's sandbox token whitelisted on the server

Run the server and the sandbox first, then:

    python tools/probes/probe_real_violation.py --base http://127.0.0.1:8808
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
import sandbox as sandbox_mod  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-real")
PORT = int(os.environ.get("PROBE_PORT", "8808"))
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
VIOLATOR = open(os.path.join(HERE, "violator.py"), encoding="utf-8").read()
PROBLEMS = os.path.join(fixtures.REPO, "tests", "fixtures")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=f"http://127.0.0.1:{PORT}")
    parser.add_argument("--invites", type=int, default=2,
                        help="how many invites to create for the two players")
    args = parser.parse_args()

    os.environ["PROBE_BASE"] = args.base
    db_path = os.path.join(WORKDIR, "db.sqlite")
    if not os.path.exists(db_path):
        raise SystemExit(
            f"no database at {db_path} -- start the server with "
            f"tools/integration/server.py --data-dir {WORKDIR} first")

    invites = fixtures.fresh_invites(db_path, 2, prefix="real")

    tag = os.urandom(3).hex()
    people = {}
    # (name, invite, code, is_violator). The last field is explicit rather
    # than inferred from `code is VIOLATOR`: two equal strings are not the same
    # object, so identity here would be a trap for whoever adds a third player.
    for name, invite, code, is_violator in (
        ("cheat" + tag, invites[0], VIOLATOR, True),
        ("fair" + tag, invites[1], TEMPLATE, False),
    ):
        status, payload, cookie, _ = client.register(name, invite)
        if status != 201:
            raise SystemExit(f"register {name}: {status} {payload}")
        status, payload, _, _ = client.submit(cookie, "gomoku", code)
        if status != 200:
            raise SystemExit(f"submit {name}: {status} {payload}")
        people[name] = (cookie, is_violator)

    cheat = next(name for name, (_, cheating) in people.items() if cheating)
    fair = next(name for name, (_, cheating) in people.items() if not cheating)

    print(f"1. {cheat} queues and a real judge runs a real game")
    # The fair player does not queue: the scheduler draws them as the opponent.
    status, payload, _, _ = client.post_match(people[cheat][0], "gomoku")
    check("match created", status == 201, str(payload))

    deadline = time.time() + 180           # a real judge takes a few seconds
    settled = False
    while time.time() < deadline:
        _, view, _, _ = client.get_match(people[cheat][0], "gomoku")
        if view["match"] is None:
            settled = True
            break
        time.sleep(1.0)
    check("the violator's match ended after the violation", settled,
          "the match is still running after 180s")

    print("2. the outcome the judge produced")
    _, history, _, _ = client.games(people[cheat][0], "gomoku")
    check("a game is in the history", history["total"] >= 1, str(history))
    if history["items"]:
        row = history["items"][0]
        # The feed is neutral (L54/L59): the same verdict for both readers.
        # `void_self` / `void_opponent` were relative-view words and no longer
        # exist anywhere in the server.
        check("the game is recorded as a violation",
              row["result"] in ("a_violation", "b_violation"), str(row))
        check("with no rating change", row["ratingABefore"] is None, str(row))

    _, fair_history, _, _ = client.games(people[fair][0], "gomoku")
    if fair_history["items"]:
        row = fair_history["items"][0]
        check("the fair player sees the same verdict",
              row["result"] in ("a_violation", "b_violation"), str(row))

    print("3. the database agrees")
    rows = fixtures.sql(
        db_path,
        "SELECT v.verdict, ua.username, ub.username"
        "  FROM versus_records v"
        "  JOIN users ua ON ua.id = v.player_a"
        "  JOIN users ub ON ub.id = v.player_b"
        " ORDER BY v.record_id DESC LIMIT 1")
    check("there is a versus record", bool(rows), str(rows))
    if rows:
        verdict, a_name, b_name = rows[0]
        blamed = a_name if verdict == "a_violation" else b_name
        check(f"the verdict blames the cheater ({cheat})", blamed == cheat,
              f"verdict={verdict} blamed={blamed} a={a_name} b={b_name}")

    rows = fixtures.sql(
        db_path,
        "SELECT s.frozen_at FROM submissions s JOIN users u ON u.id=s.user_id"
        " WHERE u.username=?", (cheat,))
    check("the cheater's submission is frozen",
          rows and rows[0][0] is not None, str(rows))
    rows = fixtures.sql(
        db_path,
        "SELECT s.frozen_at FROM submissions s JOIN users u ON u.id=s.user_id"
        " WHERE u.username=?", (fair,))
    check("the fair player's submission is not",
          rows and rows[0][0] is None, str(rows))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())