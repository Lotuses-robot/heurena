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
| 题目列表 | `GET /api/problems` |
| 题面 | `GET /api/problems/{id}` |
| 榜单 | `GET /api/problems/{id}/ladder`、`GET /api/problems/{id}/ladder/live` |

**未登录看不到**（401）：

| 什么 | 端点 |
|---|---|
| 资源包 | `GET /api/problems/{id}/resources` |
| 我的提交 | `GET` / `PUT /api/problems/{id}/submission` |
| 我的对局记录 | `GET /api/problems/{id}/games` |
| 我的匹配 | `GET` / `POST` / `DELETE /api/problems/{id}/match` |

**为什么题面和榜单公开**：把链接发给社团结识的人时，他先能看看玩什么、谁在打。资源包不公开，因为它是给参与者用的（示范框架 + 交互测试）。

**榜单公开意味着用户名公开。** 未登录的人能看到所有参与者叫什么。20 人的小圈子里这没问题，但要知道这是「公开信息」，不是「登录后才知道」。

**对局记录只有当事人能看。** 即使题目已结束，别人也看不到你和谁打过、谁赢谁输。`GET /api/problems/{id}/games` 始终只返回自己的记录。

**前端要能渲染两种状态**。题目页在未登录时也必须能显示：题面、榜单；提交框、匹配按钮、对局记录区域显示「登录后可用」。

### 0.0a SPA 路由兜底

任何不以 `/api/` 开头、也不匹配静态文件的路径，**返回 `index.html`**。

理由：用户在 `/problems/gomoku` 按刷新，浏览器会真的请求这个路径。不兜底就 404。

（`/api/*` 的未知路径仍然返回 JSON 格式的 404，不要返回 HTML。）

### 0.1 三个域

| 前缀 | 谁调 | 认证 |
|---|---|---|
| `/api/auth/*` | 浏览器 | 无（登录/注册本身） |
| `/api/problems/*` | 浏览器 | cookie |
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
GET /api/problems/{id}/games?page=2&limit=20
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

**`GET /api/problems/{id}`、`GET /api/problems/{id}/ladder`、`GET /api/problems/{id}/ladder/live` 也特殊**：未登录时正常返回数据，只是「我的」那部分字段为 `null`。见各端点说明。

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

### GET `/api/problems`

题目列表。

**公开**：未登录也能看到。

**成功** `200`

```json
{
  "items": [
    {
      "id": "gomoku",
      "title": "五子棋",
      "status": "ongoing",
      "startsAt": "2026-11-20T00:00:00Z",
      "endsAt": "2026-12-20T00:00:00Z"
    }
  ]
}
```

**`status`** 三个值：

| 值 | 什么时候 | 题面/榜/资源 | 提交 | 匹配 |
|---|---|---|---|---|
| `upcoming` | 现在还没到 `startsAt` | ✅ 都能看 | ❌ 409 `problem_not_started` | ❌ 409 `problem_not_started` |
| `ongoing` | 在开始和结束之间，且还没有结束快照 | ✅ | ✅ | ✅ |
| `ended` | 已经有结束快照 | ✅ | ✅（L14：结束后照常可玩） | ✅ |

**`upcoming` 不是「隐藏」，是「锁定」。** 用户能提前读题、提前拿到资源包写代码，到时间就能提交。这符合 P4「让试出一道题好不好玩变便宜」。

**判断顺序**（从后往前）：

1. 有结束快照 → `ended`
2. `now < startsAt` → `upcoming`
3. 否则 → `ongoing`

**注意 `ended` 优先于 `upcoming`**：如果一道题结束时间早于开始时间（配置错误），它会一直显示 `ended`。

**`ended` 不看 `endsAt`**：结束时间到了但后台任务还没跑快照的那几秒里，题目仍然是 `ongoing`。这和「榜单显示哪一份」是同一个判断。

**不分页。** 题目数量是个位数。

**`status` 怎么算**：三个条件按 §二 的优先级判断（快照 → 开始时间 → 进行中）。

### GET `/api/problems/{id}`

题目页需要的全部内容。

**公开**：未登录也能拿到。未登录时 `mySubmission` 和 `myMatch` 都是 `null`。

**成功** `200`

