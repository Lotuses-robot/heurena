# Server 接口契约

> 2026-11-19。Server 对浏览器暴露的全部 HTTP 端点，以及每个请求和响应的形状。
>
> **这份文档是前后端之间的契约。** 前端按它写，后端按它实现。
> 实现完成后，FastAPI 自动生成的 OpenAPI 是机械真相；本文是人的真相。
> 两者对不上时，以本文为准，然后修代码。
>
> 上游：`docs/决议台账.md`、`docs/server-数据模型.md`、
> `heurena-execution/对接报告.md` §七（判题机侧的两个端点）。

---

## 零、总则

### 0.0 公开与需要登录的边界

**未登录可以看**：

| 什么 | 端点 |
|---|---|
| 前端静态文件 | `/`、`/assets/*`（不是 `/api/*`） |
| 登录、注册 | `POST /api/auth/login`、`POST /api/auth/register` |
| 我是谁 | `GET /api/auth/me`（未登录回 `{"user": null}`） |
| 题目列表 | `GET /api/problem` |
| 题面 | `GET /api/problem/{id}` |
| 榜单 | `GET /api/problem/{id}/tracks/{track}/ladder`、`…/ladder/live` |

**未登录看不到**（401）：

| 什么 | 端点 |
|---|---|
| 资源包 | `GET /api/problem/{id}/resources` |
| 我的提交 | `GET` / `PUT /api/problem/{id}/tracks/{track}/submission` |
| 对局记录 | `GET /api/problem/{id}/tracks/{track}/games`（一条赛道的，或 `?by=<用户名>` 只看某人的） |
| 我的匹配 | `GET` / `POST` / `DELETE /api/problem/{id}/tracks/{track}/match` |

**为什么题面和榜单公开**：把链接发给社团结识的人时，他先能看看玩什么、谁在打。资源包不公开，因为它是给参与者用的（示范框架 + 交互测试）。

**榜单公开意味着用户名公开。** 未登录的人能看到所有参与者叫什么。20 人的小圈子里这没问题，但要知道这是「公开信息」，不是「登录后才知道」。

**对局记录要登录才能看**（L52）。`GET /api/problem/{id}/tracks/{track}/games` 返回**一条赛道的对局流**；带 `?by=<用户名>` 只保留那个人参与的。**未登录一律 401**，不管带不带 `by`。赛道在路径里而不是查询参数（L54）——一局属于一条赛道。题目页**不带任何对局数据**（L53）——要看自己的，就带 `by=<自己>&limit=10`。

**前端要能渲染两种状态**。题目页在未登录时也必须能显示：题面、榜单；提交框、匹配按钮、对局记录区域显示「登录后可用」。

### 0.0a SPA 路由兜底

任何不以 `/api/` 开头、也不匹配静态文件的路径，**返回 `index.html`**。

理由：用户在 `/problems/gomoku` 按刷新，浏览器会真的请求这个路径。不兜底就 404。

（`/api/*` 的未知路径仍然返回 JSON 格式的 404，不要返回 HTML。）

### 0.1 三个域

| 前缀 | 谁调 | 认证 |
|---|---|---|
| `/api/auth/*` | 浏览器 | 无（登录/注册本身） |
| `/api/problem/*` | 浏览器 | cookie |
| `/api/sandbox/*` | 判题机 | `Authorization: Bearer <token>` |

**两个域互不相通。** cookie 认证的请求碰不到 `/api/sandbox/*`；Bearer 认证的请求碰不到 `/api/*` 的其他部分。

### 0.2 统一错误格式

所有非 2xx 响应体：

```json
{
  "error": {
    "code": "match_already_active",
    "message": "你有一个进行中的匹配"
  }
}
```

- **`code` 是给代码分支用的**，稳定、不会变。
- **`message` 是给人看的**，可以改，前端**不要解析它**。
- 前端按 `code` 决定显示什么文案。

### 0.3 时间

所有时间字段是 **ISO-8601 UTC 字符串**：

```
"2026-11-19T08:30:00Z"
```

前端用 `new Date(s)` 解析，按浏览器本地时区显示。数据库里存的也是这个格式，接口原样返回（见数据模型 §二）。

### 0.4 分页

页码分页：

```
GET /api/problem/{id}/tracks/{track}/games?page=2&limit=20
```

响应：

```json
{
  "items": [ ... ],
  "page": 2,
  "limit": 20,
  "total": 137
}
```

- `page` 从 1 开始。
- `limit` 默认 20，上限 100。
- 排序固定为**最新的在前**。
- **新记录会插到最前面**，所以翻页时可能看到上一页出现过的条目。这是页码分页的固有行为；因为 L17a 规定不自动刷新，用户看到的本就是某一刻的快照，影响很小。

### 0.5 认证与 401

**哪些端点公开、哪些要登录**，见 §0.0。

需要登录的端点在未登录或 cookie 过期时：

```
HTTP/1.1 401 Unauthorized
{"error": {"code": "unauthenticated", "message": "请先登录"}}
```

**`GET /api/auth/me` 是例外**：未登录时返回 `200` + `{"user": null}`，不报错。前端用它判断要不要显示登录页，避免把「首次探测」和「真的未登录」混为一谈。

**`GET /api/problem/{id}` 和两个榜单接口也特殊**：未登录时正常返回数据，只是「我的」那部分字段为 `null`。见各端点说明。

前端拦截器：除这两个例外，任何 401 → 跳登录页。

### 0.5a 登录与对局是两件事

