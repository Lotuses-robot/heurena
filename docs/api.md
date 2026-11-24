# Heurena HTTP API

Every endpoint the server exposes, in the order a client meets them. Each one
lists its method, path, who may call it, what it takes, what it returns, and
every error it can produce.

This file describes what the server **does**, taken from the running code and
verified against a live server. Where it disagrees with
`server-接口契约.md`, this one is current.

- [0. Conventions](#0-conventions)
- [1. Auth](#1-auth)
- [2. Problems](#2-problems)
- [3. Submissions](#3-submissions)
- [4. Matches](#4-matches)
- [5. Ladder and history](#5-ladder-and-history)
- [6. Sandbox](#6-sandbox)
- [7. Static files](#7-static-files)
- [8. Constants](#8-constants)

---

## 0. Conventions

### 0.1 Base

All paths are under `/api` except the static-file fallback. The server speaks
HTTP/1.1 and JSON. There is no versioning prefix: the frontend ships from the
same build as the server, so they change together.

### 0.2 Who may call what

| Marker | Meaning |
|---|---|
| **public** | No session needed. An anonymous caller gets the same answer. |
| **optional** | Works anonymously, but returns more when logged in. |
| **login** | Requires a session cookie. Anonymous → `401 unauthenticated`. |
| **sandbox** | Requires `Authorization: Bearer <token>`. A browser never has one. |

A cookie that is expired or unknown is treated exactly like no cookie: the
request is anonymous. Only endpoints marked **login** then fail.

### 0.3 Sessions

```
Set-Cookie: heurena_session=<43 chars>; HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000
```

- The token is opaque. The database stores only its SHA-256.
- Multiple browsers may be logged in at once; each has its own session.
- Logging out ends **that one session**, not the account.
- `Secure` is added when the server runs with `--secure-cookies`. Off by
  default so local http development works.
- Lifetime: 30 days, extended on every login. There is no "log out everywhere".

### 0.4 Writing: content type

`POST` and `PUT` must carry `Content-Type: application/json`, even when the
body is `{}`. Without it: `415 unsupported_media_type`. The one exception is
`POST /api/auth/logout`, which has no body.

`DELETE` does not need a content type.

### 0.5 Errors

Every error the application produces has this shape:

```json
{ "error": { "code": "some_code", "message": "人类可读的说明" } }
```

`code` is stable and meant for branching. `message` is for a person and may
change.

Three exceptions, all from the framework rather than the application:

- An unknown path with no frontend build returns FastAPI's `{"detail": "Not
  Found"}` with 404.
- A malformed JSON body returns `400` with `{"error": {"code":
  "bad_request", ...}}` — the application's own handler.
- A `500` from an unhandled exception returns FastAPI's default shape.

### 0.6 Time

Every timestamp is ISO-8601 UTC with second resolution, e.g.
`2026-11-19T12:08:06Z`. They sort lexicographically in time order, which is
what the database relies on.

### 0.7 Field names

JSON is `camelCase` (`sizeBytes`, `gamesCompleted`). The database is
`snake_case`. Conversion happens at the serialisation boundary.

### 0.8 Pagination

Only the games endpoint paginates. Query parameters are `page` (1-based) and `limit`.
Out-of-range values are `400`, not clamped.

---

## 1. Auth

### POST `/api/auth/register`

**public** · Creates an account. Requires an invite code.

**Body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `inviteCode` | string | yes | Must exist and be unused |
| `username` | string | yes | `^[A-Za-z][A-Za-z0-9_]{0,31}$` |
| `password` | string | yes | At least 8 characters |

**201**

```json
{ "user": { "id": 1, "username": "alice", "isAdmin": false } }
```

Sets the session cookie. The account is logged in on creation.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | `inviteCode`, `username` or `password` is not a string |
| 400 | `username_invalid` | Fails the pattern above |
| 400 | `password_too_short` | Shorter than the configured minimum (8) |
| 400 | `invite_invalid` | The code does not exist, or has been used |
| 400 | `username_taken` | Someone already has that name (case-insensitive) |
| 415 | `unsupported_media_type` | Missing `Content-Type: application/json` |

### POST `/api/auth/login`

**public** · Starts a new session. An existing session is not affected.

**Body**

| Field | Type | Required |
|---|---|---|
| `username` | string | yes |
| `password` | string | yes |

**200**

```json
{ "user": { "id": 1, "username": "alice", "isAdmin": false } }
```

Sets a **new** session cookie. Logging in twice from two browsers produces two
independent sessions.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `invalid_credentials` | Unknown user **or** wrong password |
| 415 | `unsupported_media_type` | Missing the JSON content type |

The two failure causes are deliberately indistinguishable: saying "no such
user" would reveal who has an account.

### POST `/api/auth/logout`

**public** · Ends the session this cookie names. Calling it twice is fine.

**Body**: none. Does **not** need a content type.

**204** with an empty body, and a `Set-Cookie` that clears the cookie
(`Max-Age=0`).

No errors. A missing or unknown cookie is still `204`.

### GET `/api/auth/me`

**optional** · Who the caller is.

**200**, logged in:

```json
{ "user": { "id": 1, "username": "alice", "isAdmin": false } }
```

**200**, anonymous or expired cookie:

```json
{ "user": null }
```

This is the intended way for a frontend to discover its login state. It never
answers `401`.

---

## 2. Problems

## 接口总览

| 接口 | 鉴权 | 说明 |
|---|---|---|
| **题目** |||
| `GET /api/problem` | — | 题目列表（含 `kind`、赛道） |
| `GET /api/problem/{id}` | — | 题面、赛道声明、状态（对所有人生成相同字节，L53） |
| `GET /api/problem/{id}/resources` | 登录 | 资源文件列表 |
| `GET /api/problem/{id}/resources/{name}` | 登录 | 资源文件原字节 |
| `GET /api/problem/{id}/view.js` | 登录 | 题包自己的渲染器（L57） |
| **赛道** |||
| `GET …/tracks/{track}/ladder` | — | 榜单：结束后是快照，否则实时 |
| `GET …/tracks/{track}/ladder/live` | — | 永远实时榜（L47） |
| `GET …/tracks/{track}/games` | 登录 | 对局流，最多 100/页（L52/L54） |
| `GET …/tracks/{track}/history?by=<name>` | 登录 | **某人**的完整时间线，不分页（L64） |
| `GET …/stats` | — | 整题/整赛道/某人的计数（L60） |
| `GET …/submission/{submissionId}` | — | **一份提交**：身份 + 完整战绩（L64）；裸 `/submission` 不存在 |
| **提交与匹配** |||
| `GET/PUT …/tracks/{track}/submission` | 登录 | 我的出战代码（GET 只给元数据 + `codeHash`，不给源码）|
| `GET/POST/DELETE …/tracks/{track}/match` | 登录 | 我的匹配 |
| **对局** |||
| `GET /api/problem/{id}/record/{recordId}` | 登录 | 一局详情（平台字段 + 题包 `data`） |
| **判题机** |||
| `GET /api/sandbox/work` | token | 长轮询取任务 |
| `POST /api/sandbox/result` | token | 交结果 |

**榜单行**：`rank` / `username` / `rating` / 全部历史的 `wins`·`losses`·`draws` / `current`（当前提交的 `submissionId`·`codeHash`·战绩）/ `forfeits`·`matchesPlayed`·`lastGameAt`·`lastSubmitAt`。**没有 `winRate` / `drawRate`**：后端只给计数，比例是前端按自己的分母算的（L64）。

**凡返回 submission 的地方都带 `codeHash`**（完整 sha256）：榜单 `current`、时间线的提交事件和对局事件、对局流（`codeHashA`/`codeHashB`）、单局详情。

### GET `/api/problem`

**public** · Every loaded problem, with its phase.

**200**

```json
{
  "items": [
    {
      "id": "gomoku",
      "kind": "versus",
      "title": "五子棋（连珠）",
      "status": "ongoing",
      "startsAt": "2026-11-19T00:00:00Z",
      "endsAt": "2027-06-01T00:00:00Z",
      "tracks": [
        { "id": "ai",    "name": "AI 赛道" },
        { "id": "human", "name": "人类赛道" }
      ]
    }
  ]
}
```

`status` is one of:

| Value | Meaning |
|---|---|
| `upcoming` | `startsAt` is in the future |
| `ongoing` | Started, and not every track has frozen yet |
| `ended` | Every track has a frozen ladder |

**`ended` wins over `upcoming`**: a problem whose `endsAt` precedes its
`startsAt` (a configuration error) reads as `ended` forever once its snapshots
land. It is decided by the existence of the tracks' rating snapshots, not by
comparing `endsAt` to now — so in the seconds between the end time passing and
the snapshots being taken, the problem still reads `ongoing`. That matches
which ladders are shown.

**`tracks` carries no status.** A track is a declaration — id, name, optional
rule text. Whether one track is still live is answered by that track's ladder
(`GET …/tracks/{track}/ladder`, whose `status` is three-valued for the track).
The problem's own `status` is the summary: every track frozen → `ended`,
otherwise `ongoing` or `upcoming` by `startsAt`. A mixed problem (AI track
frozen, human track still running) reads `ongoing`, because it is still open —
just not everywhere.

Sorted by `id`.

### GET `/api/problem/{id}`

**public** · The problem, and nothing about who is asking.

**200**

```json
{
  "id": "gomoku",
  "kind": "versus",
  "title": "五子棋（连珠）",
  "status": "ongoing",
  "startsAt": "2026-11-19T00:00:00Z",
  "endsAt": "2027-06-01T00:00:00Z",
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成。" }
  ],
  "statement": "# 五子棋（连珠）

15×15 棋盘……"
}
```

| Field | Notes |
|---|---|
| `kind` | The problem's type. Today the only value is `versus`. A client branches on this to decide which interface to render; it is written once from the pack, never changes. |
| `status` | The problem's summary: all tracks `ended` → `ended`; all `upcoming` → `upcoming`; otherwise `ongoing`. |
| `tracks` | Every declared track: `id`, `name`, and optional `rule` text. No status — see the ladder for that track. Ordered as the pack declared them. |
| `statement` | The raw Markdown of the pack's statement file. The frontend renders it. |

**The response is identical for every caller** (L53). Logged in, logged out,
same bytes. Nothing here depends on a session, which is why the endpoint takes
no `current_user` at all.

**What used to be here, and where it went.** An earlier version carried
`myTracks` (my submission and match, per track) and `myGames` (my last ten
games, in a relative shape). Both are gone: each is its own endpoint now, and
a client with a session fetches them separately.

| What I want | Where |
|---|---|
| My submission on a track | `GET /api/problem/{id}/tracks/{track}/submission` |
| My active match on a track | `GET /api/problem/{id}/tracks/{track}/match` |
| My recent games | `GET /api/problem/{id}/tracks/{track}/games?by=<my username>&limit=10` |
| Who is on the ladder | `GET /api/problem/{id}/tracks/{track}/ladder` |

The last one is not identical in shape to the old `myGames` — the feed names
both players and uses the platform's verdict, so a client showing "my recent
games" finds itself in `playerA` / `playerB`. That is the trade: one row shape
for everyone instead of a privileged one for the page.

**A track is one contest** (L48). The AI track and the human track of one
problem share a statement, a judge and a start/end time, and nothing else: a
separate submission, rating, pool, match and ladder.

**What a track's `rule` means is a promise, not a check.** A human track can
declare "written by a person, AI discussion allowed, AI generation not" — the
server does not analyse submissions and cannot tell. The rule text is shown
where players submit; keeping it is on the players. The server's part is only
to keep that track's ratings separate, so a broken promise cannot distort
anyone else's comparison.

**The code is not in this response.** Fetch it from
`GET /api/problem/{id}/tracks/{track}/submission` (login required).

### GET `/api/problem/{id}/resources`

**login** · The files the pack declares as resources: a template, a reference
implementation, a local test harness.

**200**

```json
{
  "files": [
    { "name": "renju.py", "sizeBytes": 9655 },
    { "name": "template.py", "sizeBytes": 2046 }
  ]
}
```

**Names and sizes only — no content.** Fetch a file with the endpoint below.
The split keeps this response small whatever the pack holds, and lets a client
list a file it never opens without paying for its bytes.

Only the names listed in the pack's `meta.json`. The judge and the statement
are **never** included, even though they live in the same directory.
A problem with no resources returns `{"files": []}`, not `404`.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 500 | `internal_error` | The pack's files became unreadable after startup |

### GET `/api/problem/{id}/resources/{name}`

**login** · One resource file, **as the file itself**.

**200** — the raw bytes, with a content type from the extension:

```
Content-Type: text/x-python; charset=utf-8
Content-Disposition: inline; filename="template.py"

#!/usr/bin/env python3
"""A minimal renju player…
```

Not a JSON envelope. A client showing a template in an editor, or offering a
download, has nothing to unwrap; and a resource that is not valid UTF-8
survives, which it would not inside a JSON string.

Content types by extension: `.py` → `text/x-python`, `.md` → `text/markdown`,
`.c` / `.cpp` / `.java` / `.rs` / `.js` → the obvious one, everything else →
`text/plain`. All carry `charset=utf-8`.

`name` must be one of the names from the list above. It is checked against the
pack's declared resources, not joined onto a path — so `judge.py`, which sits
in the same directory, cannot be reached through this endpoint, and a
traversal attempt is an ordinary `404`.

**Errors** — these are JSON again, with the standard envelope:

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `resource_not_found` | The name is not a declared resource, or the file vanished |
| 500 | `internal_error` | The pack's files became unreadable after startup |

---

## 3. Submissions

One active submission per person **per problem per track**. Submitting again
replaces it on that track: the old row is kept as history and marked inactive.
The AI track and the human track hold separate entries, and replacing one
leaves the other untouched (L48).

### GET `/api/problem/{id}/tracks/{track}/submission`

**login** · My code for this track, for editing.

**200**

```json
{
  "id": 1,
  "code": "#!/usr/bin/env python3\n…",
  "submittedAt": "2026-11-19T12:08:06Z",
  "sizeBytes": 2046,
  "frozen": false
}
```

This is the **only** endpoint that returns `code`.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 404 | `no_submission` | I have never submitted on this track |

### PUT `/api/problem/{id}/tracks/{track}/submission`

**login** · Submit or replace my code on this track.

**Body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `code` | string | yes | Non-empty, at most 256 KiB (262144 bytes) after UTF-8 encoding |

**200**

```json
{
  "id": 2,
  "submittedAt": "2026-11-19T12:10:00Z",
  "sizeBytes": 2048,
  "track": "ai",
  "frozen": false,
  "replacedId": 1
}
```

`replacedId` is the previous submission **on this track**, or `null` on a first
submission there.

A new submission is active immediately and **unfreezes that track**: a player
frozen by a violation is back in that track's pool as soon as they submit
again. Submitting on the AI track does not clear a freeze on the human track.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | `code` is not a string |
| 400 | `code_empty` | `code` is `""` |
| 400 | `code_too_large` | Over 256 KiB |
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 409 | `problem_not_started` | The problem is `upcoming` |
| 409 | `match_queued` | I have a queued match **on this track** — cancel it first |
| 409 | `match_in_progress` | I have a running match **on this track** — it must finish first |
| 415 | `unsupported_media_type` | Missing the JSON content type |

Changing code mid-match is refused because the code a game ran is decided when
that game is created; a later edit would make two games of the same match use
different programs. The check is per track: a running AI-track match does not
stop me from editing my human-track code.

---

## 4. Matches

A match is ten effective games against opponents drawn from the same problem
**and the same track's** pool. One person may have at most one match queued or
running **per track**, across all problems — so the AI-track and human-track
matches of one problem can run at the same time (L48).

### The lifecycle

```
POST /match  ──► queued ──► running ──► finished
                   │           │
                   │           ├──► aborted   (a violation by the owner)
                   └──► cancelled             (the owner cancelled)

POST /match creates it in `queued`.
A queued match starts as soon as its problem has a free slot and an opponent
exists — often in the same request.
```

The gate is **per problem per track**: `max_running_per_problem` (default 1).
Different problems, and different tracks of one problem, run at the same time;
a second match on the same track waits.

### GET `/api/problem/{id}/tracks/{track}/match`

**login** · My active match.

**200**, no active match:

```json
{ "match": null }
```

**200**, active:

```json
{
  "match": {
    "id": 1,
    "track": "ai",
    "status": "queued",
    "queuedAt": "2026-11-19T12:08:06Z",
    "startedAt": null,
    "gamesCompleted": 0,
    "gamesTarget": 10
  }
}
```

| Field | Notes |
|---|---|
| `status` | Only `queued` or `running`. A finished, aborted or cancelled match is not "active" and does not appear. |
| `gamesCompleted` | **Effective** games only. A voided game does not count (L26). |
| `gamesTarget` | Ten. |

The lookup is by **user and track**, not by problem. Because a person can have
only one active match per track anywhere, `GET
/api/problem/other/tracks/ai/match` returns the same match as
`GET /api/problem/gomoku/tracks/ai/match` if that is where the AI-track match
is. The response carries `track` but no `problemId` — a client that needs the
problem should remember which page it is on, or fetch `/games`.

### POST `/api/problem/{id}/tracks/{track}/match`

**login** · Start looking for a match.

**Body**: none, or `{}`.

**201**

```json
{
  "match": {
    "id": 1,
    "track": "ai",
    "status": "running",
    "queuedAt": "2026-11-19T12:08:06Z",
    "startedAt": "2026-11-19T12:08:06Z",
    "gamesCompleted": 0,
    "gamesTarget": 10
  }
}
```

**The status may already be `running`.** If an opponent is in the pool and the
gate is free, the match starts during this request. The response reports the
state **after** that decision, so a client never sees `queued` and then has to
poll to find out it already started.

A lone player may queue. The match holds no slot while queued and can be
cancelled at any time.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 409 | `no_submission` | I have no active submission **on this track** |
| 409 | `submission_frozen` | My active submission on this track is frozen — submit again |
| 404 | `track_not_found` | The problem does not declare this track |
| 409 | `problem_not_started` | The problem is `upcoming` |
| 409 | `match_already_active` | I already have a queued or running match on **this track**, on any problem |
| 415 | `unsupported_media_type` | Missing the JSON content type |

### DELETE `/api/problem/{id}/tracks/{track}/match`

**login** · Cancel a match that has not started.

**204**, empty body.

Cancelling does **not** withdraw the submission: the player stays in the pool
and can be drawn as an opponent by someone else.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `track_not_found` | The problem does not declare this track |
| 404 | `no_active_match` | Nothing queued or running on this track |
| 409 | `match_running` | It already started — a started match must finish |

---

## 5. Ladder and history

### GET `/api/problem/{id}/tracks/{track}/ladder`

**optional** · The ranking for one track.

**200**

```json
{
  "status": "ongoing",
  "items": [
    { "rank": 1, "username": "bob", "rating": 1620,
      "gamesPlayed": 47, "wins": 30, "losses": 15, "draws": 2,
      "forfeits": 0, "matchesPlayed": 6,
      "lastGameAt": "2026-11-22T07:19:35Z" },
    { "rank": 2, "username": "alice", "rating": 1544,
      "gamesPlayed": 10, "wins": 4, "losses": 6, "draws": 0,
      "forfeits": 1, "matchesPlayed": 2,
      "lastGameAt": "2026-11-21T18:02:11Z" }
  ],
  "me": { "rank": 2, "rating": 1544 }
}
```

| Field | Notes |
| --- | --- |
| `status` | The **track's** status: `upcoming` always returns an empty list; `ongoing` is the live table; `ended` is the frozen snapshot. |
| `gamesPlayed` | `wins + losses + draws`. **Effective** games on this track — a voided game is in none of the three (L24). |
| `wins` / `losses` / `draws` | Counted games. The side names in `a_win` / `b_win` are the game's sides, not "who started". |
| `forfeits` | Games **this player was blamed for**, not games they were in. The opponent's violation is not your forfeit. |
| `matchesPlayed` | Matches this player **started** on this track (queued them) and that are running, finished or aborted. A match drawn passively — someone else's, where this player was only the opponent — is not counted. Cancelled matches never started, so they are not either. |
| `lastGameAt` | When this player last finished a game on this track, or `null`. |
| `lastSubmitAt` | When this player's **active** submission was made, or `null`. On the frozen ladder this is the value at the freeze, so a submission made after the track ended (L14) does not change it. |
| `me` | `null` when anonymous, or when I am not on this track's ladder. |

**One ladder per track** (L48). The AI track and the human track keep separate
ratings, so a player's rank on one says nothing about their rank on the other,
and `gamesPlayed` counts only the games of this track.

**Who appears**: only people who have played at least one effective game on
**this track** and are not frozen right now. A rating of 1500 means "never
played", and showing that as a rank would fill the ladder with people who are
not playing.

**A frozen player is off the ladder** (L46), per track: a freeze on the human
track does not remove the same person from the AI ladder. Frozen means the
*active* submission **of this track** carries `frozen_at`; resubmitting creates
a fresh active row, which puts the player straight back. So the table flickers
as players are penalised and recover — accepted. Freezing someone who played
does not move anyone else's rating; their games were already scored.

**When `ended`**, the ratings come from this track's frozen snapshot, not from
the live table — the live table keeps moving after the problem is over. The
snapshot is taken when `endsAt` passes and is authoritative from then on. It
photographs the ladder **as it stood at that instant**: a player frozen at the
end is not in it, and freezing someone afterwards does not remove them from it.
Tracks freeze independently: one track can be `ended` while another on the same
problem is still `ongoing`.

**The snapshot freezes the whole record**, not just `rating` and the total:
every column above is copied at the moment of the freeze and never recounted.
The live numbers keep moving after an end (L14 allows play to continue), which
is exactly why the final table has to carry its own.

**Snapshots frozen before these columns existed report zeros and a `null`
`lastGameAt`.** Those numbers were never recorded, and recomputing them now
would give different — wrong — ones. A client showing an old snapshot can read
zero as "not recorded".

Not paginated. The pool is small by design.

**Errors**

| Status | `code` | When |
|---|---|---|
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |

---

### GET `/api/problem/{id}/tracks/{track}/ladder/live`

**optional** · The same ranking, always recomputed from the live table.

Same response shape, same `status`, same membership rules — the only
difference is where the rows come from: this track's `ratings` right now,
snapshot or not (L47). After a track ends this is "what the standings would be
if they were computed now".

The intended use is a page that shows both: `/ladder` is the result, this is
the pulse. Before an end the two answers are identical, so a client can call
either without branching.

**Errors**: same as `/ladder` — `404 problem_not_found`, `404 track_not_found`.

### GET `/api/problem/{id}/tracks/{track}/games`

**login** · One track's finished games, newest first.

**Query**

| Parameter | Default | Range |
|---|---|---|
| `page` | 1 | ≥ 1 |
| `limit` | 20 | 1–100 |
| `by` | (none) | A username; narrows the feed to one player's games |

**The track is in the path, not a query parameter** (L54). A game belongs to
one contest, so a feed does too; there is no request that mixes two tracks.
Reading both means two requests.

**Without `by` this is the whole track's feed**, not the caller's history.
`by=<username>` narrows it to the games that player was in, on either side.

**Login is required either way** (L52): the feed is not public, and an
anonymous visitor gets `401` whether or not `by` is set. An unknown username
is `404 user_not_found`, not an empty list — "nobody by that name" and "that
person has not played" are different answers.

**200**

```json
{
  "items": [
    {
      "recordId": 42,
      "track": "ai",
      "finishedAt": "2026-11-19T12:09:00Z",
      "playerA": "alice",
      "playerB": "bob",
      "result": "a_win",
      "ratingABefore": 1500,
      "ratingAAfter": 1516,
      "ratingBBefore": 1500,
      "ratingBAfter": 1484
    }
  ],
  "page": 1,
  "limit": 20,
  "total": 1
}
```

**Rows are neutral.** A feed has no owner, so nothing is "from my side": both
players are named, and `result` is the platform's own verdict. To show
"alice won", a client reads `playerA` and `result` — `a_win` means **alice**
won because alice is `playerA` here, not because of who is asking. The same
row means the same thing to every reader.

| Field | Notes |
|---|---|
| `playerA` / `playerB` | Usernames. The `a` / `b` labels are the game's sides, not "who started". |
| `result` | The verdict, verbatim: `a_win`, `b_win`, `draw`, `a_violation`, `b_violation`, or `null` for a failed evaluation. |
| `ratingABefore` / `ratingAAfter` | `playerA`'s rating before and after, or `null` when nothing moved (voided or failed). The delta is the subtraction. |
| `ratingBBefore` / `ratingBAfter` | The same for `playerB`. |

Every row carries `track`, and it always matches the path — the field is
there so a client rendering several tracks' lists can mix the rows without
losing which is which.

**This is the only game list.** The problem page used to carry a short,
relative-shaped copy of the caller's own games (`myGames`); it does not any
more (L53). A client that wants "my recent games" asks
`…/tracks/{track}/games?by=<my username>&limit=10` and reads the
neutral rows.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | `page < 1`, or `limit` outside 1–100 |
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 404 | `user_not_found` | `by` names a username nobody has |

### GET `/api/problem/{id}/stats`

**public** · Counts over finished games.

**Query**

| Parameter | Default | Notes |
|---|---|---|
| `track` | every track | One declared track id. Omitted sums the whole problem. |
| `by` | every player | A username. Narrows to the games that player was in, either side. |

**200**

```json
{
  "total": 2151,
  "games": 2143,
  "noVerdict": 8,
  "verdicts": {
    "a_win": 1090, "b_win": 1048, "draw": 10,
    "a_violation": 7, "b_violation": 4
  },
  "decided": 2138,
  "draws": 10,
  "voids": 11,
  "aWinRate": 0.5098,
  "reasons": [
    { "reason": "five_in_a_row", "count": 1781 },
    { "reason": "illegal_move", "count": 201 },
    { "reason": "reversed:foul", "count": 90 }
  ]
}
```

| Field | Notes |
|---|---|
| `verdicts` | **Always all five keys**, zero included — a chart should not have to know which exist. |
| `reasons` | A list, sorted by count. The values are **the pack's own vocabulary** (`five_in_a_row`, `reversed:foul`); the platform counts them and does not interpret them. |
| `tags` | Tag counts summed over every player in scope (L61/L64). Each tag is **one compound phrase** the judge wrote (`black_win`, `white_lose`, `white_no_contest`). **Every tag the pack declares in `meta.json`'s `statsTags` is present, zero included** — a client renders a fixed set of rows. A single player's tags come from `GET …/submission/{id}`. |
| `noVerdict` | Games whose evaluation failed before a judge answered. In `total`, in neither histogram. |
| `decided` | `a_win + b_win`. Draws and voids are excluded from `aWinRate`: neither says anything about either side's strength. |

**`verdict` and `reason` come from the platform's contract**, not from `data` — so the same request works on every versus problem, and the numbers are comparable across them.

**`tags` is the opposite**, and deliberately: the phrases are the pack's, the platform only counts them. Two packs will use different vocabularies. A tag is credited to the **player on the side whose list it came from** — `aTags` to `playerA`, `bTags` to `playerB` — so "how often was this player black" is `?by=<user>` plus filtering on the `black` tag.

**Cost.** Both histograms are indexed generated columns (`versus_records_verdict`, `versus_records_reason`); the query is flat in the number of games.

### GET `/api/problem/{id}/submission/{submissionId}`

**public** · One program: its identity, and everything it did.

Reached by id. There is no collection endpoint — a bare `/submission` is a
404 — because a submission is either named or found through a player's
history (L64).

**200**

```json
{
  "submissionId": 110,
  "username": "why",
  "track": "ai",
  "codeHash": "f48cc11d018dfdf8e83677074894c298c087f9723c125c1f3c1b5e057fae29f1",
  "sizeBytes": 32794,
  "submittedAt": "2026-11-24T10:26:34Z",
  "isActive": true,
  "frozen": false,

  "games": 20,
  "outcomes": { "win": 15, "loss": 5, "draw": 0,
                "violation": 0, "no_contest": 0 },
  "tags": { "black_win": 7, "black_lose": 2,
            "white_win": 8, "white_lose": 3 },
  "firstGameAt": "2026-11-24T10:28:18Z",
  "lastGameAt": "2026-11-24T10:31:31Z",
  "gamesOnRecord": 20
}
```

| Field | Notes |
|---|---|
| `outcomes` | The platform's five ways a game can end, **from this program's side**. `violation` means the game was voided against it. |
| `tags` | The pack's own vocabulary, with the five above removed — they are the same facts in different words, and repeating them would make a client render "win" twice. |
| `games` | `sum(outcomes)`. Accumulated at settlement. |
| `gamesOnRecord` | A `COUNT(*)` over `versus_records` for this submission. **Equal to `games` when the counts are healthy**; a gap means the accumulated counts and the games themselves disagree, which is worth being able to see. |
| `firstGameAt` / `lastGameAt` | `null` when the program has not played. |

**`code` — only for its author.** Everyone can read a program's record; the
source itself is added when the request comes from the player who wrote it.
Anonymous readers and other players do not get it. That is why this endpoint
does not require login: the public half works without a session, and the
author's half needs one.

```json
{ …, "code": "#!/usr/bin/env python3
…" }
```

**`GET …/tracks/{track}/mysubmission` still returns no code** — it identifies
the current program (`id` + `codeHash`) and that is all. To edit, a client
reads this endpoint with its own submission id.

**404 `submission_not_found`** — no such id, or it belongs to another problem.

### GET / PUT `/api/problem/{id}/tracks/{track}/mysubmission`

**login** · My fighting program on this track. GET identifies it; PUT
replaces it.

A player has exactly one active submission per (problem, track), so the
path needs no id -- "my submission" is unambiguous (L2).

**GET 200**

```json
{
  "id": 26,
  "codeHash": "0d751acf6cf4e3fd47b38b9fd446f333633a05420b7d69f7d3e9831c104dbc5c",
  "submittedAt": "2026-11-23T06:22:04Z",
  "sizeBytes": 2007,
  "frozen": false
}
```

**PUT** body `{"code": "…"}`, response:

```json
{
  "id": 27,
  "codeHash": "5694d08a2e53ffcae0c3103e5ad6f1b2…",
  "submittedAt": "2026-11-24T20:30:00Z",
  "sizeBytes": 2048,
  "track": "ai",
  "frozen": false,
  "replacedId": 26
}
```

**Neither returns `code`.** The hash identifies the program; to read the
source back, the author calls `GET …/submission/{id}` (L64). PUT echoes the
digest of what was stored, so a client can confirm the server holds what it
sent without a second request.

PUT is refused while a match is active (`409 match_active`, L19) and when the
code exceeds the byte limit.

### GET `/api/problem/{id}/record/{recordId}`

**login** · One finished game: the platform's identity block, plus whatever
the pack's judge bundled for a viewer.

The id is the `recordId` from the games list. **No track segment**: a record
id is globally unique and belongs to exactly one game, so the track is derived
rather than checked against a second source (L59). The response carries
`track` for a client that wants to know which contest it was.

A record that is not a **finished** game on this problem is
`404 game_not_found`.

**200**

```json
{
  "recordId": 649,
  "gameIndex": 3,
  "track": "ai",
  "finishedAt": "2026-11-23T10:41:02Z",
  "playerA": "JSchwarz",
  "playerB": "CoastChen",
  "result": "b_win",
  "ratingABefore": 1820,
  "ratingAAfter": 1814,
  "ratingBBefore": 1798,
  "ratingBAfter": 1804,

  "data": {
    "board": [["", "b", ""], ["", "w", ""], ["", "", ""]],
    "moves": [[7, 7], [9, 9]],
    "black": "b",
    "timing": { "a": { "moves": 19 }, "b": { "moves": 20 } },
    "endReason": "reversed:five"
  }
}
```

**`data` is whatever the pack says it is.** The field names above are this
pack's; another pack's `data` may look nothing like it. The platform does not
validate it, rename it, or know what `endReason` means.

The first block is the platform's, identical in shape to a games-list row.
**`data` is the pack's**, and the platform copies it verbatim — it does not
know what is in it (L57).

**Why the split.** The platform knows a game has two players, a verdict and a
rating change; it does not know that gomoku has a board or that the reverse
variant starts on 11×11. So the judge — the only component that knows what
the game *is* — bundles everything a viewer needs under `outcome.data`, and
the platform hands it over untouched. A pack that adds a field to `data` does
not need a platform change, and the platform cannot accidentally publish
something the judge meant to keep.

**What never reaches a client.** The judge's outcome also carries `seed`,
`players` (exit codes, signals, peak memory) and up to 2 KB of `stderrTail`
per side. Those stay in the database: the response copies `data`, not the
outcome.

**A game from a pack that predates `data`** (or a failed evaluation) has no
`data` key. The identity block is still there; there is simply nothing to
render.

### GET `/api/problem/{id}/view.js`

**login** · The pack's own renderer, as a JavaScript module.

The pack declares it in `meta.json` (`"view": "view.js"`), and this endpoint
serves that file. There is exactly one per pack, so the path is fixed and a
client never has to be told a filename.

`200` with `Content-Type: text/javascript; charset=utf-8`. Anonymous → `401`;
a pack without a view → `404 no_view`.

**How a client uses it.**

```js
const view = await import(`/api/problem/${id}/view.js`);
const game = await fetch(
  `/api/problem/${id}/tracks/${track}/games/${recordId}`
).then(r => r.json());

container.append(view.render(game.data, {
  replay: true,                                  // optional move slider
  players: { a: game.playerA, b: game.playerB }, // optional; data deals in sides
}));
```

`data` is self-contained — board, moves, which side was black — so the
renderer needs no platform field to draw. `players` exists because a game
records sides (`a` / `b`), not usernames, and only the platform's envelope
knows who they were.

**The platform never interprets the module.** It is not bundled or
type-checked; serving it is all the platform does. A pack with a broken view
renders nothing, which is the same trust the statements already have.

---

## 6. Sandbox

These are for `heurena-sandbox`, never for a browser. Authentication is
`Authorization: Bearer <device-token>`; the server stores only the token's
SHA-256.

### GET `/api/sandbox/work`

**sandbox** · Claim one evaluation. **Long poll.**

The request is held open until work appears or 30 seconds pass, so the sandbox
does not have to busy-loop. The server checks for work once a second while
holding.

**200** — an evaluation to run:

```json
{
  "evaluationId": "42",
  "key": "kZ8xN3qR7tY2wV5m",
  "files": {
    "judge.py": "…",
    "renju.py": "…",
    "statement.md": "…",
    "template.py": "…",
    "player_a.py": "…",
    "player_b.py": "…",
    "heurena.json": "{\"seed\": \"9f3c8a1b2d4e5f60718293a4b5c6d7e8\"}"
  },
  "entry": "judge.py",
  "killLimits": { "wallMs": 80000, "memMb": 1024 },
  "maxPlayers": 2
}
```

| Field | Notes |
|---|---|
| `evaluationId` | The record's id, as a string. A label; not a credential. |
| `key` | The identity of **this dispatch**. Goes back in `/result`. |
| `files` | Every pack file, plus one per player, plus `heurena.json`. |
| `entry` | Which file the sandbox runs. |
| `killLimits.wallMs` | The whole evaluation. `2 ×` the pack's `estimatedDurationMs`. |
| `killLimits.memMb` | The whole evaluation: judge plus all players share one cgroup. |
| `maxPlayers` | How many players may be alive at once. |

**The `Date` header on a 200 is the dispatch moment**, not the moment the
response was written. It is how the sandbox knows when its deadline started.
Exactly one `Date` header is sent; a second one would make clients read the
wrong value.

**204** — nothing to do. No body. The hold expired.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthorized` | Missing or unknown bearer token |

### POST `/api/sandbox/result`

**sandbox** · Report an evaluation's outcome.

**Body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `key` | string | yes | The key from `/work` |
| `ok` | boolean | yes | See below |
| `outcome` | object | when `ok: true` | The judge's answer. Must contain `result`, one of `a_win` / `b_win` / `draw` / `a_violation` / `b_violation`. At most 1 MiB. Stored verbatim. |
| `error` | object | when `ok: false` | `{ "kind": "...", "detail": "..." }` |

`ok: false` covers two unrelated situations:

| `error.kind` | Meaning | What the server does |
|---|---|---|
| `insufficient_memory` | The sandbox declined to start the task. Nothing ran. | Puts the record back in the pool and cools this machine down for 5 seconds. |
| anything else | The task ran and failed: `wall_killed`, `judge_crashed`, `mem_killed`, `no_outcome`, `bad_outcome`. | Settles the record as a failed evaluation. The match starts a replacement game. |

Treating the second as a refusal would re-dispatch it every five seconds
forever.

**200**

```json
{ "ok": true }
```

Also returned for a **duplicate**: the same key arriving twice is accepted and
ignored, not rejected. Answering 409 would make the sandbox log a rejection for
something that succeeded.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | Body is not a JSON object, or `key` is missing |
| 401 | `unauthorized` | Missing or unknown bearer token |
| 409 | `key_expired` | The key is unknown, was reclaimed after its deadline, or belongs to a dispatch that a restart invalidated |
| 500 | `internal_error` | No handler registered for the problem's kind, or the outcome failed validation |

**A `409` means "drop this result"**, not "retry". The evaluation has been
re-dispatched under a new key, and this answer is for a run nobody is waiting
for.

### GET `/api/sandbox/status`

**public** · Which sandboxes are connected.

A sandbox reaches out to the server and nothing reaches back, so "online" can
only mean "polled recently". A sandbox that is running but cannot reach the
server — wrong URL, network down, a rejected token — looks exactly like one
that is not running. That is the honest answer.

**200**

```json
{
  "items": [
    {
      "label": "wsl",
      "createdAt": "2026-11-19T00:00:00Z",
      "lastPollAt": "2026-11-21T15:56:11Z",
      "secondsSincePoll": 1,
      "online": true
    }
  ]
}
```

| Field | Notes |
|---|---|
| `label` | The name an operator gave this sandbox when whitelisting it |
| `lastPollAt` | `null` if it has never polled |
| `secondsSincePoll` | `null` when `lastPollAt` is |
| `online` | Polled within the last 60 seconds |

**The window is 60 seconds** on purpose. A sandbox holds each `/work` request
for up to 30 seconds, so a healthy one touches its row at least once per hold;
60 seconds covers that plus the retry gap. A longer window would call a dead
sandbox alive.

This is public because it reveals nothing sensitive — chosen labels and
timestamps — and because the person debugging "why is nothing being
evaluated?" may not have a login yet.

---

## 7. Static files

Only when the server is started with `--static-dir`:

- `GET /assets/*` serves the built frontend's assets.
- `GET /{path}` serves `index.html` for any non-`/api` path, so client-side
  routing works on a deep link.
- A path starting with `api/` under the catch-all is `404` with the standard
  error envelope.

Without `--static-dir`, an unknown path is FastAPI's default `404`
`{"detail": "Not Found"}`.

---

## 8. Constants

From `config.py`, all overridable by editing the file and restarting. There is
no command-line flag for most of them.

| Constant | Default | Effect |
|---|---|---|
| `max_running_per_problem` | 1 | How many matches may run per **problem per track**. Not global: different problems, and different tracks of one problem, run in parallel. |
| `key_grace_seconds` | 30 | How long a result may arrive after the evaluation's wall clock. |
| `tick_seconds` | 1.0 | How often the scheduler runs. It is a backstop, not the main path. |
| `long_poll_hold_seconds` | 30 | How long `/work` holds an empty poll. |
| `long_poll_retry_seconds` | 1.0 | How often the holding poll re-checks for work. |
| `session_ttl_days` | 30 | Session lifetime. |
| `code_max_bytes` | 262144 | Submission size limit. |
| `password_min_length` | 8 | Minimum password length. |
| `secure_cookies` | false | Set by `--secure-cookies`. |
| `SANDBOX_ONLINE_WINDOW_SECONDS` | 60 | How recently a sandbox must have polled to count as online. In `dispatch/api.py`, not `config.py`. |

### Derived from the problem pack

| Value | Formula | Where |
|---|---|---|
| `killLimits.wallMs` | `2 × meta.json:estimatedDurationMs` | `/work` |
| `killLimits.memMb` | `meta.json:totalMemoryMb`, unmodified | `/work` |
| `maxPlayers` | Written by the problem type when it creates the record | `/work` |