```json
{
  "id": "gomoku",
  "title": "五子棋",
  "status": "ongoing",
  "startsAt": "2026-11-20T00:00:00Z",
  "endsAt": "2026-12-20T00:00:00Z",
  "statement": "# 五子棋\n\n两人轮流落子……",
  "mySubmission": {
    "id": 41,
    "submittedAt": "2026-11-21T10:00:00Z",
    "sizeBytes": 2048,
    "frozen": false
  },
  "myMatch": null
}
```

| 字段 | 说明 |
|---|---|
| `statement` | **Markdown 原文**，前端渲染 |
| `mySubmission` | 我当前激活的提交摘要；没交过或**未登录**是 `null` |
| `myMatch` | 我的匹配状态；没有或**未登录**是 `null`。形状见 §三 |

**不在这返回的**：榜单、对局记录、提交代码全文。它们各有端点，按需拉取（L17a：不自动刷新）。

**题面为什么是 Markdown**：Server 原样读文件内容放进 JSON。B3 说的「禁裸 HTML」由前端渲染器保证——`react-markdown` 默认不执行 HTML，**不要开 `rehype-raw`**。公式用 `remark-math` + `rehype-katex`。

**题目不存在时**回 404 + `problem_not_found`。

### GET `/api/problems/{id}/resources`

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

### GET `/api/problems/{id}/ladder`

榜单。

**公开**：未登录也能看到。未登录时 `me` 是 `null`。

**成功** `200`

```json
{
  "status": "ongoing",
  "items": [
    { "rank": 1, "username": "bob", "rating": 1620, "gamesPlayed": 47 },
    { "rank": 2, "username": "alice", "rating": 1544, "gamesPlayed": 10 }
  ],
  "me": { "rank": 2, "rating": 1544 }
}
```

**只列出至少打过一局有效局的人**（已定）。没打过的人 rating 是 1500，但不出现在榜上。

| 字段 | 说明 |
|---|---|
| `status` | `upcoming` 返回空列表（还没人打过）；`ongoing` 显示实时榜；`ended` 显示冻结快照 |
| `gamesPlayed` | 有效局数（`state='finished'` 且非违规）。**冻结快照里的行没有这个字段**——快照表只存 rating 和 rank |
| `me` | 我的排名；我不在榜上或**未登录**时为 `null` |

**只列出至少打过一局有效局、且当前没有被冻结的人**（已定）。

**被冻结的人不在榜上**（L46）。「被冻结」看的是激活提交行上的 `frozen_at`：重新提交会产生一条新的激活行，人就立刻回到榜上。所以榜单会随处罚和恢复闪现，这是接受的代价。冻结**不会**改写别人的 rating——他的局早已结算。

**`ended` 时 `rating` 来自快照**，不来自 `ratings` 表——后者还在继续变。

**快照是那一刻的照片**：结束瞬间正被冻结的人不在里面，之后谁被冻结也不会被从里面拿掉。**如果结束瞬间所有上榜的人都被冻结**，快照写入零行，题目会一直读作 `ongoing`，后台每秒重试，直到有人重新提交、快照才落下。可见的榜单在两种情况下都是空的，差别只有 `status` 这个字符串。这是接受的限制，理由见 `数据模型.md`。

**榜单公开意味着用户名公开。** 未登录的人能看到所有参与者叫什么。这是有意的（招新时能看天梯），但要知道它的性质。

### GET `/api/problems/{id}/ladder/live`

榜单的实时版本。

**公开**：和 `/ladder` 一样。

**响应形状与 `/ladder` 完全相同**，`status` 也相同；唯一区别是行永远来自 `ratings`，不管有没有快照（L47）。题目结束后它就是「现在重算一遍会是什么样」。

**用途**：一个页面同时展示两份榜——`/ladder` 是结果，这个是指针。结束之前两者完全相同，所以客户端不需要分支。

**不分页。** 池子最多 20 人（U1）。

### GET `/api/problems/{id}/games`

我的对局记录（L17）。

**要求登录。** 始终只返回**我自己的**记录——即使题目已结束，别人也看不到你和谁打过。未登录 401。

**参数**：`page`（默认 1）、`limit`（默认 20，上限 100）

**成功** `200`