**cookie 过期不影响 match。** match 是服务器上的状态，与登录态无关：

- 排队中的 match 不会因为 cookie 过期被取消
- 评测中的 match 照常跑完
- 用户重新登录后能看到结果

这也意味着**没有「强制下线」**：cookie 泄漏只能等 30 天过期，或者手动删数据库里的行。（已知限制）

### 0.6 写操作的安全约束

所有 `POST` / `PUT` / `DELETE` **必须**带：

```
Content-Type: application/json
```

不带就返回 `415`。理由：HTML 表单发不出这个 Content-Type，所以跨站构造的请求会被挡住。配合 `SameSite=Lax` 的 cookie，v1 不需要 CSRF token。

**返回 `415` 前必须把请求体读完。** 这不是可选的礼貌：uvicorn 关闭连接时如果接收缓冲里还有没读的请求体，内核发的是 RST 而不是 FIN，排在它后面的响应会被丢掉。客户端看到的是「连接被重置」而不是这个 `415`，而且是随机的——竞态发生在响应和剩余上传之间，body 越大越容易触发。WSL 实测：8 字节 body 重置 11/200，200 KB body 重置 115/200，读完 body 后 0/200。

`415` 是请求路径上**唯一一个在读完 body 之前就返回**的响应；其他所有错误都发生在 handler 读过 body 之后。加新的早期返回（鉴权中间件、限流、维护模式）时要遵守同一条约束。回归测试在 `tests/test_early_response.py`，它起一个真的 uvicorn 走真的 socket——`TestClient` 没有 socket，造不出 RST。

### 0.7 字段命名

JSON 里全部用 `camelCase`（`ratingBefore`，不是 `rating_before`）。数据库是 snake_case，转换在序列化层做。

---

## 一、认证

### POST `/api/auth/register`

创建账号并直接登录。

**请求**

```json
{
  "inviteCode": "abc123def456ghi789jk",
  "username": "alice",
  "password": "至少 8 个字符"
}
```

**成功** `201`

```json
{
  "user": { "id": 3, "username": "alice", "isAdmin": false }
}
```

同时 `Set-Cookie: heurena_session=<随机值>; HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000`

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 400 | `invite_invalid` | 邀请码不存在或已用过 |
| 400 | `username_taken` | 用户名已被占用 |
| 400 | `username_invalid` | 不以字母开头，或含字母数字下划线以外的字符，或超过 32 字符 |
| 400 | `password_too_short` | 少于 8 个字符 |

**注册错误要区分**：用户需要知道是「换个名字」还是「找组织者要新邀请码」。

**用户名规则**：`^[A-Za-z][A-Za-z0-9_]{0,31}$`。不区分大小写（`Alice` 和 `alice` 是同一个名字）。

### POST `/api/auth/login`

**请求**

```json
{ "username": "alice", "password": "..." }
```

**成功** `200`

```json
{ "user": { "id": 3, "username": "alice", "isAdmin": false } }
```

同时 `Set-Cookie`（同上）。

**失败** `401`

```json
{ "error": { "code": "invalid_credentials", "message": "用户名或密码不正确" } }
```

**登录不区分**「用户名不存在」和「密码错误」。理由：区分会泄露哪些用户名存在。内部小圈子里这个泄露其实无所谓，但统一处理更简单，也没有体验损失。

### POST `/api/auth/logout`

**成功** `204`，并清除 cookie。

幂等：未登录时调用也返回 204。

### GET `/api/auth/me`

**已登录** `200`

```json
{ "user": { "id": 3, "username": "alice", "isAdmin": false } }
```

**未登录** `200`

```json
{ "user": null }
```

---

## 二、题目

### GET `/api/problem`

题目列表。

**公开**：未登录也能看到。

**成功** `200`

```json
{
  "items": [
    {
      "id": "gomoku",
      "kind": "versus",
      "title": "五子棋",
      "status": "ongoing",
      "startsAt": "2026-11-20T00:00:00Z",
      "endsAt": "2026-12-20T00:00:00Z",
      "tracks": [
        { "id": "ai",    "name": "AI 赛道" },
        { "id": "human", "name": "人类赛道" }
      ]
    }
  ]
}
```

**`status`** 三个值：

| 值 | 什么时候 | 题面/榜/资源 | 提交 | 匹配 |
|---|---|---|---|---|
| `upcoming` | 现在还没到 `startsAt` | ✅ 都能看 | ❌ 409 `problem_not_started` | ❌ 409 `problem_not_started` |
| `ongoing` | 已经开始，但不是每条赛道都有结束快照 | ✅ | ✅ | ✅ |
| `ended` | 每条赛道都有结束快照 | ✅ | ✅（L14：结束后照常可玩） | ✅ |

**`upcoming` 不是「隐藏」，是「锁定」。** 用户能提前读题、提前拿到资源包写代码，到时间就能提交。这符合 P4「让试出一道题好不好玩变便宜」。

**判断顺序**（从后往前）：

1. **每条赛道都有快照** → `ended`
2. `now < startsAt` → `upcoming`
3. 否则 → `ongoing`

**「每条赛道」**：一道题可以有两条赛道，AI 赛道冻了而人类赛道还在打，题目整体读作 `ongoing`（L48）。只有全部结束才算结束。

**注意 `ended` 优先于 `upcoming`**：如果一道题结束时间早于开始时间（配置错误），它会一直显示 `ended`。

**`ended` 不看 `endsAt`**：结束时间到了但后台任务还没跑快照的那几秒里，题目仍然是 `ongoing`。这和「榜单显示哪一份」是同一个判断。

