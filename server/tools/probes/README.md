# probes

Real-machine tests, one per direction. They are not unit tests: each starts a
real server, speaks real HTTP, and stops it. What they find are the bugs that
only appear over a socket, across a process restart, or after a real wall
clock has moved — the ones `tests/` cannot see because it never opens a port.

```sh
python tools/probes/run.py              # all five, about 80 seconds
python tools/probes/run.py --only c e   # just dispatch and ladder
PROBE_PORT=8850 python tools/probes/run.py --only a
```

Nothing here needs root, a sandbox, or a network. Everything is a loopback
server on a throwaway database under the system temp directory.

## What each one covers

| | Direction | Finds |
|---|---|---|
| `a` | accounts, cookies, sessions | the cookie's flags, two browsers on one account, logout being per-session, every 400 carrying an error envelope |
| `b` | problem packs | a bad pack skipped without taking the server down, `resources` being exactly `meta.json`'s list, `endsAt` refused on change while `fingerprint` is not, the judge never leaking into a page |
| `c` | dispatch | the 30-second long poll actually holding, a new dispatch waking it early, an expired key being reclaimed with a *new* key and the *same* seed, two sandboxes never getting the same record, a restart invalidating in-flight keys |
| `d` | violations | a violation voiding the game, freezing only the violator, aborting only the violator's match, the opponent's match surviving with an unchanged count, resubmitting unfreezing |
| `e` | the ladder | ten games reaching `finished`, both players ranked live, the frozen snapshot containing both, the snapshot staying authoritative afterwards |

## What they found

Three real bugs and one measured fact. Each has a regression test in `tests/`
now; the probes stay because the tests cannot reach everything they can.

**The violation verdict was inverted** (found by `d`). `problems/gomoku/judge.py`
reported the *opponent* of the player who made an illegal move. Fixed; the test
is `tests/test_gomoku_judge.py`, which drives `play()` with fake handles — no
sandbox needed, because the judge's game loop is a pure function.

**The frozen ladder dropped opponent-only players** (found by `e`). The live
ladder counted membership from `versus_records.player_a/player_b`; the freeze
counted it from `matches.user_id`, which is the match *owner*. A player who
never queued but was drawn into someone else's match played every game and then
vanished from the final standings. Fixed in `versus/advance.py`; the test is
`test_an_opponent_only_player_is_frozen`.

**An early error response reset the connection** (found by `flaky.sh`, measured
by `reset_cause.py`). The `415` middleware returned before reading the request
body. uvicorn closes a connection whose receive buffer still holds unread bytes,
and closing with unread data sends RST rather than FIN, which discards the
response queued behind it. The client saw `ConnectionResetError` instead of the
`415`, at random:

```
an 8-byte body      11 / 200 resets
a 200 KB body      115 / 200 resets
no body              0 / 200
a 400 (body read)    0 / 200
```

The ratio tracks the body size, which is what identified the cause. The
regression test (`tests/test_early_response.py`) starts a real uvicorn and
uses a real socket, and was confirmed red on Linux with the fix removed.

## The two that need a sandbox

Run by hand, because they need `heurena-sandbox` running on a Linux host with
isolate.

`probe_real_violation.py` proves the whole chain with the real judge: a
submitted player that plays an illegal move, spawned by `judge.py` inside
isolate, makes the judge report a violation, and the server blames the player
who actually did it. This is the end-to-end check for the inverted-verdict bug.

```sh
# server (this machine)
PYTHONPATH=src .venv/bin/python tools/integration/server.py --port 8808 --data-dir /tmp/heurena-real

# sandbox host -- takes the token the line above printed
heurena-sandbox --server-url http://<this-machine-ip>:8808

# probe
PYTHONPATH=src .venv/bin/python tools/probes/probe_real_violation.py --base http://127.0.0.1:8808
```

`flaky_wsl.py` and `reset_cause.py` measure the RST behaviour on Linux
loopback, where it happens (the file names keep the WSL spelling for git
history). They start their own server, so they need nothing else:

```sh
# from the server directory
cd server
ROUNDS=400 .venv/bin/python tools/probes/reset_cause.py
```

`flaky.sh` runs `tools/run_e2e.sh` repeatedly and stops at the first reset — it
is the tool that surfaced the `415` bug in the first place, at one failure in
five runs.

## Conventions

Each probe is its own script and its own process, because each starts and stops
a server on its own port. `run.py` shells out for exactly that reason: a shared
connection would make one probe's failure hide another's result.

Ports default to 8801–8808 and are overridable with `PROBE_PORT`. A probe
refuses to start if its port is already in use — a stale server answering the
health check would make the probe test the wrong thing, which happened once and
wasted a run.