```json
{
  "items": [
    {
      "recordId": 812,
      "finishedAt": "2026-11-22T14:03:11Z",
      "opponent": "bob",
      "result": "win",
      "ratingBefore": 1500,
      "ratingAfter": 1516,
      "delta": 16
    },
    {
      "recordId": 803,
      "finishedAt": "2026-11-22T13:58:02Z",
      "opponent": "carol",
      "result": "void_opponent",
      "ratingBefore": null,
      "ratingAfter": null,
      "delta": null
    }
  ],
  "page": 1,
  "limit": 20,
  "total": 137
}
```

**`result` 的六个值**：

| 值 | 含义 | 界面 |
|---|---|---|
| `win` | 我赢了 | 「胜」 |
| `loss` | 我输了 | 「负」 |
| `draw` | 平局 | 「平」 |
| `void_self` | 我的代码不符合题目规范，本局作废 | 「代码不符合题目规范，本局作废」 |
| `void_opponent` | 对手的代码不符合题目规范，本局作废 | 「对手的代码不符合题目规范，本局作废」 |
| `failed` | 评测失败（基础设施原因） | 「评测失败」 |

**`failed` 现在不会出现**：基础设施失败会重派，不会停在 `finished`。留这个值是为将来（比如人工放弃某一局）。

**作废局的三个 rating 字段全是 `null`**。界面显示成「—」，不显示 `0`——那会让人以为分数归零了。

**`opponent` 是用户名**，不是 id。前端不需要用户 id。

**记录里没有颜色。** 平台不知道这一局谁执黑——那是 Judge 用这一局的种子决定的（见 `docs/server-数据模型.md` §4.2）。L17 要求的字段是「主动/被动 · 对手 · 胜负 · delta」，本来就没有颜色。

---

## 三、提交与匹配

**本节全部端点要求登录。** 未登录一律 401 `unauthenticated`。

### GET `/api/problems/{id}/submission`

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

前端据此显示空编辑器。