**`tracks` 里没有 `status`。** 赛道是一份声明（`id` / `name` / `rule`），不是阶段。某条赛道还开着没有，问它自己的榜单——`GET …/tracks/{track}/ladder` 的 `status` 就是三个值，正是为赛道准备的。

**不分页。** 题目数量是个位数。

### GET `/api/problem/{id}`

题目本身：题面、赛道声明、起止时间、状态。

**公开，而且对每个人返回同一份。** 这个端点**根本不读 session**——登录与否，响应逐字节相同（L53）。

**成功** `200`

```json
{
  "id": "gomoku",
  "kind": "versus",
  "title": "五子棋",
  "status": "ongoing",
  "startsAt": "2026-11-20T00:00:00Z",
  "endsAt": "2026-12-20T00:00:00Z",
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成。" }
  ],
  "statement": "# 五子棋

两人轮流落子……"
}
```

| 字段 | 说明 |
|---|---|
| `kind` | 题目类型。现在只有 `versus`。前端按它决定渲染哪套界面；由题包声明，写入后不变 |
| `tracks` | 每条声明过的赛道：`id`、`name`、可选的 `rule`（题包里的规则文字）。**没有 `status`**——那条赛道还开着没有，问它的榜单 |
| `statement` | **Markdown 原文**，前端渲染 |

**「我的」数据不在这里。** 早先的版本在题目页里带了 `myTracks`（我的提交和匹配，按赛道）和 `myGames`（我的最近十局，相对视角）。两者都已删除：各自有独立端点，前端有 session 时自己去取。

| 我要什么 | 去哪 |
|---|---|
| 我在某赛道的提交 | `GET /api/problem/{id}/tracks/{track}/submission` |
| 我在某赛道的匹配 | `GET /api/problem/{id}/tracks/{track}/match` |
| 我的最近对局 | `GET /api/problem/{id}/tracks/{track}/games?by=<我的用户名>&limit=10` |
| 谁在榜上 | `GET /api/problem/{id}/tracks/{track}/ladder` |

第三个和旧的 `myGames` **形状不同**：feed 双方点名、`result` 是平台 verdict，所以「我的最近对局」要从 `playerA` / `playerB` 里认出自己。代价换来的是所有读者共用一种行形状。

**每条赛道一个条目**的旧说法作废——`tracks` 是题目的声明，不是我的状态。

**不在这返回的**：榜单、对局记录、提交代码全文。它们各有端点（L17a：不自动刷新）。

**题面为什么是 Markdown**：Server 原样读文件内容放进 JSON。B3 说的「禁裸 HTML」由前端渲染器保证——`react-markdown` 默认不执行 HTML，**不要开 `rehype-raw`**。公式用 `remark-math` + `rehype-katex`。

**题目不存在时**回 404 + `problem_not_found`。

### GET `/api/problem/{id}/resources`

资源包（B3a）：示范框架 + 交互测试。

**要求登录。** 资源是给参与者用的——未登录 401 `unauthenticated`。

**成功** `200`

```json
{
  "files": [
    { "name": "template.py", "content": "#!/usr/bin/env python3\n……" },
    { "name": "test_interactive.py", "content": "……" }
  ]
}
```

**没有资源包时**返回 `200` + `{"files": []}`，不是 404。

### GET `/api/problem/{id}/tracks/{track}/ladder`

一条赛道的榜单。

**赛道（L48）**：榜单属于赛道，不属于题目。AI 赛道和人类赛道各有一份，各有各的 rating，互不相干。

**公开**：未登录也能看到。未登录时 `me` 是 `null`。

**成功** `200`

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

**只列出至少在这条赛道上打过一局有效局、且当前没有被冻结的人**（L46）。没打过的人 rating 是 1500，但不出现在榜上；被冻结的人有战绩但此刻不在榜上。

| 字段 | 说明 |
|---|---|
| `status` | **这条赛道的**状态：`upcoming` 返回空列表（还没人打过）；`ongoing` 显示实时榜；`ended` 显示冻结快照 |
| `gamesPlayed` | `wins + losses + draws`。**有效**局数，作废局不在任何一项里（L24）。实时榜和冻结快照都有，快照里的值是冻结那一刻抄下来的 |
| `wins` / `losses` / `draws` | 计分的胜、负、平。`a_win` / `b_win` 里的 a/b 是对局的两侧，不是「谁先手」 |
| `forfeits` | **这个人被判罚**的局数，不是「他在场但作废」的局数——对手违规不算你的 forfeit |
| `matchesPlayed` | 这个人在本赛道**发起过**的 match 数（running / finished / aborted）。被别人抽中去打的局不算——`matches.user_id` 是发起人。排队时取消的没开始过，也不算 |
| `lastGameAt` | 这条赛道上最后一次打完一局的时间；没有则是 `null` |
| `lastSubmitAt` | 这个人的**出战代码**是什么时候交的；没有就是 `null`。冻结榜上存的是冻结那一刻的值——赛道结束后再交代码（L14）不会改它 |
| `me` | 我的排名；我不在这条赛道榜上或**未登录**时为 `null` |

**只列出至少在这条赛道上打过一局有效局、且当前没有被冻结的人**（已定）。

**被冻结的人不在榜上**（L46），按赛道各算各的：AI 赛道被冻结不影响人类赛道的榜。「被冻结」看的是激活提交行上的 `frozen_at`（而且是这条赛道的激活行）：重新提交会产生一条新的激活行，人就立刻回到榜上。所以榜单会随处罚和恢复闪现，这是接受的代价。冻结**不会**改写别人的 rating——他的局早已结算。

