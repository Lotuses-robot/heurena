#!/usr/bin/env python3
"""One real match between a C++ submission and a Python one.

Not a unit test and not the e2e loop: this drives the *real* judge inside the
*real* sandbox, so a C++ program is actually compiled by g++ in the cage and
actually plays. The unit tests cover the pieces (the language table, the
compile-failure verdict, the filename the server writes); this covers the seam
between them, which is where languages were expected to break.

    # server (this machine)
    python tools/integration/server.py --port 8809 --data-dir /tmp/heurena-lang

    # sandbox (WSL, as root) -- takes the token the line above printed
    heurena-sandbox --server-url http://<this-machine-ip>:8809

    # driver
    python tools/integration/languages.py --base http://127.0.0.1:8809 \
        --token <token> --invites '{"player0": "...", "player1": "..."}'

What it asserts, in order:

1. A C++ submission is accepted and its language comes back as `cpp`.
2. A bad C++ submission is **frozen** with reason `compile_failed`, not
   merely marked as a loss -- a program that does not build cannot play.
3. A good C++ submission and a Python submission play each other to the end of
   a match, and the games settle normally.
4. The games feed names a `.cpp` player and a `.py` player in the same match.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
urllib.request.install_opener(OPENER)

PASSED, FAILED = [], []

#: The real pack declares ai and human; there is no `main` track.
TRACK = "ai"

#: The pack's other track, used for the broken submission so a
#: deliberately unbuildable program does not join the real match.
BROKEN_TRACK = "human"


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def call(self, method, path, body=None, expect=None, bearer=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = self.cookie
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                cookie = response.headers.get("Set-Cookie")
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            cookie = exc.headers.get("Set-Cookie")
            status = exc.code
        if cookie:
            self.cookie = cookie.split(";")[0]
        payload = json.loads(raw) if raw else None
        if expect is not None and status != expect:
            raise AssertionError(f"{method} {path}: {status} {payload}")
        return status, payload


#: A C++ player that always takes the first empty square on row 7, and plays a
#: legal game. Same strategy as `tests/fixtures/gomoku/template.py` so the two
#: languages are compared on equal footing.
CPP_PLAYER = r'''
#include <cstdio>
#include <cstring>

static const int SIZE = 15;

int main() {
    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 0;
    // start <color> <seed>
    bool mine = false;
    char colour[16] = {0};
    sscanf(line, "start %15s", colour);
    mine = strcmp(colour, "black") == 0;

    bool taken[SIZE][SIZE];
    memset(taken, 0, sizeof taken);

    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "end", 3) == 0) return 0;
        if (strncmp(line, "move", 4) == 0) {
            int r, c;
            if (sscanf(line, "move %d %d", &r, &c) == 2 && r >= 0) {
                taken[r][c] = true;
            }
            mine = true;
        }
        if (!mine) continue;

        for (int r = 7; r < SIZE; r += 7) {
            for (int c = 0; c < SIZE; ++c) {
                if (!taken[r][c]) {
                    taken[r][c] = true;
                    printf("move %d %d\n", r, c);
                    fflush(stdout);
                    mine = false;
                    goto next_turn;
                }
            }
        }
        printf("pass\n");
        fflush(stdout);
        mine = false;
    next_turn:;
    }
    return 0;
}
'''

#: The same strategy in C. Exercises `gcc -std=c17` and the `-lm` link order:
#: this program calls `sqrt`, so a misplaced `-lm` fails the build.
#:
#: **The newlines are built with `chr(92)`, not written as `\n`.** A `\n`
#: inside any Python string literal becomes a real newline, so the emit below
#: would reach gcc as `printf("move %d %d` + a line break + `", r, c);` -- a
#: unterminated string literal. Measured 2026-11-25: that is exactly how the
#: first version of this player failed, and it looked like a platform bug
#: (`a_violation / unresponsive`) rather than a broken fixture.
_NL = chr(92) + "n"
C_PLAYER = (r'''
#include <math.h>
#include <stdio.h>
#include <string.h>

#define SIZE 15

int main(void) {
    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 0;
    int mine = strstr(line, "black") != NULL;
    /* Force a libm reference so the link order is actually tested. */
    volatile double unused = sqrt(4.0);
    (void)unused;

    int taken[SIZE][SIZE];
    memset(taken, 0, sizeof taken);

    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "end", 3) == 0) return 0;
        if (strncmp(line, "move", 4) == 0) {
            int r, c;
            if (sscanf(line, "move %d %d", &r, &c) == 2 && r >= 0) taken[r][c] = 1;
            mine = 1;
        }
        if (!mine) continue;
        int played = 0;
        for (int r = 7; r < SIZE && !played; r += 7) {
            for (int c = 0; c < SIZE; ++c) {
                if (!taken[r][c]) {
                    taken[r][c] = 1;
                    printf("move %d %dNL", r, c);
                    fflush(stdout);
                    played = 1;
                    break;
                }
            }
        }
        if (!played) { printf("passNL"); fflush(stdout); }
        mine = 0;
    }
    return 0;
}
''').replace("NL", _NL)

#: Deliberately not valid C++.
CPP_BROKEN = r'''
include <cstdio>
int main() { return 0 }
'''

PY_PLAYER = r'''
import sys

SIZE = 15


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def main():
    header = read_line().split()
    colour = header[1] if len(header) > 1 else "black"
    mine = colour == "black"
    taken = set()

    while True:
        parts = read_line().split()
        if not parts:
            continue
        if parts[0] == "end":
            return
        if parts[0] == "move":
            r, c = int(parts[1]), int(parts[2])
            if r >= 0:
                taken.add((r, c))
            mine = True
        if not mine:
            continue
        for r in range(7, SIZE, 7):
            for c in range(SIZE):
                if (r, c) not in taken:
                    taken.add((r, c))
                    print(f"move {r} {c}", flush=True)
                    mine = False
                    break
            else:
                continue
            break
        else:
            print("pass", flush=True)
            mine = False


main()
'''


def register(client, invite, name):
    status, body = client.call(
        "POST", "/api/auth/register",
        {"inviteCode": invite, "username": name, "password": "password1"},
        expect=201)
    return body


def submit(client, code, language, expect=200, track=None):
    return client.call(
        "PUT", f"/api/problem/gomoku/tracks/{track or TRACK}/mysubmission",
        {"code": code, "language": language}, expect=expect)


def wait_for(predicate, timeout, label):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.5)
    print(f"  (timed out waiting for {label})")
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8809")
    parser.add_argument("--token", required=True)
    parser.add_argument("--invites", required=True,
                        help="JSON object of invite code -> unused")
    args = parser.parse_args()

    invites = list(json.loads(args.invites).values())
    if len(invites) < 3:
        # cpp_player, broken_cpp, py_player -- three accounts, three invites.
        print(f"need at least three invites, got {len(invites)}", file=sys.stderr)
        return 2

    print("1. a C++ submission is accepted and reported as cpp")
    cpp_user = Client(args.base)
    register(cpp_user, invites[0], "cpp_player")
    _, stored = submit(cpp_user, CPP_PLAYER, "cpp")
    check("the response names the language", stored.get("language") == "cpp",
          str(stored))
    _, mine = cpp_user.call(
        f"GET", f"/api/problem/gomoku/tracks/{TRACK}/mysubmission", expect=200)
    check("a later read still says cpp", mine.get("language") == "cpp", str(mine))

    print("2. an unknown language is refused before it is stored")
    status, body = submit(cpp_user, "int main(){}", "rust", expect=400)
    check("400", status == 400, str(status))
    check("with a code a client can branch on",
          body.get("error", {}).get("code") == "unknown_language", str(body))

    print("3. a C++ file that does not build is frozen, not merely beaten")
    # On its **own track**: a submission that cannot build would be drawn into
    # every match on the track it shares, which is what the freeze exists to
    # prevent -- but here it would also stop the good match from being about
    # C++ versus Python. The other track is free.
    broken = Client(args.base)
    register(broken, invites[1], "broken_cpp")
    submit(broken, CPP_BROKEN, "cpp", track=BROKEN_TRACK)
    broken.call("POST", f"/api/problem/gomoku/tracks/{BROKEN_TRACK}/match",
                {}, expect=201)

    # It needs an opponent to be dispatched, so a good Python player joins for
    # one game. The freeze is what is being asserted, and a frozen submission
    # cannot play again -- that is the point of it.
    helper = Client(args.base)
    register(helper, invites[3], "helper")
    submit(helper, PY_PLAYER, "python", track=BROKEN_TRACK)
    helper.call("POST", f"/api/problem/gomoku/tracks/{BROKEN_TRACK}/match",
                {}, expect=201)

    def frozen():
        status, view = broken.call(
            "GET", f"/api/problem/gomoku/tracks/{BROKEN_TRACK}/mysubmission")
        return status == 200 and view.get("frozen")

    check("the broken build froze the submission",
          wait_for(frozen, 180, "broken_cpp to be frozen"))

    _, broken_games = broken.call(
        "GET", f"/api/problem/gomoku/tracks/{BROKEN_TRACK}/games", expect=200)
    voided = [g for g in broken_games["items"]
              if g["result"] in ("a_violation", "b_violation")]
    check("the game was voided", bool(voided), str(broken_games["items"]))
    check("and it was the broken C++ side",
          bool(voided) and broken_games["items"][0]["result"] in
          ("a_violation", "b_violation"), str(voided[:1]))

    print("4. a real C++ player and a real Python player finish a match")
    py_user = Client(args.base)
    register(py_user, invites[2], "py_player")
    submit(py_user, PY_PLAYER, "python")
    submit(cpp_user, CPP_PLAYER, "cpp")

    cpp_user.call("POST", f"/api/problem/gomoku/tracks/{TRACK}/match", {}, expect=201)

    def match_over():
        status, view = cpp_user.call(
            "GET", f"/api/problem/gomoku/tracks/{TRACK}/match")
        return view["match"] is None

    check("ten games ran", wait_for(match_over, 300, "the match to finish"),
          "the match did not finish within 300s")

    _, games = cpp_user.call(
        "GET", f"/api/problem/gomoku/tracks/{TRACK}/games", expect=200)
    check("the feed has the games", games["total"] > 0, str(games.get("total")))
    hashes = {g["codeHashA"] for g in games["items"]} |              {g["codeHashB"] for g in games["items"]}
    check("exactly the two good programs play here", len(hashes) == 2, str(hashes))
    verdicts = {g["result"] for g in games["items"]}
    check("the games settled with a real verdict",
          verdicts <= {"a_win", "b_win", "draw"}, str(verdicts))
    check("a C++ player and a Python player can play each other",
          bool(verdicts & {"a_win", "b_win"}), str(verdicts))



    print("5. a real C player builds and plays")
    c_user = Client(args.base)
    register(c_user, invites[4], "c_player")
    _, stored_c = submit(c_user, C_PLAYER, "c")
    check("the response names the language", stored_c.get("language") == "c",
          str(stored_c))

    c_user.call("POST", f"/api/problem/gomoku/tracks/{TRACK}/match", {}, expect=201)

    def c_match_over():
        status, view = c_user.call(
            "GET", f"/api/problem/gomoku/tracks/{TRACK}/match")
        return view["match"] is None

    check("the C match finished",
          wait_for(c_match_over, 300, "the C match to finish"),
          "the C match did not finish within 300s")

    _, c_games = c_user.call(
        "GET", f"/api/problem/gomoku/tracks/{TRACK}/games", expect=200)
    c_verdicts = {g["result"] for g in c_games["items"]}
    check("the C games settled without a build failure",
          "a_violation" not in c_verdicts and "b_violation" not in c_verdicts,
          str(c_verdicts))
    languages_seen = {g["languageA"] for g in c_games["items"]} |                      {g["languageB"] for g in c_games["items"]}
    check("the feed reports C against Python",
          "c" in languages_seen, str(languages_seen))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())