### PUT `/api/problems/{id}/submission`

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
  "frozen": false,
  "replacedId": 41
}
```

- `id` 是新提交的 id。
- `replacedId` 是之前那条激活提交的 id；第一次提交时为 `null`。
- **返回提交对象**而不是 204，前端不用再 GET 一次。

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 400 | `code_too_large` | 超过 256 KB |
| 400 | `code_empty` | 空字符串 |
| 409 | `match_in_progress` | 我的 match 是 `running`（L19 排队期间不能操作；这里更严格——对局中也不能换代码） |
| 409 | `match_queued` | 我的 match 是 `queued` |
| 409 | `problem_not_started` | 题目还没到开始时间（`upcoming`） |
| 404 | `problem_not_found` | 题目 id 不存在 |
| 400 | `problem_ended_for_submission` | 题目已结束且不允许再提交（v1 不返回，见下） |

**题目结束后能不能提交**：L14 说结束后「照常可玩」，所以**可以提交**。这个错误码留着以后用，v1 不返回。

**提交时同时建 `ratings` 行。** 这个接口除了写 `submissions`，还在**同一个事务**里执行：

```sql
INSERT INTO ratings (user_id, problem_id, value, updated_at)
VALUES (:me, :problem, 1500, :now)
ON CONFLICT (user_id, problem_id) DO NOTHING;
```

**为什么必须在这里做**：候选池的查询是 `JOIN ratings`——没有 rating 行的人不在池子里。如果等第一局结算时才创建，新人永远打不了第一局，于是永远不会被创建。见数据模型 §2.2。

`ON CONFLICT DO NOTHING` 保证重复提交不重置已有的分。

**提交即上架**（L3）：新行直接是 `is_active=1`，旧行改成 `is_active=0`。**提交同时解冻**（L22）：如果之前的提交被冻结了，新提交不带 `frozen_at`，于是自动恢复参与。

### GET `/api/problems/{id}/match`

我的匹配状态。

**成功** `200`

```json
{
  "match": {
    "id": 12,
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

### POST `/api/problems/{id}/match`

发起匹配。

**请求**：没有 body，或者 `{}`。

**成功** `201`

```json
{
  "match": {
    "id": 13,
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
| 409 | `no_submission` | 我没有激活的出战代码 |
| 409 | `submission_frozen` | 我的代码被冻结（L22） |
| 409 | `match_already_active` | 我已经有一个排队中或评测中的 match |
| 404 | `problem_not_found` | 题目 id 不存在 |

**池子为空时不拒绝。** 即使这道题此刻只有你一个人有出战代码，match 也照常创建、进入 `queued`。它会一直排队，直到有人提交（那时自动升格）。用户可以自己取消。

**这一条和「抽不到对手」有关但不同**：`queued` 的 match 不占闸门，所以一个在等对手的人不会堵住别的题。只有已经开打的 match（`running`）才占闸门。

**闸门是按题的。** 每道题最多 `MAX_RUNNING_PER_PROBLEM`（默认 1）个 running，不同题各占各的位。所以题目 A 有一局在打，不影响题目 B 开打；但 A 上想再开一局就要等前一局打完。理由见 `server-架构设计.md` §3.4：同一道题上两局同时跑会让 rating 的变动对不上。

**`match_already_active`** 是跨题目的（已定：一个人同时只能有一个自己的 match）。

### DELETE `/api/problems/{id}/match`

取消匹配。

**成功** `204`

**失败**

| HTTP | code | 什么时候 |
|---|---|---|
| 404 | `no_active_match` | 我没有排队中或评测中的 match |
| 409 | `match_running` | 我的 match 是 `running`，不能取消（已定） |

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
| `bad_request` | 400 | 请求体格式错误 |
| `unsupported_media_type` | 415 | 写操作没带 `Content-Type: application/json` |

### 提交

| code | HTTP | 含义 |
|---|---|---|
| `no_submission` | 404 / 409 | 还没有提交（GET 是 404，POST match 是 409） |
| `code_empty` | 400 | 空代码 |
| `code_too_large` | 400 | 超过 256 KB |
| `submission_frozen` | 409 | 提交被冻结，需要重新提交 |
| `problem_not_started` | 409 | 题目还没到开始时间（`upcoming`） |

### 匹配

| code | HTTP | 含义 |
|---|---|---|
| `match_already_active` | 409 | 已经有排队中或评测中的 match |
| `no_active_match` | 404 | 没有可取消的 match |
| `match_running` | 409 | match 已开打，不能取消 |
| `problem_not_started` | 409 | 题目还没到开始时间（`upcoming`） |

**`no_submission` 有两种 HTTP 码**，按场景不同：GET 提交时代码不存在是 404（资源不存在）；POST 匹配时没有代码是 409（冲突，你缺了前置条件）。前端按 `code` 分支即可，不用记 HTTP 码。

---

## 六、前端需要知道的三件事

### 6.1 不自动刷新是设计，不是缺陷

L17a：榜单和对局记录都**不自动刷新**。用户要看到新数据得自己按刷新（或重新进入页面）。

这不是为了省事——是因为对局过程本身不推送（L17a），实时刷新榜单只会让人盯着一个几分钟才变一次的数字。

### 6.2 队列是全局的，不是每题的

一个人同时只能有一个自己的 match（跨题目算）。所以用户在一个题目页点了匹配，去另一个题目页会看到「你已经有一个进行中的匹配」——这是对的。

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
- **`/api/problems/{id}/ladder` 和 `/ladder/live` 公开**——未登录能看到所有参与者的用户名和分数。这是有意的（招新时能看天梯）。副作用：被冻结的人从榜上消失，等于公开了「这个人被罚了」。接受。
- **判题机 token 撤销 = 删数据库里那一行**。没有「禁用但保留记录」的中间状态；删了之后那台机器的长轮询会立刻收到 401，按协议它会退出并报错（S68）。

---

## 七、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | `GET /api/problems/{id}` 是否要包含「这题有多少人在打」之类的统计 | 页面设计时 |
| 2 | 题目结束快照生成后，是否需要通知前端（现在只能靠刷新） | 第一次结束时 |
| 3 | 是否要一个「我的所有对局」的跨题目视图 | 题目多了以后 |
| 4 | 登录态的滑动续期是每次请求都写库，还是每 N 分钟一次 | 实现时（现在每次写，20 个用户无所谓） |
| 5 | 前端是否要显示「当前 rating 排名」在题目列表页 | 页面设计时 |