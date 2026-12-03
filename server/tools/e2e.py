#!/usr/bin/env python3
"""An end-to-end loop: two players register, submit, match, and play ten games.

This is not a unit test. It starts a real server, speaks the real HTTP API, and
runs a fake sandbox that claims work and answers with real judge outcomes. The
point is to exercise the seams the unit tests cannot: cookies, JSON shapes,
the long poll, and the scheduler ticking between steps.

    python tools/e2e.py

Exits non-zero on the first thing that does not hold. Nothing is mocked except
the sandbox itself, which is the one component that needs cgroups.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

HOST = "127.0.0.1"
PORT = 8791
BASE = f"http://{HOST}:{PORT}"

# The environment may carry http_proxy, which urllib honours even for
# 127.0.0.1. This is a loopback test; a proxy would only get in the way.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
urllib.request.install_opener(_OPENER)


class Client:
    """A browser: keeps its cookie, sends JSON on writes."""

    def __init__(self):
        self.cookie = None

    def call(self, method, path, body=None, expect=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = self.cookie

        request = urllib.request.Request(
            BASE + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status = response.status
                raw = response.read()
                set_cookie = response.headers.get("set-cookie")
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
            set_cookie = None

        if set_cookie:
            self.cookie = set_cookie.split(";")[0]

        parsed = json.loads(raw) if raw else None
        if expect is not None and status != expect:
            raise AssertionError(
                f"{method} {path}: expected {expect}, got {status}: {parsed}"
            )
        return status, parsed


class Sandbox:
    """A sandbox that claims work and answers it, without running anything."""

    def __init__(self, token, script):
        self.token = token
        self.script = list(script)   # outcomes to report, in order
        self.worked = []
        self.saw_date = False
        self.parsed_dates = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    #: Fields the platform requires on every outcome besides `result` (L60 /
    #: L61): a non-empty `reason`, and both tag arrays.
    #:
    #: This fake sandbox used to answer `{"result": "a_win"}` and that was a
    #: valid outcome when `result` was the whole contract. It is not any more:
    #: the server settles such an answer as a *failed evaluation*, the match
    #: counts three failures in a row and aborts, and the e2e failed with
    #: "ten games recorded, got 3" -- which is the platform behaving correctly
    #: against a client that is out of date.
    #:
    #: A real sandbox does not need to know this; its judge does. The fake one
    #: stands in for the judge's answer, so it fills the fields in.
    OUTCOME_DEFAULTS = {"reason": "e2e", "aTags": [], "bTags": []}

    def start(self):
        self.thread.start()

    def _loop(self):
        while not self.stop.is_set():
            pack = self._work()
            if pack is None:
                continue
            self.worked.append(pack)
            outcome = self.script.pop(0) if self.script else {"result": "draw"}
            self._result(pack["key"], outcome)

    def _work(self):
        request = urllib.request.Request(
            BASE + "/api/sandbox/work",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(request, timeout=40) as response:
            if response.status == 204:
                return None
            header = response.headers.get("Date")
            if header:
                self.saw_date = True
                try:
                    parsedate_to_datetime(header)
                    self.parsed_dates += 1
                except (TypeError, ValueError):
                    pass
            return json.loads(response.read())

    def _result(self, key, outcome):
        outcome = {**self.OUTCOME_DEFAULTS, **outcome}
        body = json.dumps(
            {"evaluationId": "x", "key": key, "ok": True, "outcome": outcome}
        ).encode()
        request = urllib.request.Request(
            BASE + "/api/sandbox/result",
            data=body,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status


def check(label, condition, detail=""):
    if not condition:
        print(f"  FAIL  {label} {detail}")
        raise SystemExit(1)
    print(f"  ok    {label}")


def main() -> int:
    print("end-to-end loop\n")

    admin = Client()

    print("1. register")
    status, alice = admin.call(
        "POST", "/api/auth/register",
        {"inviteCode": INVITE_ALICE, "username": "alice", "password": "alicepass"},
        expect=201,
    )
    check("alice registered", alice["user"]["username"] == "alice")

    bob_client = Client()
    status, bob = bob_client.call(
        "POST", "/api/auth/register",
        {"inviteCode": INVITE_BOB, "username": "bob", "password": "bobpass1"},
        expect=201,
    )
    check("bob registered", bob["user"]["username"] == "bob")

    print("2. reject a bad registration")
    other = Client()
    other.call(
        "POST", "/api/auth/register",
        {"inviteCode": INVITE_ALICE, "username": "carol", "password": "carolpass"},
        expect=400,
    )
    check("used invite rejected", True)

    print("3. problems are readable")
    _, problems = admin.call("GET", "/api/problem", expect=200)
    check("one problem listed", len(problems["items"]) == 1)
    _, problem = admin.call("GET", "/api/problem/gomoku", expect=200)
    check("statement present", "五子棋" in problem["statement"])
    # L48 moved "my data" off the problem page (接口契约 §二): each track's
    # submission and match have their own endpoints now. The page carries the
    # problem and nothing about the caller.
    check("the problem page carries no per-user data",
          "myTracks" not in problem and "myGames" not in problem, str(problem.keys()))

    print("4. submit code")
    code_a = open("tests/fixtures/gomoku/template.py", encoding="utf-8").read()
    _, sub = admin.call(
        "PUT", "/api/problem/gomoku/tracks/main/mysubmission", {"code": code_a}, expect=200
    )
    check("alice has a submission", sub["id"] > 0)
    check("the response carries a size", sub.get("sizeBytes", 0) > 0, str(sub.keys()))

    # The submission endpoint must not ship the source: it is only needed by
    # the editor, which fetches it from `/submission/{id}` for its own author.
    # The response is flat -- id, codeHash, sizeBytes, submittedAt, frozen.
    _, mine = admin.call(
        "GET", "/api/problem/gomoku/tracks/main/mysubmission", expect=200)
    check("the submission endpoint does not leak code",
          "code" not in mine, str(mine))
    check("but does show that I submitted", mine["id"] == sub["id"])
    _, sub_b = bob_client.call(
        "PUT", "/api/problem/gomoku/tracks/main/mysubmission", {"code": code_a}, expect=200
    )
    check("bob has a submission", sub_b["id"] > 0)

    print("5. matchmaking")
    _, match = admin.call("POST", "/api/problem/gomoku/tracks/main/match", {}, expect=201)
    # Bob has submitted, so the pool is non-empty and the match starts here
    # rather than waiting for a tick. The 201 reports the state *after* that
    # decision: answering "queued" and flipping to running a moment later
    # would be a lie the client cannot see.
    check("alice is running immediately", match["match"]["status"] == "running",
          str(match))

    print("6. a sandbox claims the first game")
    deadline = time.time() + 20
    while time.time() < deadline:
        _, view = admin.call("GET", "/api/problem/gomoku/tracks/main/match", expect=200)
        if view["match"] and view["match"]["status"] == "running":
            break
        time.sleep(0.5)
    check("alice is running", view["match"]["status"] == "running")

    print("7. play ten games via the fake sandbox")
    sandbox = Sandbox(SANDBOX_TOKEN, [{"result": "a_win"}] * 10)
    sandbox.start()

    deadline = time.time() + 60
    while time.time() < deadline:
        _, view = admin.call("GET", "/api/problem/gomoku/tracks/main/match", expect=200)
        if view["match"] is None:
            break
        time.sleep(0.5)
    sandbox.stop.set()
    check("the match finished", view["match"] is None)

    print("8. results are visible")
    _, games = admin.call("GET", "/api/problem/gomoku/tracks/main/games", expect=200)
    check("ten games recorded", games["total"] == 10, f"got {games['total']}")
    # The feed is neutral (L54/L59): `result` is the platform verdict, the
    # same string for both readers. `win` was the old relative spelling.
    results = {g["result"] for g in games["items"]}
    check("alice won them", "a_win" in results, str(results))
    deltas = sum((g["ratingAAfter"] or 0) - (g["ratingABefore"] or 0)
                 for g in games["items"])
    check("rating moved", deltas > 0, f"total delta {deltas}")

    _, bob_games = bob_client.call(
        "GET", "/api/problem/gomoku/tracks/main/games", expect=200)
    check("bob saw the same ten", bob_games["total"] == 10)
    bob_delta = sum((g["ratingBAfter"] or 0) - (g["ratingBBefore"] or 0)
                    for g in bob_games["items"])
    check("zero-sum across both players", deltas + bob_delta == 0,
          f"{deltas} + {bob_delta}")

    print("9. the sandbox saw a real Date header")
    # S80: the Date header is the dispatch moment, not "now". The e2e sandbox
    # captured it; a missing header would mean the sandbox falls back to its own
    # receive time and every wall_killed arrives late.
    check("a dispatch carried a Date header", sandbox.saw_date,
          "no dispatch had a Date header")
    check("it parsed as a date", sandbox.parsed_dates > 0)

    print("10. the ladder reflects the result")
    _, ladder = admin.call("GET", "/api/problem/gomoku/tracks/main/ladder", expect=200)
    names = [row["username"] for row in ladder["items"]]
    check("alice leads", names[0] == "alice", str(names))
    check("both on the ladder", set(names) == {"alice", "bob"}, str(names))
    check("my rank is mine", ladder["me"]["rank"] == 1)

    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    INVITE_ALICE = os.environ["E2E_INVITE_ALICE"]
    INVITE_BOB = os.environ["E2E_INVITE_BOB"]
    SANDBOX_TOKEN = os.environ["E2E_SANDBOX_TOKEN"]
    sys.exit(main())