**`ended` 时 `rating` 来自快照**，不来自 `ratings` 表——后者还在继续变。

**快照把整份战绩一起冻**：上面每一列都是冻结那一刻抄下来的，不会事后重算——L14 允许结束后继续打，重算出来的数会变，而冻结的意义就是不变。

**在这些列出现之前冻结的快照读作 0、`lastGameAt` 是 `null`**：当时没记，现在补算也是错的。前端遇到老快照可以把 0 当「未记录」。

**快照是那一刻的照片**：结束瞬间正被冻结的人不在里面，之后谁被冻结也不会被从里面拿掉。**如果结束瞬间所有上榜的人都被冻结**，快照写入零行，这条赛道会一直读作 `ongoing`，后台每秒重试，直到有人重新提交、快照才落下。可见的榜单在两种情况下都是空的，差别只有 `status` 这个字符串。这是接受的限制，理由见 `数据模型.md`。

**赛道之间独立冻结**：一条赛道因为全员被冻结而卡在 `ongoing`，不影响同一道题的另一条赛道正常冻结。

**榜单公开意味着用户名公开。** 未登录的人能看到所有参与者叫什么。这是有意的（招新时能看天梯），但要知道它的性质。

### GET `/api/problem/{id}/tracks/{track}/ladder/live`

一条赛道的榜单的实时版本。

**公开**：和 `/ladder` 一样。**这条赛道不存在** → 404 `track_not_found`。

**响应形状与 `/ladder` 完全相同**，`status` 也相同；唯一区别是行永远来自**这条赛道**的 `ratings`，不管有没有快照（L47）。赛道结束后它就是「现在重算一遍会是什么样」。

**用途**：一个页面同时展示两份榜——`/ladder` 是结果，这个是指针。结束之前两者完全相同，所以客户端不需要分支。

**不分页。** 池子最多 20 人（U1）。

### GET `/api/problem/{id}/tracks/{track}/games`

一条赛道的对局记录（L17）。

**要求登录**（L52）。未登录 401，不管带不带 `by`。

**赛道在路径里，不是查询参数**（L54）。一局属于一条赛道，所以「对局流」也属于一条赛道；没有「把两条赛道混成一次查询」的模式，看两条就发两次请求。

**参数**：`page`（默认 1）、`limit`（默认 20，上限 100）、`by`（可选，用户名）

不带 `by` 是**整条赛道的对局流**；带 `by=<用户名>` 只保留那个人参与的对局（他在哪一侧都算）。不存在的用户名 → 404 `user_not_found`，不是空列表——「没这个人」和「这个人没打过」是两件事。赛道不存在 → 404 `track_not_found`。

**成功** `200`

```json
{
  "items": [
    {
      "recordId": 812,
      "track": "ai",
      "finishedAt": "2026-11-22T14:03:11Z",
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
  "total": 137
}
```

**行是中性的。** 对局流没有「主角」，所以不按谁看解码：双方都点名，`result` 是平台自己的 verdict。前端要显示「alice 赢了」，就看 `playerA` 和 `result`——这里 `a_win` 意味着 **alice** 赢了，因为 `playerA` 是 alice，和谁在查无关。同一行对任何读者都是同一个意思。

| 字段 | 说明 |
|---|---|
| `track` | 永远是路径里那条赛道。留着这个字段，是为了前端把几条赛道的列表混着渲染时不丢来源 |
| `playerA` / `playerB` | 用户名。a / b 是这一局的两侧，不是「谁先手」 |
| `result` | verdict 原值：`a_win` / `b_win` / `draw` / `a_violation` / `b_violation`；评测失败时是 `null` |
| `ratingABefore` / `ratingAAfter` | `playerA` 赛前 / 赛后的分；作废或失败时是 `null`。delta 自己减 |
| `ratingBBefore` / `ratingBAfter` | `playerB` 的同样两个数 |

**作废局的四个 rating 字段全是 `null`**。界面显示成「—」，不显示 `0`——那会让人以为分数归零了。

**`result` 是平台的 verdict，不是「谁赢了」的人话。** 作废局里 `a_violation` 表示 a 侧被判罚，谁被判罚看 `playerA` 是谁。把 verdict 翻译成「胜/负」是前端的事，因为翻译方向取决于它想从谁的角度显示。

**这是唯一的对局列表。** 题目页早先带过一份自己的、相对视角的短列表（`myGames`），已经删掉（L53）。要看「我最近的对局」，就带 `?by=<自己>&limit=10`，读中性行。

**记录里没有颜色。** 平台不知道这一局谁执黑——那是 Judge 用这一局的种子决定的（见 `docs/server-数据模型.md` §4.2）。

### GET `/api/problem/{id}/stats`

**公开** · 已结束对局的统计。**只适用于对战题**：直方图读 `versus_records`，
工程题不写那张表，所以工程题 id 回 404 `no_stats`（题目不存在仍是 `problem_not_found`）。
工程题的词表计数属于提交，在 `GET …/tracks/{track}/submission/{sid}`。

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `track` | 所有赛道 | 只看一条赛道；不传就是整道题合计 |

**成功** `200`

