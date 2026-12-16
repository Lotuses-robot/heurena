# Heurena HTTP API

Every endpoint the server exposes, in the order a client meets them. Each one
lists its method, path, who may call it, what it takes, what it returns, and
every error it can produce.

This file describes what the server **does**, taken from the running code and
verified against a live server. It is the single source of truth for the API
shape; the data model behind it is in `server-数据模型.md`.

- [0. Conventions](#0-conventions)
- [1. Auth](#1-auth)
- [2. Problems](#2-problems)
- [3. Submissions](#3-submissions)
- [4. Matches](#4-matches)
- [5. Ladder and history](#5-ladder-and-history)
- [6. Engineering problems](#6-engineering-problems)
- [7. Sandbox](#7-sandbox)
- [8. Static files](#8-static-files)
- [9. Constants](#9-constants)

> **2026-11-29 更新。** 加了第二题型「工程题」（`kind = "engineering"`）：
> 提交即评测，没有对手、没有 rating，分数是每例的整数和。
> 它的端点在 §6，和对战题共用的三个端点在 §3 写明了两条分支。
>
> **验证方式**：对真实服务器逐条打每个端点，比对本文写的状态码和字段。
> 改动这个文件之后请重跑一次。

## 给前端的三处必改

**① `ProblemSummary` 少一个字段。**

```ts
// web/src/api/types.ts —— 现在
export type ProblemSummary = { id; title; status; startsAt; endsAt };

// 应该是
export type ProblemSummary = {
  id: string; kind: 'versus' | 'engineering';
  title: string; status: ProblemStatus;
  startsAt: string; endsAt: string;
};
```

`GET /api/problem` 的响应里**一直有 `kind`**，只是前端类型没声明。
不按 `kind` 分支渲染，工程题页面会拿到对战题的提交表单。

**② `ProblemStatus` 三值变四值。**

```ts
export type ProblemStatus = 'upcoming' | 'ongoing' | 'ending' | 'ended';
```

`ending` = 截止时间到了、系统测试还在跑（工程题可能持续几小时）。
**先按 `ongoing` 的样式渲染它**，之后再补专用界面。

**③ 提交端点不返回源码。**

`GET …/mysubmission` 返回 `codeHash` 和元数据，**没有 `code`**。
编辑器要保留自己的一份副本。

## 其它容易踩的

- **`PUT …/mysubmission` 的状态码按题型不同**：versus `200`，engineering `201`。
- **三个端点两种语义**（`mysubmission` GET/PUT、`ladder` GET），服务端按 `kind` 分流，前端不要假设一种形状。
- **`…/ladder/final` 和 `…/ladder` 是两张榜**，同一组件渲染，但数字来自不同评测批次。
- **工程题的 `cases` 只在本人查看时出现**，且评测中是不完整、无序的。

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
| **提交（两种题型共用路径，按 `kind` 分流）** |||
| `GET/PUT …/tracks/{track}/mysubmission` | 登录 | 我的提交。**GET 不给源码**，只给 `codeHash` + 元数据 |
| `GET …/tracks/{track}/ladder` | — | 榜单：结束后是快照，否则实时 |
| **对战题** |||
| `GET …/tracks/{track}/ladder/live` | — | 永远实时榜（L47） |
| `GET …/tracks/{track}/games` | 登录 | 对局流，最多 100/页（L52/L54） |
| `GET …/tracks/{track}/history?by=<name>` | 登录 | **某人**的完整时间线，不分页（L64） |
| `GET …/stats` | — | 整题/整赛道/某人的计数（L60） |
| `GET …/submission/{submissionId}` | — | **一份提交**：身份 + 完整战绩（L64）；裸 `/submission` 不存在 |
| `GET/POST/DELETE …/tracks/{track}/match` | 登录 | 我的匹配 |
| `GET /api/problem/{id}/record/{recordId}` | 登录 | 一局详情（平台字段 + 题包 `data`） |
| **工程题** |||
| `GET …/tracks/{track}/submissions` | 登录 | 我的提交历史（全部，新的在前） |
| `GET …/tracks/{track}/submission/{sid}` | — | 单份详情；**源码、逐例明细、编译错误只有本人可见** |
| `GET …/tracks/{track}/ladder/final` | — | **final 榜**（系统测试后冻结） |
| `GET …/tracks/{track}/systemtest` | — | 系统测试进度 |
| **判题机** |||
| `GET /api/sandbox/work` | token | 长轮询取任务 |
| `POST /api/sandbox/ready` | token | 模型预取完成后重锚派发时刻 |
| `POST /api/sandbox/result` | token | 交结果 |
| `GET /api/sandbox/status` | token | 哪些判题机在线 |

**榜单行（对战题）**：`rank` / `username` / `rating` / 全部历史的 `wins`·`losses`·`draws` / `current`（当前提交的 `submissionId`·`codeHash`·战绩）/ `forfeits`·`matchesPlayed`·`lastGameAt`·`lastSubmitAt` / `gamesPlayed`。**没有 `winRate` / `drawRate`**：后端只给计数，比例是前端按自己的分母算的（L64）。

**榜单行（工程题）**：`rank` / `username` / `score` / `submissionId` / `submittedAt` / `language` / `codeHash` / `casesFailed`。没有 rating——分数本身就是全序。

**凡返回 submission 的地方都带 `codeHash`**（完整 sha256）：榜单 `current`、时间线的提交事件和对局事件、对局流（`codeHashA`/`codeHashB`）、单局详情。

### 题型怎么分流

同一个 URL 有两种语义，服务端按 `problems.kind` 决定：

| 路径 | `versus` | `engineering` |
|---|---|---|
| `GET …/mysubmission` | 我的出战代码 | 我最后一份提交 |
| `PUT …/mysubmission` | 替换，`200` | 追加，**`201`** |
| `GET …/ladder` | 实时/快照 | 实时榜 |

**前端拿 `GET /api/problem` 或 `GET /api/problem/{id}` 的 `kind` 决定渲染哪套界面。**
`PUT` 的状态码不同（200 vs 201），别写死。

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

`status` is one of **four** values:

| Value | Meaning |
|---|---|
| `upcoming` | `startsAt` is in the future |
| `ongoing` | Started, and not every track has ended |
| `ending` | `endsAt` has passed, and the track is winding down (an engineering problem's system test is running) |
| `ended` | Every track has ended |

**`ending` is new** (2026-11-29, with the engineering problem type). For a
versus problem it is a sub-second transient — the freeze is synchronous — so a
client will almost never see it. For an engineering problem it can last hours:
every submission's last non-CE run is re-evaluated after `endsAt`, and the
final board is not published until that finishes.

**A client that does not handle `ending` yet should render it like `ongoing`.**
That is what it means: the contest is over but its results are not final.

**`ended` is decided by the problem type, not by comparing `endsAt` to now.**
For versus it means every track's ladder has a frozen snapshot; for
engineering it means the system test has finished and the final board is
written. A problem therefore reads `ongoing` (or `ending`) for a moment after
`endsAt` passes, and that matches which ladders are shown.

**`tracks` carries no status.** A track is a declaration — id, name, optional
rule text. Whether one track is still live is answered by that track's ladder
(`GET …/tracks/{track}/ladder`, whose `status` has the same four values).
The problem's own `status` is the summary: every track ended → `ended`,
any track `ending` → `ending`, otherwise `ongoing` or `upcoming` by `startsAt`.
A mixed problem (AI track ended, human track still running) reads `ongoing`,
because it is still open — just not everywhere.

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

**This section covers the two endpoints both problem types share.** They are the
same URL; the server branches on `problems.kind`.

| | `versus` | `engineering` |
|---|---|---|
| `GET …/mysubmission` | my fighting code | my last submission |
| `PUT …/mysubmission` | replaces the previous one, **`200`** | appends, **`201`** |
| source returned? | **never** (L64) | **never** |
| several at once? | one active per track | many; all kept, only the last is ranked |

For versus: one active submission per person **per problem per track**.
Submitting again replaces it on that track — the old row stays as history and
is marked inactive. The AI and human tracks hold separate entries, and
replacing one leaves the other untouched (L48).

For engineering: every submission is kept and evaluated. The live ladder shows
each player's **last non-CE** submission (X16), not their best. A submission
whose run ended in `evaluation_failed` is skipped the same way a CE is, so
the previous valid submission remains ranked.

### GET `/api/problem/{id}/tracks/{track}/mysubmission`

**login** · My current submission on this track.

**200 (versus)**

```json
{
  "id": 209,
  "codeHash": "cc42155088fca5730758db72b2a5bca33112a941dfaa2d43098ec422ce4ea213",
  "submittedAt": "2026-11-29T02:15:59Z",
  "sizeBytes": 9,
  "language": "python",
  "frozen": false,
  "modelBytes": 0,
  "modelHash": null,
  "quotaUsedBytes": 0,
  "quotaTotalBytes": 536870912
}
```

**200 (engineering)**

```json
{
  "id": 42,
  "codeHash": "9f2c…",
  "submittedAt": "2026-11-28T12:00:00Z",
  "sizeBytes": 2048,
  "language": "cpp",
  "status": "done",
  "score": 1234567,
  "casesTotal": 150,
  "casesDone": 150,
  "casesFailed": 3,
  "systemTest": null,
  "systemTestScore": null,
  "isCurrent": true
}
```

**Neither returns `code`.** The server does not hand source back; a client that
wants to edit keeps its own copy. `codeHash` is what makes the id useful: two
submissions with the same hash are the same program.

| Field | versus | engineering |
|---|---|---|
| `id` | ✅ | ✅ |
| `codeHash` | ✅ | ✅ |
| `submittedAt` / `sizeBytes` / `language` | ✅ | ✅ |
| `frozen` | ✅ violated players are out of the pool until they resubmit | — |
| `modelBytes` / `modelHash` / `quotaUsedBytes` / `quotaTotalBytes` | ✅ `model.bin` support | — |
| `status` | — | `evaluating` / `done` / `compile_failed` / `evaluation_failed` |
| `score` | — | sum of finished cases; **partial while `evaluating`, and a partial sum is never on the ladder** |
| `casesTotal` / `casesDone` / `casesFailed` | — | progress; `evaluation_failed` cases add to neither counter |
| `systemTest` | — | `null` (not the last one) / `pending` / `running` / `done` |
| `systemTestScore` | — | non-null once `systemTest == "done"` |
| `isCurrent` | — | whether this is the submission the ladder ranks |

**Engineering's `score` is a partial sum while `evaluating`.** It is shown here
and nowhere else — the ladder excludes unfinished runs (contract §二).

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 404 | `no_submission` | I have never submitted on this track |

### PUT `/api/problem/{id}/tracks/{track}/mysubmission`

**login** · Submit code on this track.

**Body — JSON**

| Field | Type | Required | Notes |
|---|---|---|---|
| `code` | string | yes | Non-empty, at most 256 KiB (262144 bytes) after UTF-8 encoding |
| `language` | string | yes | One of `python` / `cpp` / `c` |
| `model` | — | engineering only | **Refused.** Engineering has no binary channel (X10) |

**Body — `multipart/form-data`** (versus only)

`code` / `language` / `model` (a file, optional). The only way to send a 64 MiB
model without base64.

**200 (versus)**

```json
{
  "id": 210,
  "codeHash": "…",
  "submittedAt": "2026-11-29T02:20:00Z",
  "sizeBytes": 2048,
  "language": "python",
  "track": "ai",
  "frozen": false,
  "replacedId": 209,
  "modelBytes": 0,
  "modelHash": null,
  "quotaUsedBytes": 0,
  "quotaTotalBytes": 536870912
}
```

`replacedId` is the previous submission **on this track**, or `null` on a first
submission there.

A new submission is active immediately and **unfreezes that track**: a player
frozen by a violation is back in that track's pool as soon as they submit
again. Submitting on the AI track does not clear a freeze on the human track.

**201 (engineering)**

Returns the same object as `GET …/mysubmission` (above), with
`status: "evaluating"`.

> **The status code differs by kind.** A client written for versus that hard-codes
> `200` will treat a successful engineering submit as an error. Check `kind`
> first, or accept both.

Engineering-specific rules:

- **`endsAt` 之后仍然可以提交。** Not refused. The submission updates the live
  ladder but is not eligible for the final board (X19). `systemTest` is
  `null` and `isCurrent` is still `true`.
- **One at a time.** A submit while my previous one is still `evaluating` is
  `409 evaluation_in_progress` (X21).
- **Identical code is refused** with `409 code_unchanged` — compared against my
  last submission, including a compile-failed one.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | `code` is not a string |
| 400 | `code_empty` | `code` is `""` |
| 400 | `code_too_large` | Over 256 KiB |
| 400 | `unknown_language` | `language` is not one of the supported three |
| 400 | `model_not_supported` | An engineering submission carried a `model` |
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 409 | `problem_not_started` | The problem is `upcoming` |
| 409 | `match_queued` | versus: I have a queued match **on this track** — cancel it first |
| 409 | `match_in_progress` | versus: I have a running match **on this track** — it must finish first |
| 409 | `evaluation_in_progress` | engineering: my previous submission is still being scored |
| 409 | `code_unchanged` | engineering: same `codeHash` as my last submission |
| 415 | `unsupported_media_type` | Missing the JSON content type |

Changing code mid-match is refused (versus) because the code a game ran is
decided when that game is created; a later edit would make two games of the
same match use different programs. The check is per track: a running AI-track
match does not stop me from editing my human-track code.

`409 evaluation_in_progress` carries the running submission's id and progress
in `extra`, so a client can show a progress bar without a second request:

```json
{
  "error": {
    "code": "evaluation_in_progress",
    "message": "上一份提交还在评测",
    "submissionId": 42,
    "casesDone": 12,
    "casesTotal": 150
  }
}
```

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

**public** · Counts over finished games. **Versus problems only.**

An engineering problem has no games, so this endpoint does not apply to it:
the id answers `404 no_stats`. Engineering tag counts are per submission and
live on `GET …/tracks/{track}/submission/{sid}` (§6); there is no problem-wide
engineering histogram.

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

**Errors** — `404 problem_not_found` (no such problem), `404 no_stats` (the
problem exists but is not a versus problem), `404 track_not_found` (`track`
names no declared track).

### GET `…/tracks/{track}/history?by=<name>`

**login** · One player's whole timeline on this track: every submission and
every game, merged into one list, newest first. **Not paginated** — the point
is to see the shape of a run, and paging it would hide the part that matters.

`by` is the **username**, not an id, and it is **required**: there is no
"everyone" view of a timeline (the games feed at `…/games` is that). Omitting
it is a `422` from the framework's parameter validation, not the application's
error envelope.

**200**

```json
{
  "items": [
    {
      "type": "submit",
      "at": "2026-11-29T02:15:59Z",
      "submissionId": 209,
      "codeHash": "cc4215…",
      "sizeBytes": 9,
      "language": "python"
    },
    {
      "type": "game",
      "at": "2026-11-29T02:10:00Z",
      "recordId": 4770,
      "result": "a_win",
      "opponent": "bob",
      "ratingBefore": 1500,
      "ratingAfter": 1516
    }
  ],
  "total": 2
}
```

| Field | On | Meaning |
|---|---|---|
| `type` | both | `submit` or `game` |
| `at` | both | When it happened — the sort key |
| `submissionId` / `codeHash` / `sizeBytes` / `language` | `submit` | Which program, and what it was |
| `recordId` / `result` / `opponent` / `ratingBefore` / `ratingAfter` | `game` | The game, from **this player's** point of view: `result` is `win` / `loss` / `draw` here, unlike the neutral feed |

**`result` is relative in a timeline and neutral in the feed.** The feed
(`…/games`) says `a_win` because it has no owner to decode against; a timeline
belongs to one player, so it says `win`. Two spellings for two readers is the
point (L54/L59).

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthenticated` | No session |
| 404 | `problem_not_found` | No such problem |
| 404 | `track_not_found` | The problem does not declare this track |
| 422 | — | `by` is missing (framework validation, a bare `{"detail": …}` body) |
| 404 | `user_not_found` | No such username — **only reachable when logged in**: the session is checked before the name |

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

## 6. Engineering problems

A problem with `kind: "engineering"`: no opponent, no rating. You submit code,
it is run against a fixed list of instances, and your score is the sum of the
per-instance scores. The ladder ranks by that sum.

**One instance is one evaluation.** A submission with 150 seeds becomes 150
`records`; the server keeps at most 4 in flight at a time (X26), so a client
sees `casesDone` climb steadily rather than jumping from 0 to 150.

**The first instance is a compile probe.** The server creates only seed 0
first. If it comes back as a compile failure, the rest are never created and
the submission is `compile_failed` (X25). That is why `casesDone` can be `1`
on a compile failure.

### GET `…/tracks/{track}/submissions` — my submission history

**login** · Every submission I have made on this track, newest first. **Not
paginated**: a player's own history is tens to hundreds of rows.

**200**

```json
{
  "items": [
    {
      "id": 43,
      "codeHash": "aa11…",
      "submittedAt": "2026-11-28T12:30:00Z",
      "language": "cpp",
      "status": "evaluating",
      "score": 400000,
      "casesDone": 12,
      "casesTotal": 150,
      "casesFailed": 0,
      "systemTest": null,
      "systemTestScore": null,
      "isCurrent": true
    },
    {
      "id": 42,
      "codeHash": "9f2c…",
      "submittedAt": "2026-11-28T12:00:00Z",
      "language": "cpp",
      "status": "done",
      "score": 1234567,
      "casesDone": 150,
      "casesTotal": 150,
      "casesFailed": 3,
      "systemTest": "pending",
      "systemTestScore": null,
      "isCurrent": false
    }
  ]
}
```

**Exactly one item has `isCurrent: true`** — the last non-CE (and
non-`evaluation_failed`) submission, which is the one the ladder ranks (X16).
`systemTest` is non-null only on that one.

Same fields as `GET …/mysubmission`; see §3 for the table.

**Errors** — `401`, `404 problem_not_found`, `404 track_not_found`.

### GET `…/tracks/{track}/submission/{sid}` — one submission in detail

**optional** · One submission. Anyone may read it — anonymous callers get the
public fields. **The source, the per-case results and the compiler error are
visible only to its author** (X24).

**200** — same object as above, plus:

```json
{
  "username": "alice",
  "compileError": null,
  "tags": {
    "contest": {"all_placed": 147, "no_valid_lap": 3},
    "system": {}
  }
}
```

| Caller | What comes back |
|---|---|
| Anonymous | Public fields and `tags`; `compileError` is `null`, no `code`, no `cases` |
| Logged in, not the author | Identical to anonymous |
| The author | Public fields and `tags`, the real `compileError`, plus `code` and `cases` |

**And, only when the caller is the author**, a `cases` block:

```json
{
  "cases": [
    {"index": 0,  "verdict": "ok",     "score": 12345},
    {"index": 1,  "verdict": "failed", "score": 0},
    {"index": 47, "verdict": "ok",     "score": 8000}
  ]
}
```

**The author also gets `code`**, the submitted source verbatim. It is returned
under the same check as `cases` and `compileError`; for every other viewer the
key is absent. No other engineering endpoint returns it — `mysubmission` and
the history carry only `codeHash` and `sizeBytes`.

| `verdict` | Meaning |
|---|---|
| `ok` | Ran; `score` is what the judge returned |
| `failed` | Ran but produced nothing usable (crash, timeout, bad output); `score` is always 0 |
| `evaluation_failed` | The platform or pack failed to evaluate this case; `score` is 0 but it is not counted as a player failure and is never retried |

A contest submission with an `evaluation_failed` case enters the terminal `status: "evaluation_failed"` state. It stays off the live ladder, and `current_submission` / the final-board selection skip it the same way they skip CE, so an earlier valid submission remains the one ranked. A system-test case marked `evaluation_failed` leaves that submission's batch incomplete: it never reaches `st_status: "done"` and is excluded from the final board.

**`cases` is not sorted and not complete while `evaluating`.** It is "the
results that have come back"; `index` is the only ordering to trust.

**Why only the author.** A per-case verdict is gradient information — "case 47
scored 0" tells you which class of input is broken. AHC publishes only the
total. The author needs it to tell a platform bug from their own.

**`compileError`** is non-null only when `status == "compile_failed"`, and is
the compiler's raw output truncated to 4 KiB. The key is present for every
caller and `null` for everyone but the author, for the same reason: a compiler
rejects by quoting the player's own source.

**`tags` is the pack's own vocabulary, counted — and it is public.** One block
per seed batch: `contest` is the instances the submission was scored on,
`system` the after-the-contest re-run. They are two different quantities and
**the platform never sums them**; neither should a client. A block is `{}` until
that batch produces words, unless the pack declares `statsTags`, in which case
every declared word is present in both blocks, zero included.

**The counts belong to the submission**, keyed by `(submission_id, phase, tag)`
— one record per program, so twenty submissions own twenty independent sets of
counts. There is no problem-wide or per-player engineering histogram:
`GET /api/problem/{id}/stats` (§5) is a versus resource and answers `404 no_stats`
for an engineering id.

One case credits each word it carried once, and **a word repeated inside one
case's list counts once per occurrence** — `["a", "a"]` adds two to `a`. The
platform does not deduplicate; versus behaves the same way. A `failed` case keeps
its words — it ran, and what it said about the instance is a fact. A
compile-failed probe credits nothing (the program never ran), a case whose
evaluation died with no answer credits nothing (there is no answer to read), and
a re-dispatched case is credited only on its first write, the same guard the
score uses. A `tags` value that is not a list of non-empty strings is dropped
whole and the case is scored anyway: `score` and `reason` are what a case is
scored on, and the verdict does not change either.

**Why this is public when `cases` is not.** A tag count is one aggregate over
the whole submission, the same kind of figure as the ladder's `casesFailed`.
"147 instances were fully placed" points at no instance; "case 47 scored 0"
points at one.

`tags` is on this endpoint only. `mysubmission`, the history list and the PUT
echo do not carry it — they are polled while a submission runs, and none of them
renders it.

**Errors** — `404 problem_not_found`, `404 track_not_found`,
`404 submission_not_found`. No `401`: an anonymous caller is answered, not
rejected.

### GET `…/tracks/{track}/ladder` — the live ladder

**public** · Same path as versus's ladder; the server branches on `kind`.

```json
{
  "status": "ongoing",
  "items": [
    {
      "rank": 1,
      "username": "alice",
      "score": 1234567,
      "submissionId": 42,
      "submittedAt": "2026-11-28T12:00:00Z",
      "language": "cpp",
      "codeHash": "9f2c…",
      "casesFailed": 3
    }
  ],
  "me": {"rank": 1, "score": 1234567}
}
```

- **One row per player**: their last **finished** (`status: "done"`)
  submission. A run still `evaluating` is not ranked — a partial sum is not a
  score (X49). `compile_failed` and `evaluation_failed` submissions are skipped.
- **A player whose every submission is CE is absent**, not zero: they never
  submitted anything that ran. A player whose latest valid submission was
  `evaluation_failed` keeps their earlier valid submission on the board.
- **Zero is a real score.** A submission that ran and answered every case
  wrongly is on the board with `score: 0` (X15). An evaluation failure is not a
  score at all and is not listed.
- **Ties share a rank** and the next rank skips: `1, 1, 3`.
- `status` has the same four values as a problem's phase (§2).
- `me` is `null` when anonymous or when I am not on the board.

**This is the contest ladder, not the final one.** See `…/ladder/final`.

**Errors** — `404 problem_not_found`, `404 track_not_found`.

### GET `…/tracks/{track}/ladder/final` — the final ladder

**public** · A separate endpoint because it is **a separate evaluation**: after
`endsAt`, every eligible submission is re-run against the pack's
`systemTest.seeds` batch, and the final board is built from *those* scores.
Different instances, different total, so it is not a re-skin of the live one.

```json
{"status": "absent", "items": []}
```

```json
{"status": "pending", "items": []}
```

```json
{
  "status": "done",
  "items": [
    {
      "rank": 1,
      "username": "alice",
      "score": 9876543,
      "submissionId": 42,
      "submittedAt": "2026-11-28T12:00:00Z",
      "language": "cpp",
      "codeHash": "9f2c…",
      "casesFailed": 0
    }
  ],
  "me": {"rank": 1, "score": 9876543}
}
```

| `status` | Meaning | Has `items`? |
|---|---|---|
| `absent` | the pack declares no `systemTest` block, so there is no re-run | empty |
| `pending` | not finished yet (before `endsAt`, or the system test is running) | empty |
| `done` | finished; the board is final | yes |

**`absent` means the live ladder is the final one.** A client should render
the live ladder and say so ("赛中成绩即最终成绩"), rather than showing an
empty page.

**When `done`, the row shape is identical to the live ladder** — the same
component renders both. Only the numbers come from a different batch.

**Who is on it.** Only submissions that were re-run: the last non-CE and
non-`evaluation_failed` submission of each player as of `endsAt` (the same
`submitted_at <= endsAt` cut the system test uses), with its system-test batch
complete. A submission accepted after `endsAt` is on the live ladder but not
here (X19). A batch that is still running, has a missing case, or has any
`evaluation_failed` case is not complete and does not appear — missing cases
are not zero.

**`rank` is frozen at publish time**, not recomputed per request.

**Errors** — `404 problem_not_found`, `404 track_not_found`.

### GET `…/tracks/{track}/systemtest` — progress

**public** · How the system test is going. Exists so a client can tell
"still running" from "finished, and nothing changed" without polling two
endpoints.

```json
{
  "status": "running",
  "cases": 3000,
  "submissions": {"total": 10, "done": 3, "running": 1},
  "startedAt": "2026-11-28T18:00:00Z",
  "finishedAt": null
}
```

| `status` | Meaning |
|---|---|
| `absent` | the pack declares no `systemTest` block |
| `scheduled` | `endsAt` has passed; waiting for the last submissions to finish being scored |
| `running` | re-running now |
| `done` | finished; `…/ladder/final` is available |

- `cases` is `systemTest.seeds.length` — the number of instances per
  submission, so a client does not have to read the pack.
- `submissions` counts this track's submissions only: `total` is every
  submission with a system-test batch, `done` finished batches, `running`
  pending or running ones. Counts are scoped to the `{track}` in the path.
- **No deadline.** The system test runs to natural completion and then freezes
  the final board. Unfinished submissions do not enter the final board — a
  missing case is not zero. A stalled problem stays `ending` until an operator
  repairs it; there is no `deadlineAt` field and no `rolled_back` status.
- `startedAt` / `finishedAt` are `null` until they exist.

**Errors** — `404 problem_not_found`, `404 track_not_found`.

---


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

## 7. Sandbox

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
  "judge": {
    "entry": "judge.py",
    "files": {
      "judge.py": "…",
      "renju.py": "…",
      "heurena.json": "{\"seed\": \"9f3c8a1b2d4e5f60718293a4b5c6d7e8\", \"budget\": {\"judgeWallMs\": 160000}}"
    }
  },
  "players": {
    "a": {"source": "…", "language": "python", "modelRef": null, "resources": ["renju.py"]},
    "b": {"source": "…", "language": "cpp", "modelRef": null, "resources": ["renju.py"]}
  },
  "models": [],
  "limits": {"cpuMs": 10000, "wallMs": 60000, "playerMemMb": 512, "procLimit": 8},
  "judgeMemMb": 64,
  "evaluationWallMs": 168000,
  "judgeWallMs": 160000,
  "maxPlayers": 2
}
```

For the full per-field semantics see the sandbox contract
(`heurena-sandbox/docs/协议设计.md`) §3.1.

| Field | Notes |
|---|---|
| `evaluationId` | The record's id, as a string. A label; not a credential. |
| `key` | The identity of **this dispatch**. Goes back in `/result` and `/ready`. |
| `judge.entry` | Which file the sandbox runs; must be one of `judge.files`. |
| `judge.files` | The pack's judge entry, its declared `resources`, and the platform-written `heurena.json` (`{"seed", "budget": {"judgeWallMs"}}`). Never any player's code. |
| `players.<side>` | `source`, `language` (`python`/`cpp`/`c`), `modelRef` (sha256 or null), `resources` (file names copied into the player's directory). |
| `models` | `[{hash, bytes}]` to prefetch; empty when there is no model. |
| `limits` | The pack's four player limits, verbatim: `cpuMs`, `wallMs`, `playerMemMb`, `procLimit`. |
| `judgeMemMb` | The judge's memory ceiling. |
| `evaluationWallMs` | The sandbox's hard wall clock for the evaluation — the pack's required `limits.evaluationMs` plus the platform's finishing tail (`max(2000, ceil(evaluationMs × 0.05))`). |
| `judgeWallMs` | The judge's wall clock — the pack's declared `limits.evaluationMs` itself (both kinds; no default). The judge reads it from `heurena.json` and sets its own deadline there. |
| `maxPlayers` | How many players may be alive at once (1 for engineering, 2 for versus). |

**The `Date` header on a 200 is the dispatch moment**, not the moment the
response was written. Exactly one `Date` header is sent; a second one would
make clients read the wrong value. The dispatch key's deadline is
`dispatch + 120s (delivery) + evaluationWallMs + 60s (upload)`, and `/ready`
re-anchors both the moment and that deadline when models have been fetched.

**204** — nothing to do. No body. The hold expired.

**Errors**

| Status | `code` | When |
|---|---|---|
| 401 | `unauthorized` | Missing or unknown bearer token |

### POST `/api/sandbox/ready`

**sandbox** · Re-anchor the dispatch moment after model prefetch.

Called only when the `/work` payload carried a non-empty `models` manifest.
The moment travels in the **body**, not the `Date` header.

**Body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `key` | string | yes | The key from `/work` |

**200**

```json
{ "ok": true, "startedAt": "2026-11-19T10:00:00Z" }
```

`startedAt` is the new dispatch moment; the sandbox uses it as the evaluation
clock's zero point. Every call re-anchors (there is no "already ready" state).

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | Body is not a JSON object, or `key` is missing |
| 401 | `unauthorized` | Missing or unknown bearer token |
| 409 | `key_expired` | The key is unknown, was reclaimed, or a restart invalidated it |

### POST `/api/sandbox/result`

**sandbox** · Report an evaluation's outcome.

**Body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `key` | string | yes | The key from `/work` |
| `ok` | boolean | yes | See below |
| `outcome` | object | when `ok: true` | The judge's answer. Versus needs `result` (`a_win`/`b_win`/`draw`/`a_violation`/`b_violation`), `reason`, `aTags`, `bTags`; engineering needs `score`, `reason`, `tags`. At most 1 MiB. Stored verbatim; the platform reads `result` (versus) and the two responsibility keys below. |
| `error` | object | when `ok: false` | `{ "kind": "...", "detail": "..." }` |

**Responsibility keys in an outcome.** The platform understands two optional
keys besides the kind's own fields (all other pack fields pass through and are
not interpreted): `compileFailed` (this submission failed to compile) and
`evaluationFailed` (the judge or pack failed to evaluate this case). A truthy
`evaluationFailed` makes the case an evaluation failure:

- engineering: the case is recorded as `evaluation_failed` (score 0, not summed,
  not retried); a contest submission enters the terminal `evaluation_failed`
  status, a system-test batch stays incomplete and is excluded from the final
  board.
- versus: the game has no verdict — `versus_records.outcome` stays NULL, no
  rating moves, no submission freezes. Such games count toward the
  three-consecutive-failure streak, so three in a row abort the match with
  `repeated_failure`.

`ok: false` covers two unrelated situations:

| `error.kind` | Meaning | What the server does |
|---|---|---|
| `insufficient_memory` | The sandbox declined to start the task. Nothing ran. | Puts the record back in the pool and cools this machine down for 5 seconds (`refusals`). |
| `wall_killed`, `mem_killed`, `judge_crashed`, `no_outcome`, `bad_outcome`, `internal_error`, `key_duplicate`, or any other kind | The task ran and failed, or the platform/pack could not evaluate it. | Settles the record as an evaluation failure: the record finishes and the problem type records it where its rules say (engineering: `evaluation_failed`; versus: no verdict). The match starts a replacement game; three in a row abort it. |

Treating any non-refusal as a refusal would re-dispatch it every five seconds
forever.

**200**

```json
{ "ok": true }
```

Also returned for a **duplicate**: the same key arriving twice is accepted and
ignored, not rejected. Answering 409 would make the sandbox log a rejection for
something that succeeded.

**200, unusable outcome**

```json
{ "ok": true, "accepted": false, "note": "outcome did not satisfy the platform contract; the game was settled as a failed evaluation" }
```

The outcome failed the platform's validation (for versus: missing `result`,
`reason`, `aTags`/`bTags` or malformed). It is settled as an evaluation failure
rather than retried; returning 5xx would make the sandbox retry the same bad
payload and eventually loop through reclaim.

**Errors**

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | Body is not a JSON object, or `key` is missing |
| 401 | `unauthorized` | Missing or unknown bearer token |
| 409 | `key_expired` | The key is unknown, was reclaimed after its deadline, or belongs to a dispatch that a restart invalidated |
| 500 | `internal_error` | No handler registered for the problem's kind |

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

## 8. Static files

Only when the server is started with `--static-dir`:

- `GET /assets/*` serves the built frontend's assets.
- `GET /{path}` serves `index.html` for any non-`/api` path, so client-side
  routing works on a deep link.
- A path starting with `api/` under the catch-all is `404` with the standard
  error envelope.

Without `--static-dir`, an unknown path is FastAPI's default `404`
`{"detail": "Not Found"}`.

---

## 9. Constants

From `config.py`, all overridable by editing the file and restarting. There is
no command-line flag for most of them.

| Constant | Default | Effect |
|---|---|---|
| `max_running_per_problem` | 1 | How many matches may run per **problem per track**. Not global: different problems, and different tracks of one problem, run in parallel. |
| `tick_seconds` | 1.0 | How often the scheduler runs. It is a backstop, not the main path. |
| `long_poll_hold_seconds` | 30 | How long `/work` holds an empty poll. |
| `long_poll_retry_seconds` | 1.0 | How often the holding poll re-checks for work. |
| `session_ttl_days` | 30 | Session lifetime. |
| `code_max_bytes` | 262144 | Submission size limit. |
| `password_min_length` | 8 | Minimum password length. |
| `secure_cookies` | false | Set by `--secure-cookies`. |
| `SANDBOX_ONLINE_WINDOW_SECONDS` | 60 | How recently a sandbox must have polled to count as online. In `dispatch/api.py`, not `config.py`. |

### Platform dispatch constants (`dispatch/api.py`)

| Constant | Value | Effect |
|---|---|---|
| `DELIVERY_WALL_MS` | 120000 | Delivery segment included in every dispatch key's lifetime: covers fetching the task and any model prefetch before `/ready`. |
| `UPLOAD_WALL_MS` | 60000 | Upload segment included in the key lifetime: covers the `/result` retry backoff and connection/read margin. |
| `TAIL_RATIO` / `TAIL_MIN_MS` | 0.05 / 2000 | The finishing tail added **outside** the declared `evaluationMs`: `evaluationWallMs = evaluationMs + max(TAIL_MIN_MS, ceil(evaluationMs × TAIL_RATIO))`. |

A dispatch key lives `DELIVERY_WALL_MS + evaluationWallMs + UPLOAD_WALL_MS`.

### Derived from the problem pack

| Value | Formula | Where |
|---|---|---|
| `evaluationWallMs` | `limits.evaluationMs + max(TAIL_MIN_MS, ceil(evaluationMs × TAIL_RATIO))` | `/work`, `/ready` |
| `judgeWallMs` | `limits.evaluationMs` (the declared value, unmodified); also written into `heurena.json` as `budget.judgeWallMs` | `/work` |
| `limits` | `meta.json:limits`'s four player fields, unmodified | `/work` |
| `judgeMemMb` | `meta.json:judgeMemMb`, default 64 | `/work` |
| `maxPlayers` | Written by the problem type when it creates the record | `/work` |
