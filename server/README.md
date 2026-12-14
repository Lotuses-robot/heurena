# heurena-server

The platform's control plane: accounts, problems, submissions, matchmaking,
dispatch, and rating. It runs on Linux or Windows, needs no root, and talks to
`heurena-sandbox` over HTTP.

It knows what a **match** is and what a **rating** is. It does not know what a
game is -- that lives in the problem pack's judge, and the platform only reads
one field of the judge's answer: who won or who broke the rules.

```
docs/            design: module split, data model, API, architecture
src/heurena_server/
  core/          accounts, problem packs, DB, clock, errors, pack checking
  dispatch/      `records` and the dispatch state machine, /work and /result
  versus/        everything only a two-player match needs
  engineering/   everything only a submit-and-score problem needs
  api/app.py     composition point
tests/           unit and contract tests
tools/           e2e loop, edge cases, integration helpers, probes
problems/        problem packs, kept out of this repository (see problems/README.md)
```

---

## Checking a problem pack

```sh
PYTHONPATH=src .venv/bin/python -m heurena_server --check-pack problems/*
```

Validates every pack without starting the server or touching a database: that
it loads, that its judge imports without running a game, that its wall-clock
and memory arithmetic hold, that its outcomes carry the four fields the
platform requires, and that its renderer reads keys the judge actually writes.
Exits non-zero on the first pack with an error.

`docs/出题教程.md` is the authoring guide.

---

## Running it

```sh
./install.sh                                  # uv: creates .venv, installs fastapi+uvicorn
PYTHONPATH=src .venv/bin/python -m heurena_server \
    --db /var/lib/heurena/heurena.db \
    --problems-dir ./problems \
    --port 8801
```

The database must **not** live on `/mnt` (9p makes SQLite locking unreliable);
the server refuses to start there.

`--secure-cookies` turns on the `Secure` flag on the login cookie. It is off by
default so local http development works -- forgetting it in production sends
the cookie in clear.

**One process, always.** The scheduler and the long-poll registry live in this
process; `--workers N` would run N schedulers and produce duplicate games. The
launch path hard-codes `workers=1`.

---

## Connecting a sandbox

The sandbox runs in a Linux container and reaches out; the server never
connects to it.

```sh
# on the sandbox machine
heurena-sandbox --show-token                 # copy this
```

```sql
-- on the server's database
INSERT INTO sandboxes (token_hash, label, created_at)
VALUES (<sha256-of-that-token>, 'sandbox-1', '2026-11-19T00:00:00Z');
```

Then `heurena-sandbox --server-url http://<server>:8801`.

---

## Tests

```sh
# unit and contract tests (no root, no network)
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests

# end-to-end: a real server, a fake sandbox, ten real games
./tools/run_e2e.sh

# integration by hand (separate terminals)
PYTHONPATH=src .venv/bin/python tools/integration/server.py --port 8081 --models-dir <data-dir>/models
./tools/integration/attach-sandbox.sh http://127.0.0.1:8081     # on the sandbox host
PYTHONPATH=src .venv/bin/python tools/integration/drive.py --base http://127.0.0.1:8081
```

The last three are how the platform is proven against a real judge: a real
server, a real sandbox, the judge spawning two real players.

---

## What it does not do

Manage the sandbox host · listen for the sandbox to connect in · know what "black" or
"white" mean · parse the judge's answer beyond `result` · have an admin
interface (edit the database) · serve a frontend (that is `web/`).

---

## Design documents

| Document | Answers |
|---|---|
| `docs/出题教程.md` | **how to write a problem**: decide the rules, write the judge, verify it |
| `docs/server-模块划分.md` | the packages, table ownership, the seams, dependency rules |
| `docs/server-数据模型.md` | every table, state machine, transaction boundary, invariants |
| `docs/api.md` | every endpoint, response shape, error code |
| `docs/server-架构设计.md` | process model, scheduler, long polling, startup |