```json
{
  "total": 2151, "games": 2143, "noVerdict": 8,
  "verdicts": {"a_win": 1090, "b_win": 1048, "draw": 10,
               "a_violation": 7, "b_violation": 4},
  "decided": 2138, "draws": 10, "voids": 11, "aWinRate": 0.5098,
  "reasons": [{"reason": "five_in_a_row", "count": 1781},
              {"reason": "illegal_move", "count": 201}]
}
```

| 字段 | 说明 |
|---|---|
| `verdicts` | **五个键永远都在**，没有就是 0——画图的前端不用先问有哪些键 |
| `reasons` | 列表，按次数排序。值是**题包自己的词汇**（`five_in_a_row`、`reversed:foul`），平台只数不解释 |
| `tags` | 范围内全部玩家的标签合计（L61/L64）。每个标签是 judge 写的**一条完整短语**（`black_win`、`white_lose`、`white_no_contest`）。**题包在 `meta.json` 的 `statsTags` 里声明的标签永远都在**，没有就是 0。要看单个人的标签，用 `GET …/submission/{id}` |
| `noVerdict` | 评测失败、judge 没给结果的对局。计入 `total`，不计入任何直方图 |
| `decided` | `a_win + b_win`。`aWinRate` 的分母不含平局和作废——两者都不说明任何一方的强弱 |

**`verdict` 和 `reason` 来自平台契约**，不是 `data`——所以这个请求对每个 versus 题都成立，数字可以横向比较。

**`tags` 正相反，而且是有意的**：短语是题包的，平台只数不解释。两道题的词汇会不一样。标签记在**提供它的那一侧的玩家**头上——`aTags` 给 `playerA`，`bTags` 给 `playerB`——所以「这个人执黑多少次」是 `?by=<用户>` 再加上过滤 `black` 标签。

**成本。** 两个直方图都走索引生成列（`versus_records_verdict`、`versus_records_reason`），查询耗时与对局数无关。

**错误** — 404 `problem_not_found`（题目 id 不存在）、404 `no_stats`（题目存在但不是对战题）、
404 `track_not_found`（`track` 不是这道题声明的赛道）。

### GET `/api/problem/{id}/submission/{submissionId}`

**公开** · 一份提交：身份 + 它打过的全部对局统计。

按 id 取。**没有列表端点**——裸 `/submission` 是 404；一份提交要么按 id 指名，要么经由某个玩家的时间线找到（L64）。

**成功** `200`

```json
{
  "submissionId": 110, "username": "why", "track": "ai",
  "codeHash": "f48cc11d018dfdf8e83677074894c298c087f9723c125c1f3c1b5e057fae29f1",
  "sizeBytes": 32794,
  "submittedAt": "2026-11-24T10:26:34Z",
  "isActive": true, "frozen": false,

  "games": 20,
  "outcomes": {"win": 15, "loss": 5, "draw": 0, "violation": 0, "no_contest": 0},
  "tags": {"black_win": 7, "black_lose": 2, "white_win": 8, "white_lose": 3},
  "firstGameAt": "2026-11-24T10:28:18Z",
  "lastGameAt": "2026-11-24T10:31:31Z",
  "gamesOnRecord": 20
}
```

| 字段 | 说明 |
|---|---|
| `outcomes` | 平台五值，**从这份代码的视角**。`violation` 表示这局被判罚作废在它头上 |
| `tags` | 题包词汇，已剔除上面五个——同一批事实的另一种说法，重复给会让前端把「赢」渲染两次 |
| `games` | `sum(outcomes)`，结算时累加 |
| `gamesOnRecord` | 直接 `COUNT(*)` `versus_records`。**计数健康时等于 `games`**；不等说明累加的数和实际局数对不上——能看出这一点是有用的 |
| `firstGameAt` / `lastGameAt` | 没打过就是 `null` |

**`code` 只给作者本人。** 战绩谁都能看；源码只在请求来自它的作者时附上，
匿名和其他玩家都拿不到。所以这个端点**不要求登录**——公开部分无会话可用，
作者那部分需要。

```json
{ …, "code": "#!/usr/bin/env python3
……" }
```

**`GET …/tracks/{track}/mysubmission` 仍然不返回代码**——它只标识当前程序
（`id` + `codeHash`）。要编辑，客户端用自己提交的 id 读这个端点。

**`404 submission_not_found`** —— 没有这个 id，或者它属于另一道题。

### GET / PUT `/api/problem/{id}/tracks/{track}/mysubmission`

**要求登录** · 我在这条赛道的出战程序。GET 标识它，PUT 替换它。

一个人在一个（题，赛道）上**只有一份** active 提交，所以路径不带 id——
「我的那份」是确定的（L2）。

**GET 成功** `200`

```json
{
  "id": 26,
  "codeHash": "0d751acf6cf4e3fd47b38b9fd446f333633a05420b7d69f7d3e9831c104dbc5c",
  "submittedAt": "2026-11-23T06:22:04Z",
  "sizeBytes": 2007,
  "frozen": false
}
```

**PUT** 请求体 `{"code": "…"}`，响应：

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

**两个都不返回 `code`。** 哈希标识程序；要把源码读回来，作者用
`GET …/submission/{id}`（L64）。PUT 回显刚存进去的摘要，客户端不用再发一次
请求就能确认服务器存的和它发的一致。

匹配进行中 PUT 会被拒（`409 match_active`，L19），超长也被拒。

### GET `/api/problem/{id}/record/{recordId}`

一局已结束的对局：平台的身份字段 + 题包自己打包的 `data`。

`recordId` 来自对局列表。**路径里没有赛道**：record id 全局唯一，一局只属于一条赛道，赛道是从 id 推出来的，不是拿来和第二个来源核对的（L59）。响应里带 `track`，想知道是哪条赛道就看它。

不是**本题目**已结束的对局 → 404 `game_not_found`。

**成功** `200`

```json
{
  "recordId": 649, "gameIndex": 3, "track": "ai",
  "finishedAt": "2026-11-23T10:41:02Z",
  "playerA": "JSchwarz", "playerB": "CoastChen",
  "result": "b_win",
  "ratingABefore": 1820, "ratingAAfter": 1814,
  "ratingBBefore": 1798, "ratingBAfter": 1804,

  "data": {
    "board": [["", "b", ""], ["", "w", ""], ["", "", ""]],
    "moves": [[7, 7], [9, 9]],
    "black": "b",
    "timing": {"a": {"moves": 19}, "b": {"moves": 20}},
    "endReason": "reversed:five"
  }
}
```

**`data` 的内容由题包决定。** 上面这些字段名是这道题的；另一道题的 `data` 可以完全不长这样。平台不校验、不改名、也不知道 `endReason` 是什么意思。

第一组是平台的，形状和对局列表的行一样。**`data` 是题包的**，平台原样转发、不看里面是什么（L57）。

**为什么这么分。** 平台知道一局有两个玩家、一个 verdict、一次分数变动；它不知道五子棋有棋盘，也不知道反转题是 11×11。所以由 **judge**——唯一知道「这局是什么游戏」的组件——把前端需要的东西打包进 `outcome.data`，平台只负责搬运。题包给 `data` 加字段不需要改平台，平台也不会误把 judge 不想公开的东西泄露出去。

**永远不会到客户端的**：judge 的 outcome 里还有 `seed`、`players`（退出码、信号、内存峰值）、每方最多 2 KB 的 `stderrTail`。它们留在数据库里——接口复制的是 `data`，不是整个 outcome。

**没有 `data` 的对局**（老题包跑的，或评测失败）只有身份字段，没有可渲染的内容。

### GET `/api/problem/{id}/view.js`

题包自己的渲染器，一个 JavaScript 模块。

题包在 `meta.json` 里声明（`"view": "view.js"`），这个端点把它发出去。每题只有一个，所以路径固定，客户端不需要被告知文件名。

`200` + `Content-Type: text/javascript; charset=utf-8`。未登录 401；题包没提供 → 404 `no_view`。

**前端怎么用：**

```js
const view = await import(`/api/problem/${id}/view.js`);
const game = await fetch(
  `/api/problem/${id}/tracks/${track}/games/${recordId}`
).then(r => r.json());

container.append(view.render(game.data, {
  replay: true,                                  // 可选：步进滑块
  players: { a: game.playerA, b: game.playerB }, // 可选：data 只认 a/b
}));
```

`data` 是自足的——棋盘、落子顺序、谁执黑——所以渲染器不需要任何平台字段就能画。`players` 存在是因为**对局记的是 a/b 两侧，不是用户名**，只有平台的信封知道谁是谁。

**平台不解释这个模块。** 不打包、不做类型检查。题包的 view 坏了就渲染不出来，和题面本身的可信度是同一级别。

---

## 三、提交与匹配

**本节全部端点要求登录。** 未登录一律 401 `unauthenticated`。

### GET `/api/problem/{id}/tracks/{track}/submission`

我当前的出战代码，用于编辑框回填。

**成功** `200`

```json
{
  "id": 41,
  "code": "#!/usr/bin/env python3\n……",
  "submittedAt": "2026-11-21T10:00:00Z",
  "sizeBytes": 2048,
  "frozen": false
}
```

**没提交过** `404`

```json
{ "error": { "code": "no_submission", "message": "你还没有提交过代码" } }
```

**这条赛道不存在** `404` + `track_not_found`。题目声明的赛道列表见题目页的 `tracks`。

前端据此显示空编辑器。

### PUT `/api/problem/{id}/tracks/{track}/submission`

提交或替换出战代码。

**请求**

```json
{ "code": "#!/usr/bin/env python3\n……" }
```

**成功** `200`

```json
{
  "id": 42,
  "submittedAt": "2026-11-22T09:00:00Z",
  "sizeBytes": 2103,
  "track": "ai",
  "frozen": false,
  "replacedId": 41
}
```

- `id` 是新提交的 id。
- `track` 是这条提交所属的赛道。
- `replacedId` 是**这条赛道上**之前那条激活提交的 id；第一次在这条赛道上提交时为 `null`。
- **返回提交对象**而不是 204，前端不用再 GET 一次。

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 400 | `code_too_large` | 超过 256 KB |
| 400 | `code_empty` | 空字符串 |
| 409 | `match_in_progress` | 我**在这条赛道上**的 match 是 `running`（L19 排队期间不能操作；这里更严格——对局中也不能换代码） |
| 409 | `match_queued` | 我**在这条赛道上**的 match 是 `queued` |
| 409 | `problem_not_started` | 题目还没到开始时间（`upcoming`） |
| 404 | `problem_not_found` | 题目 id 不存在 |
| 404 | `track_not_found` | 这道题没声明这条赛道 |
| 400 | `problem_ended_for_submission` | 题目已结束且不允许再提交（v1 不返回，见下） |

**题目结束后能不能提交**：L14 说结束后「照常可玩」，所以**可以提交**。这个错误码留着以后用，v1 不返回。

**提交时同时建 `ratings` 行。** 这个接口除了写 `submissions`，还在**同一个事务**里执行：

```sql
INSERT INTO ratings (user_id, problem_id, track, value, updated_at)
VALUES (:me, :problem, :track, 1500, :now)
ON CONFLICT (user_id, problem_id, track) DO NOTHING;
```

**为什么必须在这里做**：候选池的查询是 `JOIN ratings`——没有 rating 行的人不在池子里。如果等第一局结算时才创建，新人永远打不了第一局，于是永远不会被创建。见数据模型 §2.2。

`ON CONFLICT DO NOTHING` 保证重复提交不重置已有的分。

**提交即上架**（L3）：新行直接是 `is_active=1`，这条赛道上旧的行改成 `is_active=0`。**提交同时解冻**（L22）：如果之前的提交被冻结了，新提交不带 `frozen_at`，于是自动恢复参与。提交 AI 赛道不会动人类赛道的行，也不会解冻它。

### GET `/api/problem/{id}/tracks/{track}/match`

我的匹配状态。

**成功** `200`

```json
{
  "match": {
    "id": 12,
    "track": "ai",
    "status": "running",
    "queuedAt": "2026-11-22T13:00:00Z",
    "startedAt": "2026-11-22T13:00:05Z",
    "gamesCompleted": 4,
    "gamesTarget": 10
  }
}
```

**没有匹配时** `200` + `{"match": null}`

**`status`** 只有两个值会出现在这里（已定）：

| 值 | 意思 |
|---|---|
| `queued` | 在队列里等 |
| `running` | 正在打这 10 局 |

`finished` / `aborted` / `cancelled` 的 match **不在这里返回**——它已经结束了，不属于「我的匹配状态」。用户要看结果去对局记录。

**`gamesCompleted` 是有效局数**（作废局不算，L26）。因此 `gamesCompleted` 可能小于「已经打了的局数」。

**不返回「当前第几局」**（已定）。用户看不到对局过程（L17a），这个状态只能告诉他要等。

### POST `/api/problem/{id}/tracks/{track}/match`

发起匹配。

**请求**：没有 body，或者 `{}`。

**成功** `201`

```json
{
  "match": {
    "id": 13,
    "track": "ai",
    "status": "queued",
    "queuedAt": "2026-11-22T15:00:00Z",
    "startedAt": null,
    "gamesCompleted": 0,
    "gamesTarget": 10
  }
}
```

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 409 | `no_submission` | 我在这条赛道上没有激活的出战代码 |
| 409 | `submission_frozen` | 我在这条赛道上的代码被冻结（L22） |
| 409 | `match_already_active` | 我在这条赛道上已经有一个排队中或评测中的 match |
| 404 | `problem_not_found` | 题目 id 不存在 |
| 404 | `track_not_found` | 这道题没声明这条赛道 |

**池子为空时不拒绝。** 即使这道题此刻只有你一个人有出战代码，match 也照常创建、进入 `queued`。它会一直排队，直到有人提交（那时自动升格）。用户可以自己取消。

**这一条和「抽不到对手」有关但不同**：`queued` 的 match 不占闸门，所以一个在等对手的人不会堵住别的题。只有已经开打的 match（`running`）才占闸门。

**闸门是按「题 + 赛道」的。** 每个 `(题目, 赛道)` 最多 `MAX_RUNNING_PER_PROBLEM`（默认 1）个 running，不同题、不同赛道各占各的位。所以题目 A 的 AI 赛道有一局在打，不影响 A 的人类赛道开打，也不影响题目 B；但同一个赛道上想再开一局就要等前一局打完。理由见 `server-架构设计.md` §3.4：同一个赛道上两局同时跑会让 rating 的变动对不上。

**`match_already_active` 按赛道算**（L48）：一个人可以同时有 AI 赛道和人类赛道各一个进行中的 match，但同一条赛道上只能有一个。

### DELETE `/api/problem/{id}/tracks/{track}/match`

取消匹配。

**成功** `204`

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 404 | `no_active_match` | 我在**这条赛道上**没有排队中或评测中的 match |
| 409 | `match_running` | 我在这条赛道上的 match 是 `running`，不能取消（已定） |

**排队中可取消，评测中不可取消。** L18 的原意是「不能中途反悔」——已经开打才算中途。

**取消不撤回代码。** 提交仍然是激活的，人仍然在池子里，随时可能被别人抽为对手。

---

## 四、判题机（协议已定，不归本文作者）

```
GET  /api/sandbox/work      200 有任务 / 204 挂住 30 秒后无任务 / 401
POST /api/sandbox/result    200 收下 / 409 key 过期 / 401
```

**协议权威是 `heurena-execution/heurena-sandbox/docs/协议设计.md` §三。**
Server 侧的注意事项在 `heurena-execution/对接报告.md` §七。

本文只补三条**实现时必须记住**的：

1. **`Date` 响应头必须是真实派发时刻**（不是「现在」）。Sandbox 用它校准评测墙钟的起点。用错会让每次 `wall_killed` 都晚到，然后被自己的 409 丢掉。
2. **长轮询按 token 拒旧迎新**（S37）。旧的那条回 204，不是客户端断开。
3. **结果重复送达回 200，不是 409**。数据模型 §4.4 有完整分支表。回 409 会让 Sandbox 的日志记「结果被拒」，排查时误导人。

---

## 五、错误码总表

按前端需要分支的程度分组。

### 认证

| code | HTTP | 含义 |
|---|---|---|
| `unauthenticated` | 401 | 未登录或 cookie 过期 |
| `invalid_credentials` | 401 | 登录失败（不区分原因） |
| `invite_invalid` | 400 | 邀请码不存在或已用过 |
| `username_taken` | 400 | 用户名已被占用 |
| `username_invalid` | 400 | 用户名格式不合法 |
| `password_too_short` | 400 | 密码少于 8 字符 |

### 通用

| code | HTTP | 含义 |
|---|---|---|
| `problem_not_found` | 404 | 题目 id 不存在 |
| `track_not_found` | 404 | 题目没有声明这条赛道（L48） |
| `user_not_found` | 404 | `by` 指定的用户名不存在 |
| `bad_request` | 400 | 请求体格式错误，或 `page` / `limit` 越界 |
| `unsupported_media_type` | 415 | 写操作没带 `Content-Type: application/json` |

### 提交

| code | HTTP | 含义 |
|---|---|---|
| `no_submission` | 404 / 409 | 还没有提交（GET 是 404，POST match 是 409），都指**这条赛道** |
| `code_empty` | 400 | 空代码 |
| `code_too_large` | 400 | 超过 256 KB |
| `submission_frozen` | 409 | 这条赛道上的提交被冻结，需要重新提交 |
| `problem_not_started` | 409 | 题目还没到开始时间（`upcoming`） |

### 匹配

| code | HTTP | 含义 |
|---|---|---|
| `match_already_active` | 409 | 在这条赛道上已经有排队中或评测中的 match |
| `no_active_match` | 404 | 在这条赛道上没有可取消的 match |
| `match_running` | 409 | 这条赛道上的 match 已开打，不能取消 |
| `problem_not_started` | 409 | 题目还没到开始时间（`upcoming`） |

**`no_submission` 有两种 HTTP 码**，按场景不同：GET 提交时代码不存在是 404（资源不存在）；POST 匹配时没有代码是 409（冲突，你缺了前置条件）。前端按 `code` 分支即可，不用记 HTTP 码。

---

## 六、前端需要知道的三件事

### 6.1 不自动刷新是设计，不是缺陷

L17a：榜单和对局记录都**不自动刷新**。用户要看到新数据得自己按刷新（或重新进入页面）。

这不是为了省事——是因为对局过程本身不推送（L17a），实时刷新榜单只会让人盯着一个几分钟才变一次的数字。

### 6.2 队列跨题目，但每个赛道各一个

同一条赛道上，一个人同时只能有一个自己的 match（跨题目算）。所以用户在一道题的 AI 赛道点了匹配，去另一道题的 AI 赛道会看到「你已经有一个进行中的匹配」——这是对的。

**但 AI 赛道和人类赛道互不影响**（L48）：两条赛道可以各有一个进行中的 match。前端按 `(题目, 赛道)` 显示匹配状态，不要按人显示一个全局状态。

### 6.3 一局里的随机性由 Judge 决定

平台给每一局一个随机种子（存在数据库里，重派时不变），Judge 用它决定这一局里所有随机的事——五子棋就是谁先手。

**前端拿不到这个信息。** 平台不知道谁执黑，也不记录。用户可能在 10 局里碰巧 8 次都是先手——这是 Judge 用种子决定的，不是平台能查的。

如果将来需要在界面上显示「你这一局是黑是白」，做法是让 Judge 把它写进 `outcome`（比如 `{"result": "a_win", "a_color": "black"}`），平台原样存、接口按需透传。**但那需要新增一个接口字段**，不是现在的设计。

### 6.4 认证的已知限制

v1 有意不做这三件事。它们不是待办，是**接受的代价**。

| 限制 | 后果 | 为什么接受 |
|---|---|---|
| **没有强制下线** | cookie 泄漏（浏览器配置被拷走、备份泄漏）后，只能等 30 天过期，或者手动删 `sessions` 表里那行 | 允许多个浏览器并存，就没有「踢掉其他设备」的入口。20 人的小圈子里，谁来偷你的 cookie 是可追溯的 |
| **`Secure` 默认关** | 部署时忘了开 `--secure-cookies`，cookie 就以明文走网络 | 本地开发是 http，强制开会让开发无法登录。配置项在部署文档里强调 |
| **没有登录限流** | 知道用户名就可以无限次试密码 | scrypt 每次尝试约几十毫秒，脚本暴力破解成本不低；邀请码卡住了注册，用户都是认识的 |

**另外三条相关的、也接受了的：**

- **允许同一账号多处并存登录**——因此没有「当前登录设备列表」这个界面，也没有「踢掉某个设备」的按钮。
- **赛道榜单接口公开**——未登录能看到所有参与者的用户名和分数。这是有意的（招新时能看天梯）。副作用：被冻结的人从榜上消失，等于公开了「这个人被罚了」。接受。
- **判题机 token 撤销 = 删数据库里那一行**。没有「禁用但保留记录」的中间状态；删了之后那台机器的长轮询会立刻收到 401，按协议它会退出并报错（S68）。

---

## 七、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | `GET /api/problem/{id}` 是否要包含「这题有多少人在打」之类的统计 | 页面设计时 |
| 2 | 题目结束快照生成后，是否需要通知前端（现在只能靠刷新） | 第一次结束时 |
| 3 | 是否要一个「我的所有对局」的跨题目视图 | 题目多了以后 |
| 4 | 登录态的滑动续期是每次请求都写库，还是每 N 分钟一次 | 实现时（现在每次写，20 个用户无所谓） |
| 5 | 前端是否要显示「当前 rating 排名」在题目列表页 | 页面设计时 |